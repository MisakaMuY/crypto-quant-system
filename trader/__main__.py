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
        universe = client.fetch_top_volume_swaps(
            top_n=settings.top_volume_n, fixed_symbols=settings.fixed_symbols
        )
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
