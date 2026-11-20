"""Independent demo observation service. All execution blockers stay explicit.

The service can scan with zero admitted strategies; that state means no orders,
not successful automated trading. Stopping new entries must never kill an active
position manager. The current service refuses activation while integration gates
are incomplete instead of exposing a pretend enabled trading button.
"""

import json
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from execution.admission import admitted_versions
from execution.history import AuditEvent
from execution.live_engine import LiveDemoEngine, deployed_plugins, research_versions
from execution.live_plans import annotate_analysis, plan_observation
from execution.market_scan import PublicScanner
from execution.model_release import model_status
from execution.okx_demo import DemoTransportError, account_history_path, client_from_local_env
from execution.runtime_store import RuntimeStore, exclusive_file
from validation_core.contracts import canonical

LATEST = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CryptoQuantSystem" / "demo-session.json"
)
OKX_LATEST = LATEST.with_name("okx-demo-session.json")


class StopRequested(Exception):
    pass


def connect_store(env_path: Path):
    client = client_from_local_env(env_path)
    try:
        rows = client.privateGetAccountConfig()
        if rows.get("code") != "0" or len(rows.get("data", [])) != 1:
            raise ValueError()
        config = rows["data"][0]
        if set(config.get("perm", "").split(",")) != {"read_only", "trade"}:
            raise DemoTransportError("API_PERMISSIONS_UNSAFE_OR_UNKNOWN")
        store = RuntimeStore(account_history_path(config.get("uid")))
        # Persist only the non-secret, account-bound local path, not the UID.
        OKX_LATEST.parent.mkdir(parents=True, exist_ok=True)
        temporary = OKX_LATEST.with_name("okx-demo-session-" + uuid4().hex + ".tmp")
        temporary.write_text(json.dumps({"history_path": str(store.path)}), encoding="utf-8")
        os.replace(temporary, OKX_LATEST)
        return (
            client,
            store,
            {"account_mode": config.get("acctLv"), "position_mode": config.get("posMode")},
        )
    except DemoTransportError:
        raise
    except Exception:
        raise DemoTransportError("DEMO_ACCOUNT_CONFIGURATION_UNKNOWN") from None


def latest_history_path() -> Path | None:
    try:
        path = Path(json.loads(LATEST.read_text(encoding="utf-8"))["history_path"]).resolve()
        base = LATEST.parent / "okx-demo"
        if (
            (
                path.is_relative_to(base.resolve())
                or path.is_relative_to((LATEST.parent / "local-paper").resolve())
            )
            and path.name == "history.sqlite3"
            and path.is_file()
        ):
            return path
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def okx_history_path() -> Path | None:
    try:
        path = Path(json.loads(OKX_LATEST.read_text(encoding="utf-8"))["history_path"]).resolve()
        if (
            path.is_relative_to((LATEST.parent / "okx-demo").resolve())
            and path.name == "history.sqlite3"
            and path.is_file()
        ):
            return path
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def validate_settings(investment: Decimal, leverage: int):
    if (
        not isinstance(investment, Decimal)
        or not investment.is_finite()
        or not Decimal(1) <= investment <= 1_000_000
    ):
        raise ValueError("Investment must be between 1 and 1000000 USDT")
    if type(leverage) is not int or not 1 <= leverage <= 100:
        raise ValueError("Leverage must be between 1 and 100")


def journal_positions(history):
    """Last confirmed demo exposure for display only, never a risk snapshot."""
    if history.snapshot()[0] not in {"OPEN", "HALTED_WITH_EXPOSURE"}:
        return []
    events = history.events()
    reservations = [e for e in events if e["event"] == "ENTRY_INTENT_RESERVED"]
    if not reservations:
        return []
    reserved = reservations[-1]
    intent = json.loads(reserved["evidence_json"])["intent"]
    proofs = [
        e
        for e in events
        if e["event"] == "EXCHANGE_STOP_CONFIRMED" and e["known_at_ms"] >= reserved["known_at_ms"]
    ]
    if not proofs:
        return []
    order = json.loads(proofs[-1]["evidence_json"])["order_observation"]
    if order.get("average_price") is None:
        return []
    return [
        {
            "symbol": intent["symbol"],
            "side": intent["risk"]["side"],
            "quantity": order["filled"],
            "entry_price": order["average_price"],
            "contract_size": intent["risk"]["contract_size"],
            "leverage": intent["risk"]["leverage"],
            "strategy_id": intent["strategy_id"],
            "strategy_version": intent["strategy_version"],
            "stop": intent["risk"]["stop_price"],
            "opened_at_ms": reserved["known_at_ms"],
            "observed_at_ms": proofs[-1]["known_at_ms"],
        }
    ]


