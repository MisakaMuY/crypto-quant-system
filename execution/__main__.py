"""Default public-market local paper simulation; legacy demo checks are read-only."""

import argparse
import json
from decimal import Decimal
from pathlib import Path

from exchange.okx import ENV_FILE
from execution.okx_demo import DemoTransportError, OkxDemoBroker, client_from_local_env
from execution.resume_diagnostics import resume_failure


def check_demo(path: Path) -> dict:
    try:
        broker = OkxDemoBroker(client_from_local_env(path))
        observation = broker.reconcile_account()
        return {
            "kind": "DEMO_READ_ONLY_CHECK",
            "connected": observation.complete,
            "positions_open": observation.positions_open,
            "orders_open": observation.orders_open,
            "history_path": str(broker.history.path),
            "execution_state": broker.history.snapshot()[0],
            "execution_enabled": False,
            "admitted_strategies": 0,
            "reason": "NO_ADMITTED_STRATEGY" if observation.complete else "ACCOUNT_STATE_UNKNOWN",
        }
    except Exception as error:
        return {
            "kind": "DEMO_READ_ONLY_CHECK",
            "connected": False,
            "execution_enabled": False,
            "admitted_strategies": 0,
            "reason": str(error) if type(error) is DemoTransportError else "DEMO_CHECK_FAILED",
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="本地研究虚拟盘与公开行情检查")
    parser.add_argument(
        "command",
        choices=[
            "check",
            "public-check",
            "run",
            "resume",
            "report",
            "okx-account",
            "okx-view",
            "okx-network",
            "okx-recover-owned-exit",
            "okx-run",
            "okx-resume",
            "okx-stop",
            "feedback-review",
        ],
    )
    parser.add_argument("--mode", choices=["demo", "live"], default="demo")
    parser.add_argument("--env-file", type=Path, default=ENV_FILE)
    parser.add_argument("--investment", type=Decimal, default=Decimal("100"))
    parser.add_argument("--leverage", type=int, default=3)
    parser.add_argument("--max-positions", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--universe-mode", choices=["NORMAL", "MAINSTREAM"], default="NORMAL")
    parser.add_argument("--ignore-simulation-circuit", choices=["true", "false"], default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--check-only", action="store_true", help="Only probe resume on a ledger copy"
    )
    parser.add_argument("--note", default="Misaka 在本机手动请求恢复研究模拟")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--entry-client-id")
    parser.add_argument("--activate-after-check", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Explicit bounded owned-exit recovery")
    args = parser.parse_args(argv)
    if args.activate_after_check and (
        args.command != "okx-run" or args.mode != "demo" or args.once
    ):
        parser.error("Explicit start activation is only for the ordinary demo service")
    if args.apply and args.command != "okx-recover-owned-exit":
        parser.error("--apply is only for bounded owned demo exit recovery")
    if args.command == "okx-recover-owned-exit":
        if args.mode != "demo" or not args.entry_client_id:
            parser.error("Owned recovery requires demo and an explicit original entry client ID")
        from execution.okx_account import read_rows
        from execution.okx_demo import account_history_path
        from execution.owned_exit_recovery import RecoveryRefusal, recover_owned_exit
        from execution.service import okx_history_path

        try:
            client = client_from_local_env(args.env_file)
            configs = read_rows(client.privateGetAccountConfig)
            if (
                len(configs) != 1
                or account_history_path(configs[0].get("uid")).resolve() != okx_history_path()
            ):
                raise RecoveryRefusal("ACTIVE_ACCOUNT_LEDGER_MISMATCH")
            broker = OkxDemoBroker(client)
            report = recover_owned_exit(broker, args.entry_client_id, apply=args.apply)
        except Exception as error:
            report = {
                "ok": False,
                "reason": str(error)
                if type(error) is RecoveryRefusal
                else "OWNED_RECOVERY_NOT_COMPLETED",
                "trading_resumed": False,
            }
        text = json.dumps(report, default=str, ensure_ascii=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(text)
        print(text)
        return 0 if report.get("state") else 1
    if args.command == "okx-stop":
        if args.mode != "demo":
            print(json.dumps({"ok": False, "reason": "LIVE_TRADING_FORBIDDEN"}))
            return 1
        from execution.runtime_store import RuntimeStore
        from execution.service import okx_history_path

        path = okx_history_path()
        if path is None:
            print(json.dumps({"ok": False, "reason": "DEMO_SESSION_MISSING"}))
            return 1
        RuntimeStore(path).control(stop=True)
        print(json.dumps({"ok": True, "reason": "STOP_AFTER_FLAT_REQUESTED"}))
        return 0
    if args.ignore_simulation_circuit is not None and (
        args.mode == "live"
        or args.command not in {"run", "okx-run"}
        and not (args.command == "okx-resume" and args.check_only)
    ):
        parser.error("Circuit test policy is simulation-only and frozen at start")
    if args.command == "feedback-review":
        from execution.paper import paper_feedback
        from execution.runtime_store import RuntimeStore
        from execution.service import latest_history_path
        from validation_core.contracts import canonical
        from validation_core.failure_review import write_failure_review

        if args.batch is None or args.output is None:
            parser.error("feedback-review requires --batch and --output")
        try:
            args.output.mkdir(parents=True, exist_ok=False)
            path = latest_history_path()
            paper_path = None
            if path is not None and "local-paper" in path.parts:
                report = paper_feedback(RuntimeStore(path))
                paper_path = args.output / "PaperFeedback.json"
                paper_path.write_text(canonical(report) + "\n", encoding="utf-8")
            result = write_failure_review(args.batch, args.output / "review", paper_path)
            print(canonical(result))
            return 0
        except (OSError, ValueError, KeyError) as error:
            print(json.dumps({"ok": False, "reason": type(error).__name__}))
            return 1
    if args.command == "okx-network":
        from execution.okx_account import network_report

        report = network_report()
        print(json.dumps(report))
        return 0 if report["connected"] else 1
    if args.command in {"okx-account", "okx-view"}:
        from execution.okx_account import account_report

        options = {"display_only": True} if args.command == "okx-view" else {}
        report = account_report(args.env_file, args.mode, **options)
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["connected"] else 1
    if args.command in {"okx-run", "okx-resume"}:
        # Live selection is an account-view capability, never a trading switch.
        if args.mode != "demo":
            print(
                json.dumps({"ok": False, "reason": "LIVE_EXECUTION_NOT_IMPLEMENTED_OR_AUTHORIZED"})
            )
            return 1
        from execution.launch_checks import StorageUnavailable
        from execution.okx_account import credentials_path
        from execution.service import connect_store, run_service

        try:
            path = credentials_path(args.env_file)
            if args.command == "okx-resume" and args.check_only:
                from execution.resume_probe import probe_resume
                from execution.service import okx_history_path

                options = (
                    {"ignore_simulation_circuit": args.ignore_simulation_circuit == "true"}
                    if args.ignore_simulation_circuit is not None
                    else {}
                )
                report = probe_resume(client_from_local_env(path), okx_history_path(), **options)
                print(json.dumps(report))
                return 0 if report["ok"] else 1
            if args.command == "okx-run":
                result = run_service(
                    path,
                    args.investment,
                    args.leverage,
                    once=args.once,
                    universe_mode=args.universe_mode,
                    **({"activate_after_check": True} if args.activate_after_check else {}),
                    **(
                        {"ignore_simulation_circuit": True}
                        if args.ignore_simulation_circuit == "true"
                        else {}
                    ),
                )
                print(json.dumps({"ok": True, "status": result["status"]}))
            else:
                from execution.live_engine import LiveDemoEngine
                from execution.market_scan import PublicScanner

                client, store, _account = connect_store(path)
                current = store.snapshot() or {}
                investment = Decimal(current.get("investment", str(args.investment)))
                leverage = current.get("leverage", args.leverage)
                engine = LiveDemoEngine(
                    client,
                    PublicScanner(client, store),
                    store,
                    investment,
                    leverage,
                    **(
                        {"ignore_simulation_circuit": True}
                        if current.get("ignore_simulation_circuit") is True
                        else {}
                    ),
                )
                state = engine.manual_resume(args.note)
                store.control(pause=False)
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "state": state,
                            "ignore_simulation_circuit": current.get(
                                "ignore_simulation_circuit", False
                            ),
                        }
                    )
                )
            return 0
        except StorageUnavailable as error:
            print(json.dumps(error.report()))
            return 1
        except Exception as error:
            if args.command == "okx-resume":
                print(json.dumps(resume_failure(error)))
            else:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "reason": str(error)
                            if type(error) is DemoTransportError
                            else type(error).__name__,
                        }
                    )
                )
            return 1
    if args.command == "public-check":
        from execution.paper import public_client

        try:
            client = public_client()
            stamp = client.publicGetPublicTime()
            ok = stamp.get("code") == "0" and bool(stamp.get("data"))
            print(
                json.dumps(
                    {
                        "kind": "PUBLIC_MARKET_CHECK",
                        "ok": ok,
                        "private_api_calls": 0,
                        "venue": "LOCAL_PAPER",
                    }
                )
            )
            return 0 if ok else 1
        except Exception:
            print(json.dumps({"kind": "PUBLIC_MARKET_CHECK", "ok": False, "private_api_calls": 0}))
            return 1
    if args.command == "report":
        from execution.history import DemoHistory
        from execution.research_report import demo_research_report
        from execution.service import latest_history_path
        from validation_core.contracts import canonical

        path = latest_history_path()
        if path is None or args.output is None:
            print(json.dumps({"ok": False, "reason": "HISTORY_AND_NEW_OUTPUT_REQUIRED"}))
            return 1
        try:
            if "local-paper" in path.parts:
                from execution.paper import paper_feedback
                from execution.runtime_store import RuntimeStore

                report = paper_feedback(RuntimeStore(path))
            else:
                report = demo_research_report(DemoHistory(path))
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(canonical(report) + "\n")
            print(json.dumps({"ok": True, "report": str(args.output)}))
            return 0
        except Exception:
            print(json.dumps({"ok": False, "reason": "REPORT_EXPORT_FAILED"}))
            return 1
    if args.command == "resume":
        from execution.market_scan import PublicScanner
        from execution.paper import PaperEngine, public_client
        from execution.runtime_store import RuntimeStore
        from execution.service import latest_history_path

        try:
            path = latest_history_path()
            if path is None or "local-paper" not in path.parts:
                raise ValueError("Local paper session required; OKX execution disabled")
            store = RuntimeStore(path)
            client = public_client()
            options = (
                {"ignore_simulation_circuit": True}
                if (store.snapshot() or {}).get("ignore_simulation_circuit") is True
                else {}
            )
            settings = store.cached("paper-allocation")
            if settings is not None:
                from execution.paper_portfolio import PaperPortfolio

                engine = PaperPortfolio(
                    client,
                    PublicScanner(client, store),
                    store,
                    Decimal(settings["investment"]),
                    settings["leverage"],
                    settings["max_positions"],
                    **options,
                )
            else:
                engine = PaperEngine(
                    client,
                    PublicScanner(client, store),
                    store,
                    args.investment,
                    args.leverage,
                    **options,
                )
            state = engine.manual_resume(args.note)
            store.control(pause=False)
            print(
                json.dumps(
                    {
                        "kind": "LOCAL_PAPER_MANUAL_RESUME",
                        "state": state,
                        "ok": True,
                        "ignore_simulation_circuit": bool(options),
                    }
                )
            )
            return 0
        except Exception as error:
            print(
                json.dumps(
                    {
                        "kind": "LOCAL_PAPER_MANUAL_RESUME",
                        **resume_failure(error),
                    }
                )
            )
            return 1
    if args.command == "run":
        from execution.paper_service import run_paper_service, supervise_paper_service
        from validation_core.contracts import canonical

        try:
            options = {"max_positions": args.max_positions} if args.max_positions != 1 else {}
            if args.universe_mode != "NORMAL":
                options["universe_mode"] = args.universe_mode
            if args.ignore_simulation_circuit == "true":
                options["ignore_simulation_circuit"] = True
            result = (
                run_paper_service(args.investment, args.leverage, once=True, **options)
                if args.once
                else supervise_paper_service(args.investment, args.leverage, **options)
            )
            print(canonical(result))
            return 0 if "FAILED" not in result["status"] else 1
        except Exception as error:
            print(
                json.dumps(
                    {
                        "kind": "DEMO_RUNTIME_V1",
                        "status": "START_FAILED",
                        "reason": str(error)
                        if type(error) is DemoTransportError
                        else type(error).__name__,
                        "orders_submitted": 0,
                    }
                )
            )
            return 1
    result = check_demo(args.env_file)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["connected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
