"""One bounded, explicitly local candidate experiment on credential-free public data."""

import argparse
import json
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from execution.live_plans import freeze_candidate
from execution.market_scan import PublicScanner
from execution.market_source import PublicReadClient
from execution.paper import PaperEngine, paper_feedback
from execution.runtime_store import RuntimeStore
from validation_core.contracts import canonical
from validation_strategies.multifactor import PARAMETERS, STEP, ShortHorizonMultifactorPlugin
from validation_strategies.regime import classify_regime

INSTRUMENTS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "NEAR")


def experiment(output: Path, instrument_bases=INSTRUMENTS):
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    client = PublicReadClient("OKX_PRODUCTION_PUBLIC_V1")
    store = RuntimeStore(output / "local-paper/history.sqlite3")

    def clock():
        return time.time_ns() // 1_000_000

    payload = {
        "status": "LOCAL_PAPER_STARTING",
        "venue": "LOCAL_PAPER",
        "experiment": "STR036_SHORT_HORIZON_5M_RESEARCH",
        "investment": "100",
        "leverage": 3,
        "private_api_calls": 0,
        "orders_submitted": 0,
        "formal_admission": False,
        "started_at_ms": clock(),
        "heartbeat_ms": clock(),
    }
    store.begin("multifactor-lab", payload)
    scanner = PublicScanner(client, store)
    engine = PaperEngine(client, scanner, store, Decimal(100), 3, experimental_candidates=True)
    engine.controller.reconcile(clock())
    attempts, errors = [], []

    def publish(status):
        payload.update(
            status=status,
            heartbeat_ms=clock(),
            virtual_position=engine.broker.account()["position"],
            market_data_source=scanner.source,
        )
        store.publish("multifactor-lab", payload)
        (output / "Progress.json").write_bytes(
            (canonical({**payload, "attempts": attempts, "errors": errors}) + "\n").encode()
        )

    cutoff = scanner.server_time() // STEP * STEP
    (output / "ExperimentSpec.json").write_bytes(
        (
            canonical(
                {
                    "strategy": ShortHorizonMultifactorPlugin.spec,
                    "parameters": dict(PARAMETERS),
                    "instruments": instrument_bases,
                    "decision_at_ms": cutoff,
                    "purpose": "FORWARD_ENGINEERING_OBSERVATION_NO_TUNING",
                    "first_qualified_candidate_only": True,
                    "maximum_entries": 1,
                    "maximum_holding_ms": 3 * STEP,
                    "credentials_loaded": False,
                }
            )
            + "\n"
        ).encode()
    )
    instruments = {
        i["instId"]: i
        for i in scanner.read(client.publicGetPublicInstruments, {"instType": "SWAP"})
    }
    for base in instrument_bases:
        identifier = base + "-USDT-SWAP"
        if identifier not in instruments:
            attempts.append({"instrument": identifier, "result": "INSTRUMENT_UNAVAILABLE"})
            continue
        try:
            history = scanner.history(identifier, STEP, 70, cutoff)
            regime = classify_regime(history, cutoff, STEP)
            if regime.state == "UNKNOWN":
                attempts.append({"instrument": identifier, "result": "REGIME_INPUT_UNKNOWN"})
                continue
            row = {"instrument": identifier, "symbol": base + "/USDT:USDT", "regime": regime.state}
            plan, archive = freeze_candidate(
                scanner,
                store,
                row,
                ShortHorizonMultifactorPlugin(),
                dict(PARAMETERS),
                cutoff,
                Decimal(100),
                3,
                venue="LOCAL_PAPER",
            )
            result = (
                "NO_TRADE"
                if plan.decision == "NO_TRADE"
                else engine.submit_plan(plan, instruments[identifier])
            )
            attempts.append(
                {
                    "instrument": identifier,
                    "decision": plan.decision,
                    "signal_reasons": plan.reason_codes,
                    "result": result,
                    "archive": str(archive),
                }
            )
            publish("LOCAL_PAPER_RUNNING")
            if engine.broker.account()["position"]:
                store.control(pause=True)
                break
        except Exception as error:
            errors.append({"instrument": identifier, "error": type(error).__name__})
    deadline = clock() + 20 * 60_000
    last_print = 0
    while engine.broker.account()["position"]:
        try:
            engine.manage()
            publish("LOCAL_PAPER_MANAGING")
        except Exception as error:
            errors.append({"stage": "MANAGE", "error": type(error).__name__})
            publish("LOCAL_PAPER_DATA_UNKNOWN")
        if clock() - last_print >= 30_000:
            print(
                json.dumps(
                    {
                        "status": payload["status"],
                        "position": payload["virtual_position"],
                        "errors": len(errors),
                    }
                ),
                flush=True,
            )
            last_print = clock()
        if clock() > deadline:
            break
        time.sleep(5)
    stopped = engine.broker.account()["position"] is None
    store.control(pause=True, stop=stopped)
    publish("LOCAL_PAPER_STOPPED" if stopped else "LOCAL_PAPER_DATA_UNKNOWN")
    report = paper_feedback(store)
    report.update(
        experiment_finished=stopped,
        credentials_loaded=False,
        private_api_calls=0,
        exchange_orders_submitted=0,
        parameter_tuning=False,
        attempts=attempts,
        lab_errors=errors,
        result_counts=dict(Counter(a["result"] for a in attempts)),
    )
    (output / "PaperExperimentReport.json").write_bytes((canonical(report) + "\n").encode())
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--universe-file", type=Path)
    args = parser.parse_args(argv)
    bases = INSTRUMENTS
    if args.universe_file:
        import re

        source = json.loads(args.universe_file.read_bytes())
        bases = tuple(source["instrument_bases"])
        if (
            not 1 <= len(bases) <= 50
            or len(set(bases)) != len(bases)
            or any(not re.fullmatch(r"[A-Z0-9]+", b) for b in bases)
        ):
            raise ValueError("Frozen public instrument universe required")
    report = experiment(args.output, bases)
    from research.model_evidence import register_model_report, seal_paper_report

    if report["experiment_finished"]:
        seal_paper_report(args.output)
        register_model_report(args.output, "PAPER")
    print(
        json.dumps(
            {
                "finished": report["experiment_finished"],
                "closed_positions": report["local_closed_positions"],
                "modeled_net_pnl": report["modeled_net_pnl"],
                "exchange_orders_submitted": 0,
                "result_counts": report["result_counts"],
            }
        )
    )


if __name__ == "__main__":
    main()
