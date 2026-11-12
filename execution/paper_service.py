"""Public-market local simulation worker. No .env or authenticated API is read."""

import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from execution.live_engine import deployed_plugins, research_versions
from execution.live_plans import annotate_analysis, plan_observation
from execution.market_scan import PublicScanner
from execution.model_release import model_status
from execution.paper import MODEL, PaperEngine, public_client
from execution.runtime_store import RuntimeStore, exclusive_file
from execution.service import LATEST, latest_history_path, validate_settings


def connect_paper_store():
    previous = latest_history_path()
    if previous is not None and previous.is_relative_to((LATEST.parent / "local-paper").resolve()):
        return RuntimeStore(previous)
    path = (
        LATEST.parent
        / "local-paper"
        / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8])
        / "history.sqlite3"
    )
    store = RuntimeStore(path)
    if previous is not None:
        # Reuse only public-data retrieval caches; never copy private balances,
        # old trading results, credentials or the OKX circuit into a new model.
        with closing(sqlite3.connect(previous, timeout=5)) as old:
            if old.execute("SELECT 1 FROM sqlite_master WHERE name='public_cache'").fetchone():
                entries = old.execute(
                    "SELECT key,payload FROM public_cache WHERE key LIKE 'universe-v1:%' "
                    "OR key LIKE 'rolling-history:%'"
                ).fetchall()
                for key, raw in entries:
                    store.cache(key, json.loads(raw))
    LATEST.parent.mkdir(parents=True, exist_ok=True)
    temporary = LATEST.with_name("paper-session-" + uuid4().hex + ".tmp")
    temporary.write_text(
        json.dumps({"history_path": str(path), "venue": "LOCAL_PAPER"}), encoding="utf-8"
    )
    os.replace(temporary, LATEST)
    return store


