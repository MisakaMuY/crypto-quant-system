"""命令行：python -m data {download,symbols,check} ..."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from data import download, load_klines, source
from data.config import load_config
from data.quality import check_klines


def _cmd_download(args: argparse.Namespace) -> int:
    cfg = load_config()
    fetcher = source.HttpFetcher(cfg.file_use_proxy, cfg.timeout_seconds, cfg.retries)
    months = download.month_range(
        args.start or cfg.start, args.end or download.last_complete_month()
    )
    jobs = download.plan_jobs(
        [s.upper() for s in args.symbols], args.kinds, args.timeframes or cfg.timeframes, months
    )
    print(f"存储目录：{cfg.store_dir}")
    print(f"计划 {len(jobs)} 个文件（{months[0]} ~ {months[-1]}），并发 {cfg.workers} ...")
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

    p = sub.add_parser("download", help="下载月度数据文件到本地")
    p.add_argument("--symbols", nargs="+", required=True, help="例如 BTCUSDT ETHUSDT")
    p.add_argument("--timeframes", nargs="+", help="默认取 config/data.yaml")
    p.add_argument("--kinds", nargs="+", default=list(download.KINDS), choices=download.KINDS)
    p.add_argument("--start", help="起始月份 YYYY-MM，默认取配置")
    p.add_argument("--end", help="结束月份 YYYY-MM，默认为上一个完整月份")
    p.set_defaults(func=_cmd_download)

    p = sub.add_parser("symbols", help="列出全部永续交易对及其数据月份范围（含已下架）")
    p.add_argument("--quote", default="USDT")
    p.set_defaults(func=_cmd_symbols)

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
