"""命令行：python -m data {download,symbols,contracts,pool,check} ..."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pandas as pd

from data import download, load_klines, source, universe
from data.config import load_config
from data.quality import check_klines


def _cmd_download(args: argparse.Namespace) -> int:
    cfg = load_config()
    fetcher = source.HttpFetcher(cfg.file_use_proxy, cfg.timeout_seconds, cfg.retries)
    timeframes = args.timeframes or cfg.timeframes
    if args.need:
        need = pd.read_csv(args.need, dtype=str)
        jobs = [
            job
            for symbol, month in zip(need.symbol, need.month, strict=True)
            for job in download.plan_jobs([symbol], args.kinds, timeframes, [month])
        ]
        span = f"按 {args.need} 中的 {len(need)} 个币月"
    elif args.all_symbols:
        # symbols.csv 里的全部交易对（含已下架），只下各自有数据的月份
        table = pd.read_csv(cfg.store_dir / "binance_um" / "symbols.csv", dtype=str).dropna()
        start, end = args.start or cfg.start, args.end or download.last_complete_month()
        jobs = [
            job
            for symbol, first, last in zip(
                table.symbol, table.first_month, table.last_month, strict=True
            )
            if max(first, start) <= min(last, end)
            for job in download.plan_jobs(
                [symbol],
                args.kinds,
                timeframes,
                download.month_range(max(first, start), min(last, end)),
            )
        ]
        span = f"全部 {len(table)} 个交易对，{start} ~ {end}"
    else:
        months = download.month_range(
            args.start or cfg.start, args.end or download.last_complete_month()
        )
        jobs = download.plan_jobs([s.upper() for s in args.symbols], args.kinds, timeframes, months)
        span = f"{months[0]} ~ {months[-1]}"
    print(f"存储目录：{cfg.store_dir}")
    print(f"计划 {len(jobs)} 个文件（{span}），并发 {cfg.workers} ...")
    summary = download.run(jobs, cfg.store_dir, fetcher.get, workers=cfg.workers)

    print(
        f"新下载 {len(summary.downloaded)}，已存在跳过 {len(summary.skipped)}，"
        f"数据站无此文件 {len(summary.unavailable)}，失败 {len(summary.failed)}"
    )
    for job, err in summary.failed:
        print(f"  失败 {job.key}: {err}")
    return 1 if summary.failed else 0


def _cmd_symbols(args: argparse.Namespace) -> int:
    cfg = load_config()
    fetcher = source.HttpFetcher(cfg.listing_use_proxy, cfg.timeout_seconds, cfg.retries)
    symbols = [s for s in source.list_symbols(fetcher.get) if s.endswith(args.quote)]

    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        months = list(pool.map(lambda s: source.list_months(fetcher.get, s), symbols))
    table = pd.DataFrame(
        {
            "symbol": symbols,
            "first_month": [m[0] if m else None for m in months],
            "last_month": [m[-1] if m else None for m in months],
            "months": [len(m) for m in months],
        }
    )
    out = cfg.store_dir / "binance_um" / "symbols.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(out, index=False, encoding="utf-8")
    print(f"共 {len(table)} 个 {args.quote} 永续交易对（含已下架），已保存到 {out}")
    return 0


def _cmd_contracts(args: argparse.Namespace) -> int:
    cfg = load_config()
    fetcher = source.HttpFetcher(cfg.listing_use_proxy, cfg.timeout_seconds, cfg.retries)
    table = pd.DataFrame(source.fetch_contract_types(fetcher.get))
    universe.CONTRACTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(universe.CONTRACTS_FILE, index=False, encoding="utf-8")
    tradfi = (table.contract_type == "TRADIFI_PERPETUAL").sum()
    print(f"测试网共 {len(table)} 个合约，其中股票 / 商品等 {tradfi} 个")
    print(f"已保存到 {universe.CONTRACTS_FILE}")
    return 0


def _cmd_pool(args: argparse.Namespace) -> int:
    cfg = load_config()
    ucfg = universe.load_universe_config()
    if args.top:
        ucfg = replace(ucfg, top_n=args.top)
    if args.start:
        ucfg = replace(ucfg, start=args.start)
    end = args.end or download.last_complete_month()

    symbols = pd.read_csv(cfg.store_dir / "binance_um" / "symbols.csv", dtype=str)
    types = universe.load_contract_types()
    classes = {
        s: universe.classify(s, first, types, ucfg)
        for s, first in zip(symbols.symbol, symbols.first_month, strict=True)
    }
    daily = universe.load_daily(cfg.store_dir)
    result = universe.monthly_pool(daily, classes, ucfg, end)
    need = universe.months_needed(result.pool, download.last_complete_month())

    out = cfg.store_dir / "binance_um" / universe.POOL_DIR
    out.mkdir(parents=True, exist_ok=True)
    suffix = f"top{ucfg.top_n}_{ucfg.start}_{end}"
    result.pool.to_csv(out / f"pool_{suffix}.csv", index=False, encoding="utf-8")
    need.to_csv(out / f"need5m_{suffix}.csv", index=False, encoding="utf-8")

    counts = pd.Series(classes).value_counts()
    pool = result.pool
    print(
        f"分类：加密币 {counts.get(universe.COIN, 0)}，股票/商品 {counts.get(universe.TRADFI, 0)}，"
        f"保留 {counts.get(universe.ALLOW, 0)}，未确认 {counts.get(universe.UNKNOWN, 0)}"
    )
    print(
        f"候选池 {ucfg.start} ~ {end}：{pool.month.nunique()} 个月，"
        f"进过池子的币 {pool.symbol.nunique()} 个，需要 5m 的币月 {len(need)} 个"
    )
    print(f"已保存到 {out}（pool_{suffix}.csv、need5m_{suffix}.csv）")
    if len(result.unconfirmed):
        best = result.unconfirmed.groupby("symbol").agg(
            month=("month", "min"), rank=("would_rank", "min")
        )
        print(f"\n以下 {len(best)} 个合约分类未确认、已排除，否则会进池。")
        print("确认是加密币的，请加入 config/universe.yaml 的 crypto_confirmed：")
        for symbol, row in best.iterrows():
            print(f"  {symbol}：最早 {row.month}，最高第 {row['rank']} 名")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    worst = 0
    for symbol in args.symbols:
        for interval in args.timeframes:
            for kind in ("trade", "mark"):
                df = load_klines(symbol.upper(), interval, args.start, args.end, kind=kind)
                r = check_klines(df, interval)
                status = "OK" if r.ok else "有问题"
                print(
                    f"{symbol.upper()} {interval} {kind}: {r.rows} 行，{status}；"
                    f"重复 {r.duplicates}，未对齐 {r.misaligned}，OHLC 异常 {r.bad_ohlc}，"
                    f"缺口 {len(r.gaps)} 段共 {r.missing_bars} 根，零成交量 {r.zero_volume}"
                )
                for before, after, n in r.gaps[:5]:
                    print(f"    缺口：{before} → {after}（缺 {n} 根）")
                worst = max(worst, 0 if r.ok else 1)
    return worst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m data", description="币安 USDT 永续历史数据")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser(
        "research-update", help="追加公开历史数据和可核验收据，不覆盖旧币库或解封测试集"
    )
    p.add_argument("--symbols", nargs="+", required=True)
    p.add_argument("--month", default=download.last_complete_month())
    p.add_argument("--output", required=True)

    def research_update(args):
        from collections import Counter
        from pathlib import Path

        from data.research_update import update_archive

        cfg = load_config()
        listing = source.HttpFetcher(cfg.listing_use_proxy, cfg.timeout_seconds, cfg.retries)
        files = source.HttpFetcher(cfg.file_use_proxy, cfg.timeout_seconds, cfg.retries)
        report = update_archive(
            cfg.store_dir,
            Path(args.output),
            [s.upper() for s in args.symbols],
            args.month,
            listing.get,
            files.get,
            workers=cfg.workers,
        )
        counts = Counter(item["status"] for item in report["datasets"])
        print(f"{args.output}: catalog={report['catalog_symbols']}, datasets={dict(counts)}")
        return int(any(s not in {"DOWNLOADED", "EXISTING_UNCHANGED"} for s in counts))

    p.set_defaults(func=research_update)
    p = sub.add_parser("okx-history", help="从欧易公开接口保存独立、可核验的历史归档")
    p.add_argument("--instruments", nargs="+", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--interval", choices=["1m", "5m", "15m", "1Dutc"], default="5m")
    p.add_argument("--output", required=True)

    def collect_okx(args):
        import json

        from data.okx_history import Collector, public_client, utc_ms

        def progress(value):
            if value.get("requests", 0) % 100 == 0 or value.get("status") == "INCOMPLETE":
                print(json.dumps(value), flush=True)

        report = Collector(public_client(), args.output, progress).collect(
            args.instruments, args.interval, utc_ms(args.start), utc_ms(args.end)
        )
        print(
            json.dumps(
                {
                    "output": args.output,
                    "datasets": len(report["datasets"]),
                    "errors": report["errors"],
                    "requests": report["requests"],
                    "private_api_calls": 0,
                }
            )
        )
        return 1 if report["errors"] else 0

    p.set_defaults(func=collect_okx)

    p = sub.add_parser("download", help="下载月度数据文件到本地")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--symbols", nargs="+", help="例如 BTCUSDT ETHUSDT")
    what.add_argument("--need", help="按 symbol,month 两列的 CSV 下载（pool 命令生成）")
    what.add_argument(
        "--all-symbols", action="store_true", help="symbols.csv 中的全部交易对（含已下架）"
    )
    p.add_argument("--timeframes", nargs="+", help="默认取 config/data.yaml")
    p.add_argument("--kinds", nargs="+", default=list(download.KINDS), choices=download.KINDS)
    p.add_argument("--start", help="起始月份 YYYY-MM，默认取配置")
    p.add_argument("--end", help="结束月份 YYYY-MM，默认为上一个完整月份")
    p.set_defaults(func=_cmd_download)

    p = sub.add_parser("symbols", help="列出全部永续交易对及其数据月份范围（含已下架）")
    p.add_argument("--quote", default="USDT")
    p.set_defaults(func=_cmd_symbols)

    p = sub.add_parser("contracts", help="从币安测试网刷新合约分类快照（加密币 / 股票 / 商品）")
    p.set_defaults(func=_cmd_contracts)

    p = sub.add_parser("pool", help="按当时成交额生成每月候选币池（需先下载全部 1d 数据）")
    p.add_argument("--top", type=int, help="每月前 N 名，默认取 config/universe.yaml")
    p.add_argument("--start", help="第一个候选池月份 YYYY-MM，默认取配置")
    p.add_argument("--end", help="最后一个候选池月份 YYYY-MM，默认为上一个完整月份")
    p.set_defaults(func=_cmd_pool)

    p = sub.add_parser("check", help="检查本地 K 线的缺口、重复、对齐和 OHLC")
    p.add_argument("--symbols", nargs="+", required=True)
    p.add_argument("--timeframes", nargs="+", required=True)
    p.add_argument("--start")
    p.add_argument("--end")
    p.set_defaults(func=_cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