def run_paper_service(
    investment: Decimal,
    leverage: int,
    *,
    once=False,
    max_positions=1,
    universe_mode="NORMAL",
    ignore_simulation_circuit=False,
):
    validate_settings(investment, leverage)
    from risk.simulation_circuit import SimulationCircuitPolicy

    policy = SimulationCircuitPolicy("LOCAL_PAPER", ignore_simulation_circuit)
    from research.universe_modes import MODES, select_universe

    if universe_mode not in MODES:
        raise ValueError("Unknown universe mode")
    if type(max_positions) is not int or not 1 <= max_positions <= 5:
        raise ValueError("Position limit must be 1..5")
    store = connect_paper_store()
    with exclusive_file(store.path.with_suffix(".service.lock")):
        from execution.paper_portfolio import PaperPortfolio

        client = public_client()
        owner = uuid4().hex

        def now():
            return time.time_ns() // 1_000_000

        prior = store.cached("paper-allocation")
        portfolio_mode = max_positions > 1 or prior is not None
        if portfolio_mode:
            engine = PaperPortfolio(
                client,
                PublicScanner(client, store),
                store,
                investment,
                leverage,
                max_positions,
                ignore_simulation_circuit=policy.ignore_loss_limits,
            )
            if engine.account()["positions"] and prior:
                policy = SimulationCircuitPolicy(
                    "LOCAL_PAPER", prior.get("ignore_simulation_circuit", False)
                )
                investment, leverage, max_positions = (
                    Decimal(prior["investment"]),
                    prior["leverage"],
                    prior["max_positions"],
                )
                engine = PaperPortfolio(
                    client,
                    engine.scanner,
                    store,
                    investment,
                    leverage,
                    max_positions,
                    ignore_simulation_circuit=policy.ignore_loss_limits,
                )
            store.rolling_cache(
                "paper-allocation",
                {
                    "investment": str(investment),
                    "leverage": leverage,
                    "max_positions": max_positions,
                    "ignore_simulation_circuit": policy.ignore_loss_limits,
                },
            )
        else:
            engine = PaperEngine(
                client,
                PublicScanner(client, store),
                store,
                investment,
                leverage,
                ignore_simulation_circuit=policy.ignore_loss_limits,
            )
        payload = {
            "kind": "LOCAL_PAPER_RUNTIME_V1",
            "venue": "LOCAL_PAPER",
            "pid": os.getpid(),
            "started_at_ms": now(),
            "heartbeat_ms": now(),
            "status": "LOCAL_PAPER_STARTING",
            "investment": str(investment),
            "leverage": leverage,
            "max_positions": max_positions,
            "allocation_mode": "AUTO_SHARED" if max_positions > 1 else "SINGLE",
            "model": MODEL,
            "orders_submitted": 0,
            "private_api_calls": 0,
            "formal_admission": False,
            "scan": None,
            "blockers": [],
            "execution_enabled": not once,
            "ignore_simulation_circuit": policy.ignore_loss_limits,
        }
        store.begin(owner, payload)
        from execution.simulation_policy import record_policy

        record_policy(store, policy, now())
        payload["universe_mode"] = universe_mode
        payload["research_track"] = MODES[universe_mode][1]
        store.rolling_cache("research-track", {"id": MODES[universe_mode][1]})
        if portfolio_mode:
            for child in engine.all_engines():
                child.store.rolling_cache("research-track", {"id": MODES[universe_mode][1]})

        def positions():
            return (
                engine.account()["positions"]
                if portfolio_mode
                else (
                    [engine.broker.account()["position"]]
                    if engine.broker.account()["position"]
                    else []
                )
            )

        def publish(progress=None):
            payload["heartbeat_ms"] = now()
            if progress:
                payload["progress"] = progress
            if portfolio_mode:
                payload.update(engine.summary())
            else:
                account = engine.broker.account()
                payload.update(
                    virtual_cash=account["cash"],
                    virtual_initial_equity=account["initial_equity"],
                    virtual_position=account["position"],
                    virtual_positions=positions(),
                    position_count=len(positions()),
                    controller_state=store.history.snapshot()[0],
                    local_closed_positions=len(engine.broker.closed()),
                )
            from execution.paper_metrics import paper_metrics

            brokers = (
                [e.broker for e in engine.all_engines()] if portfolio_mode else [engine.broker]
            )
            payload["pnl"] = paper_metrics(brokers, now())
            payload["research_baseline"] = "S1"
            payload["margin_mode"] = "isolated"
            control = store.snapshot()
            payload["blockers"] = ["USER_PAUSED_NEW_ENTRIES"] if control["pause_requested"] else []
            if payload.get("circuit", {}).get("latched") and not policy.ignore_loss_limits:
                payload["blockers"].append("CIRCUIT_BREAKER")
            store.publish(owner, payload)

        def scan_progress(progress):
            # Keep existing virtual positions supervised while scanning the rest
            # of the universe; a slow public response can still cause a model gap.
            if portfolio_mode:
                engine.progress(progress)
            publish(progress)

        scanner = PublicScanner(client, store, progress=scan_progress)
        payload["market_data_source"] = getattr(scanner, "source", {"id": "LEGACY_UNSPECIFIED"})
        engine.scanner = scanner
        if portfolio_mode:
            for child in engine.all_engines():
                child.scanner = scanner
        next_scan = 0
        try:
            while True:
                control = store.snapshot()
                if control["stop_requested"] and not positions():
                    payload["status"] = "LOCAL_PAPER_STOPPED"
                    break
                # Manage each position independently before considering another entry.
                if portfolio_mode:
                    engine.tick(
                        new_entries=not once
                        and not control["pause_requested"]
                        and not control["stop_requested"]
                    )
                elif positions():
                    engine.manage()
                circuit = engine.circuit_snapshot()
                paused = (
                    control["pause_requested"]
                    or control["stop_requested"]
                    or policy.blocks(circuit)
                )
                payload["research_strategies"] = research_versions("LOCAL_PAPER")
                payload["model_deployment"] = model_status(
                    {s: deployed_plugins()[s] for s, _ in payload["research_strategies"]}
                )
                payload["circuit"] = {
                    "latched": circuit.latched,
                    "daily_loss_fraction": str(circuit.daily_loss_fraction)
                    if circuit.daily_loss_fraction is not None
                    else None,
                    "consecutive_losses": circuit.consecutive_losses,
                }
                if now() >= next_scan and (portfolio_mode or not positions()):
                    payload["status"] = "LOCAL_PAPER_SCANNING"
                    publish()
                    universe = select_universe(
                        scanner.universe(scanner.server_time()), universe_mode
                    )
                    payload["universe"] = universe
                    scan = scanner.scan(
                        universe,
                        admitted=tuple(s + ":" + v for s, v in research_versions("LOCAL_PAPER")),
                    )
                    payload["scan"] = scan
                    bindings = {s: deployed_plugins()[s] for s, _ in payload["research_strategies"]}

                    def analysis_publish(scan=scan, bindings=bindings):
                        annotate_analysis(scan, bindings)
                        publish()

                    current = store.snapshot()
                    if (
                        once
                        or current["pause_requested"]
                        or current["stop_requested"]
                        or policy.blocks(circuit)
                    ):
                        plan_observation(
                            scanner,
                            store,
                            scan,
                            investment,
                            leverage,
                            venue="LOCAL_PAPER",
                            progress=publish,
                        )
                    else:
                        engine.cycle(scan, publish=analysis_publish)
                    annotate_analysis(scan, bindings, final=True)
                    payload["last_scan_at_ms"] = now()
                    next_scan = (now() // 300_000 + 1) * 300_000 + 2000
                    payload.pop("progress", None)
                    if once:
                        payload["status"] = "LOCAL_PAPER_ONE_SCAN_FINISHED"
                        break
                else:
                    engine.tick(new_entries=not paused and not once)
                payload["status"] = "LOCAL_PAPER_RUNNING"
                publish()
                time.sleep(5)
        except Exception as error:
            store.control(pause=True)
            payload.update(status="LOCAL_PAPER_DATA_UNKNOWN", error=type(error).__name__)
        finally:
            publish()
        return payload


def supervise_paper_service(
    investment: Decimal,
    leverage: int,
    *,
    max_positions=1,
    universe_mode="NORMAL",
    ignore_simulation_circuit=False,
):
    while True:
        result = run_paper_service(
            investment,
            leverage,
            max_positions=max_positions,
            universe_mode=universe_mode,
            **({"ignore_simulation_circuit": True} if ignore_simulation_circuit else {}),
        )
        if result["status"] != "LOCAL_PAPER_DATA_UNKNOWN":
            return result
        time.sleep(5)