def run_service(
    env_path: Path,
    investment: Decimal,
    leverage: int,
    *,
    once=False,
    universe_mode="NORMAL",
    ignore_simulation_circuit=False,
    activate_after_check=False,
) -> dict:
    if type(activate_after_check) is not bool:
        raise ValueError("Explicit activation boolean required")
    validate_settings(investment, leverage)
    check_startup_storage()
    from research.baseline import load_baseline

    baseline = load_baseline()
    from risk.simulation_circuit import SimulationCircuitPolicy

    policy = SimulationCircuitPolicy("OKX_DEMO", ignore_simulation_circuit)
    from research.universe_modes import MODES, select_universe

    if universe_mode not in MODES:
        raise ValueError("Unknown universe mode")
    client, store, account = connect_store(env_path)
    owner = uuid4().hex

    def now():
        return time.time_ns() // 1_000_000

    with exclusive_file(store.path.with_suffix(".service.lock")):
        payload = {
            "kind": "DEMO_RUNTIME_V1",
            "runtime_baseline": {
                "id": baseline["baseline_id"],
                "version": baseline["version"],
                "research_generation": baseline["research_generation"],
                "execution_sources": {
                    source["path"]: source["sha256"]
                    for source in baseline["sources"]
                    if source["path"].startswith("execution/")
                },
            },
            "pid": os.getpid(),
            "started_at_ms": now(),
            "heartbeat_ms": now(),
            "status": "STARTING",
            "investment": str(investment),
            "leverage": leverage,
            "account": account,
            "orders_submitted": 0,
            "execution_enabled": False,
            "scan": None,
            "blockers": [],
            "ignore_simulation_circuit": policy.ignore_loss_limits,
        }
        activation_revision = store.begin(owner, payload, paused=activate_after_check)
        from execution.simulation_policy import record_policy

        record_policy(store, policy, now())
        engine = None

        def publish(progress=None):
            payload["heartbeat_ms"] = now()
            payload["quarantined_symbols"] = sorted(
                getattr(getattr(engine, "broker", None), "quarantined_symbols", lambda: set())()
            )
            payload["positions"] = journal_positions(store.history)
            payload["max_positions"] = 1
            if progress is not None:
                payload["progress"] = progress
            store.publish(owner, payload)
            control = store.snapshot()
            if control["stop_requested"]:
                if store.history.snapshot()[0] not in {
                    "OPEN",
                    "ENTRY_PENDING",
                    "EXIT_PENDING",
                    "RECONCILE",
                    "HALTED_WITH_EXPOSURE",
                }:
                    raise StopRequested()
                payload["stop_after_flat"] = True

        scanner = PublicScanner(client, store, progress=publish)
        payload["market_data_source"] = getattr(scanner, "source", {"id": "LEGACY_UNSPECIFIED"})
        try:
            while True:
                entry_blocked = False
                versions = admitted_versions()
                research = research_versions()
                payload["admitted_strategies"] = versions
                payload["research_strategies"] = research
                payload["model_deployment"] = model_status(
                    {s: deployed_plugins()[s] for s, _ in research}
                )
                payload["blockers"] = (
                    ["NO_ADMITTED_STRATEGY"] if not versions and not research else []
                )
                if account != {"account_mode": "2", "position_mode": "net_mode"}:
                    payload["blockers"].append("ACCOUNT_MODE_NOT_SUPPORTED")
                elif engine is None and research and not once:
                    engine = LiveDemoEngine(
                        client,
                        scanner,
                        store,
                        investment,
                        leverage,
                        read_client_factory=lambda: client_from_local_env(env_path),
                        **(
                            {"ignore_simulation_circuit": True} if policy.ignore_loss_limits else {}
                        ),
                    )
                    if activate_after_check:
                        from execution.start_activation import checked_start_activation

                        payload["start_check"] = checked_start_activation(
                            engine, store, owner, activation_revision
                        )
                payload["execution_enabled"] = engine is not None
                if engine is not None and store.history.snapshot()[0] in {
                    "OPEN",
                    "HALTED_WITH_EXPOSURE",
                    "EXIT_PENDING",
                    "RECONCILE",
                    "HALTED",
                }:
                    payload["controller_state"] = engine.tick(new_entries=False)
                    publish()
                    if payload["controller_state"] != "READY":
                        entry_blocked = True
                        if journal_positions(store.history):
                            time.sleep(5)
                            continue
                if store.snapshot()["pause_requested"]:
                    payload["blockers"].append("USER_PAUSED_NEW_ENTRIES")
                payload["status"] = "SCANNING"
                publish()
                universe = select_universe(scanner.universe(scanner.server_time()), universe_mode)
                payload["universe"] = universe
                payload["universe_mode"] = universe_mode
                payload["research_track"] = MODES[universe_mode][1]
                scan = scanner.scan(
                    universe, admitted=tuple(s + ":" + v for s, v in (*versions, *research))
                )
                payload["scan"] = scan
                bindings = {s: deployed_plugins()[s] for s, _ in research}

                def analysis_publish(scan=scan, bindings=bindings):
                    annotate_analysis(scan, bindings)
                    publish()

                if research and (
                    engine is None or entry_blocked or store.snapshot()["pause_requested"]
                ):
                    scan = plan_observation(
                        scanner, store, scan, investment, leverage, progress=publish
                    )
                with exclusive_file(store.path.with_suffix(".lock")):
                    state, _ = store.history.snapshot()
                    store.history.append(
                        AuditEvent(
                            uuid4().hex,
                            state,
                            "MARKET_SCAN_COMPLETE",
                            now(),
                            state,
                            ",".join(payload["blockers"]) or "RESEARCH_DEMO_OBSERVATION",
                            "UNKNOWN",
                            evidence_json=canonical(
                                {
                                    "scan": scan,
                                    "investment": str(investment),
                                    "leverage": leverage,
                                    "universe_hash": scan["universe_hash"],
                                }
                            ),
                        )
                    )
                payload["status"] = "OBSERVING_NO_ORDERS"
                if (
                    engine is not None
                    and not entry_blocked
                    and not store.snapshot()["pause_requested"]
                ):
                    payload["controller_state"] = engine.cycle(scan, publish=analysis_publish)
                    payload["status"] = "RESEARCH_DEMO_RUNNING"
                annotate_analysis(scan, bindings, final=True)
                payload["orders_submitted"] = sum(
                    e["event"] == "TRANSPORT_WRITE_RESERVED" and e["reason"] == "CREATE_ENTRY"
                    for e in store.history.events()
                    if e["known_at_ms"] >= payload["started_at_ms"]
                )
                payload["last_scan_at_ms"] = now()
                publish()
                if once:
                    break
                # Strategy decisions at 5m boundaries; a 5s heartbeat is service
                # health/control observation, not a high-frequency strategy.
                next_scan = (now() // 300_000 + 1) * 300_000 + 2_000
                while now() < next_scan:
                    time.sleep(min(5, max(0, (next_scan - now()) / 1000)))
                    if engine is not None:
                        payload["controller_state"] = engine.tick(
                            new_entries=not store.snapshot()["pause_requested"]
                        )
                    publish()
        except StopRequested:
            payload["status"] = "STOPPED_FLAT_OBSERVER"
        except Exception as error:
            payload["status"] = (
                "RUNTIME_FAILED_RECONCILE_REQUIRED"
                if engine is not None
                else "OBSERVATION_FAILED_NO_ORDERS"
            )
            payload["error"] = (
                str(error) if type(error) is DemoTransportError else type(error).__name__
            )
            # Never end the service on a scanner/UI failure while its journal
            # still contains exposure. Exchange stops and the manager continue.
            while engine is not None and store.history.snapshot()[0] in {
                "OPEN",
                "ENTRY_PENDING",
                "EXIT_PENDING",
                "RECONCILE",
                "HALTED_WITH_EXPOSURE",
            }:
                payload["status"] = "MANAGING_WITH_ERRORS"
                try:
                    payload["controller_state"] = engine.tick(new_entries=False)
                except Exception:
                    payload["error"] = "EXPOSURE_RECONCILIATION_UNKNOWN"
                payload["heartbeat_ms"] = now()
                store.publish(owner, payload)
                time.sleep(5)
        else:
            payload["status"] = (
                "ONE_CYCLE_FINISHED" if engine is not None else "ONE_SCAN_FINISHED_NO_ORDERS"
            )
        finally:
            payload["heartbeat_ms"] = now()
            store.publish(owner, payload)
        return payload


def spawn_service(
    env_path: Path,
    investment: Decimal,
    leverage: int,
    *,
    max_positions=1,
    universe_mode="NORMAL",
    ignore_simulation_circuit=False,
) -> int:
    validate_settings(investment, leverage)
    if type(max_positions) is not int or not 1 <= max_positions <= 5:
        raise ValueError("Position limit must be 1..5")
    args = [
        sys.executable,
        "-m",
        "execution",
        "run",
        "--investment",
        str(investment),
        "--leverage",
        str(leverage),
        "--max-positions",
        str(max_positions),
        "--universe-mode",
        universe_mode,
    ]
    from risk.simulation_circuit import SimulationCircuitPolicy

    if SimulationCircuitPolicy("LOCAL_PAPER", ignore_simulation_circuit).ignore_loss_limits:
        args.extend(["--ignore-simulation-circuit", "true"])
    from execution.background import spawn_public_worker

    return spawn_public_worker(args, kind="paper")


def spawn_detached(args):
    from datetime import UTC, datetime

    folder = LATEST.parent / "service-logs"
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8] + ".log")
    flags = 0
    if os.name == "nt":
        flags = (
            subprocess.CREATE_NO_WINDOW
            | subprocess.DETACHED_PROCESS
            | subprocess.CREATE_BREAKAWAY_FROM_JOB
        )
    options = {
        "cwd": Path(__file__).resolve().parents[1],
        "stdin": subprocess.DEVNULL,
        "creationflags": flags,
        "start_new_session": os.name != "nt",
        "close_fds": True,
    }
    with log.open("xb") as stream:
        try:
            process = subprocess.Popen(args, stdout=stream, stderr=stream, **options)
        except OSError as error:
            if os.name != "nt" or getattr(error, "winerror", None) != 5:
                raise
            # Some Windows job policies disallow breakaway. Retain a durable
            # diagnostic instead of claiming a hidden child will outlive its host.
            stream.write(b"HOST_JOB_BREAKAWAY_UNAVAILABLE\n")
            stream.flush()
            options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
            process = subprocess.Popen(args, stdout=stream, stderr=stream, **options)
    return process.pid


def spawn_okx_service(
    env_path: Path,
    investment: Decimal,
    leverage: int,
    *,
    universe_mode="NORMAL",
    ignore_simulation_circuit=False,
    activate_after_check=False,
) -> int:
    if type(activate_after_check) is not bool:
        raise ValueError("Explicit activation boolean required")
    validate_settings(investment, leverage)
    check_startup_storage()
    args = [
        sys.executable,
        "-m",
        "execution",
        "okx-run",
        "--mode",
        "demo",
        "--env-file",
        str(env_path),
        "--investment",
        str(investment),
        "--leverage",
        str(leverage),
        "--universe-mode",
        universe_mode,
    ]
    from risk.simulation_circuit import SimulationCircuitPolicy

    if activate_after_check:
        args.append("--activate-after-check")
    if SimulationCircuitPolicy("OKX_DEMO", ignore_simulation_circuit).ignore_loss_limits:
        args.extend(["--ignore-simulation-circuit", "true"])
    return spawn_detached(args)


def check_startup_storage() -> None:
    from execution.launch_checks import require_writable_storage

    require_writable_storage(OKX_LATEST.parent, okx_history_path())
