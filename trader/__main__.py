"""CLI for trader v2: python -m trader {check, scan, test-order, run}."""

from __future__ import annotations

import argparse
import json
import sys
import time

from trader.config import TraderSettings
from trader.engine import AutoTradingEngine


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m trader")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="检查欧易连接、账户模式与余额")
    sub.add_parser("scan", help="扫描币池并运行全部已启用策略（只扫描不下单）")
    p_prof = sub.add_parser("profile", help="对指定币种做量化画像+29策略滚动回测智能择策")
    p_prof.add_argument("symbol", nargs="?", default="BTC-USDT-SWAP")
    p_prof.add_argument("--top-k", type=int, default=0, help="0=自动动态选策略数，>0=固定Top-K")
    t_p = sub.add_parser("test-order", help="模拟盘管道自测：开仓+附带SL/TP → 验证 → 平仓")
    t_p.add_argument("--symbol", default="BTC-USDT-SWAP")
    sub.add_parser("run", help="持续运行全自动交易循环")
    args = parser.parse_args()

    settings = TraderSettings.load()
    engine = AutoTradingEngine(settings, on_log=print)

    if args.cmd == "check":
        summary = engine.check_connection()
        print(
            json.dumps(
                {
                    "connected": summary.connected,
                    "mode": summary.mode,
                    "acct_lv": summary.acct_lv,
                    "pos_mode": summary.pos_mode,
                    "perms": list(summary.perms),
                    "usdt_equity": str(summary.usdt_equity),
                    "usdt_avail": str(summary.usdt_avail),
                    "error": summary.error,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if summary.connected else 1

    if args.cmd == "scan":
        summary = engine.check_connection()
        if not summary.connected:
            return 1
        client = engine._ensure_client()
        universe = client.fetch_top_volume_swaps(top_n=settings.top_volume_n, fixed_symbols=settings.fixed_symbols)
        print(f"币池 ({len(universe)}): {', '.join(universe)}")
        from trader.strategy_runner import evaluate_symbol

        for inst_id in universe:
            b5 = client.fetch_closed_bars(inst_id, "5m", 160)
            b15 = client.fetch_closed_bars(inst_id, "15m", 210)
            out = evaluate_symbol(
                inst_id=inst_id,
                bars_5m=b5,
                bars_15m=b15,
                enabled_strategies=settings.enabled_strategies,
                use_regime_routing=settings.use_regime_routing,
            )
            dec = out.selected_plan.decision if out.selected_plan else "NO_TRADE"
            strat = out.selected_plan.strategy_id if out.selected_plan else "-"
            print(
                f"  {inst_id:<18} regime={out.regime:<10} dir={str(out.regime_direction):<5} "
                f"-> {dec:<8} [{strat}] {out.selected_reason}"
            )
        return 0

    if args.cmd == "profile":
        from strategies_v2.base import MarketContext
        from trader.adaptive_selector import select_for_coin

        client = engine._ensure_client()
        sym = args.symbol.strip().upper()
        bars = client.fetch_closed_bars(sym, "5m", 340)
        fr = float(client.fetch_funding_rate(sym))
        ctx = MarketContext.from_bars(sym, bars, funding_rate=fr)
        rep = select_for_coin(ctx, top_k=args.top_k, lookback_bars=240)
        p = rep.profile
        zs = f"[{p.chan.latest_zhongshu.zd:.4f}, {p.chan.latest_zhongshu.zg:.4f}]" if p.chan.latest_zhongshu else "无"
        print(f"=== {sym} 量化画像 ===")
        print(
            f"状态={p.primary_regime} | ER={p.kaufman_er:.2f} | VR={p.variance_ratio:.2f} | "
            f"ADX={p.adx:.1f} | ATR%={p.atr_pct:.2f}% | BB分位={p.bb_width_pct:.0f}% | "
            f"费率={p.funding_rate * 100:+.4f}%"
        )
        print(
            f"缠论结构: 笔数={len(p.chan.strokes)} | 中枢={zs} | 相对中枢={p.chan.price_vs_zs} | "
            f"背驰={p.chan.divergence} | 买卖点={p.chan.bs_point} ({p.chan.bs_detail})"
        )
        print(f"诊断: {p.summary_cn}")
        print(f"综合结论: {rep.consensus_side} (强度={rep.consensus_score:.2f}) — {rep.consensus_reason}")
        print("\nTop 10 策略评分排行 (* 为系统自动选中):")
        for r in rep.all_scores[:10]:
            mark = "*" if r.selected else " "
            print(
                f" {mark} {r.catalog_ref:<8} {r.name:<22} [{r.family:<4}] "
                f"综合={r.composite_score:5.1f} (画像={r.regime_fit:4.1f} 实证={r.perf_score:4.1f}) "
                f"单={r.trades:2d} 胜率={r.win_rate * 100:4.0f}% 期望R={r.expectancy_r:+.2f} "
                f"净收益={r.net_return_pct:+.2f}% | 信号={r.live_signal.side}"
            )
        return 0

    if args.cmd == "test-order":
        res = engine.run_test_roundtrip(args.symbol)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run":
        engine.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            engine.stop()
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
