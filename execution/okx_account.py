"""Explicit environment-specific account reads, with no trading methods."""

import subprocess
import time
from decimal import Decimal
from pathlib import Path

import ccxt

from exchange.okx import ENV_FILE, has_keys, load_env, make_client
from execution.okx_demo import (
    ALGO_TYPES,
    DemoTransportError,
    account_history_path,
    client_from_local_env,
)


def exposure_report(client):
    """Account-wide read-only exposure; never infer program ownership from a symbol."""
    started = time.time_ns() // 1_000_000
    try:
        positions = []
        for row in read_rows(client.privateGetAccountPositions, {}):
            value = row.get("pos")
            if value in (None, "") or isinstance(value, bool):
                raise ValueError("Unknown position size")
            size = Decimal(str(value))
            if not size.is_finite():
                raise ValueError("Unknown position size")
            if size:
                if not isinstance(row.get("instId"), str) or not row["instId"]:
                    raise ValueError("Unknown position instrument")
                positions.append(
                    {
                        "instrument": row["instId"],
                        "signed_contracts": str(size),
                        "position_side": row.get("posSide", "unknown"),
                        "margin_mode": row.get("mgnMode", "unknown"),
                        "ownership": "NOT_RECONCILED",
                    }
                )
        orders = read_rows(client.privateGetTradeOrdersPending, {"limit": "100"})
        counts = {
            kind: len(
                read_rows(
                    client.privateGetTradeOrdersAlgoPending, {"ordType": kind, "limit": "100"}
                )
            )
            for kind in ALGO_TYPES
        }
        if not 0 <= time.time_ns() // 1_000_000 - started <= 10_000:
            raise ValueError("Exposure snapshot stale")
        return {
            "complete": True,
            "observed_at_ms": started,
            "positions": positions,
            "pending_orders_present": bool(orders) or any(counts.values()),
            "ordinary_orders_at_least": len(orders),
            "algo_orders_at_least": counts,
            "state": "EXPOSURE_REQUIRES_RECONCILIATION"
            if positions or orders or any(counts.values())
            else "OBSERVED_FLAT",
            "trade_authorization": False,
        }
    except Exception:  # noqa: BLE001 — never turn a failed read into a flat account
        return {
            "complete": False,
            "observed_at_ms": started,
            "positions": None,
            "pending_orders_present": None,
            "state": "ACCOUNT_EXPOSURE_UNKNOWN",
            "trade_authorization": False,
        }


def credentials_path(path: Path) -> Path:
    if path != ENV_FILE or path.is_file():
        return path
    # Linked worktrees share a user's original ignored .env; don't copy it.
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=ENV_FILE.parent,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        candidate = Path(common).parent / ".env"
        return candidate if candidate.is_file() else path
    except (OSError, subprocess.SubprocessError):
        return path


def account_client(path: Path, mode: str):
    path = credentials_path(path)
    if mode == "demo":
        return client_from_local_env(path)
    if mode != "live":
        raise ValueError("Unknown account environment")
    source = load_env(path)
    env = {
        name: source.get(name.replace("OKX_", "OKX_LIVE_READ_", 1), "")
        for name in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")
    }
    if not has_keys(env):
        raise DemoTransportError("LIVE_READ_CREDENTIALS_MISSING")
    if source.get("OKX_PROXY"):
        env["OKX_PROXY"] = source["OKX_PROXY"]
    client = make_client(env, demo=False)
    client.options["maxRetriesOnFailure"] = 0
    client.verbose = False
    return client


def read_rows(method, params=None):
    for attempt in range(3):
        try:
            result = method(params) if params is not None else method()
            if result.get("code") != "0" or not isinstance(result.get("data"), list):
                raise ValueError("Account response incomplete")
            return result["data"]
        except (ccxt.NetworkError, ccxt.RateLimitExceeded):
            if attempt == 2:
                raise DemoTransportError("ACCOUNT_READ_NETWORK_FAILURE") from None
            time.sleep(0.25 * (attempt + 1))


def account_report(path: Path, mode: str, *, factory=account_client, display_only=False):
    report = {
        "kind": "OKX_DISPLAY_ONLY_V1" if display_only else "OKX_ACCOUNT_READ_ONLY_V1",
        "mode": mode,
        "connected": False,
        "execution_enabled": False,
        "live_execution_enabled": False,
        "trade_authorization": False,
        "observed_at_ms": time.time_ns() // 1_000_000,
    }
    try:
        client = factory(path, mode)
        if display_only:
            client.timeout = 3000
        is_demo = (
            client.options.get("sandboxMode") is True
            and client.headers.get("x-simulated-trading") == "1"
        )
        if client.id != "okx" or client.verbose is not False or (mode == "demo") != is_demo:
            raise DemoTransportError("ACCOUNT_ENVIRONMENT_MISMATCH")
        configs = read_rows(client.privateGetAccountConfig)
        if len(configs) != 1:
            raise DemoTransportError("ACCOUNT_CONFIGURATION_UNKNOWN")
        config = configs[0]
        permissions = set(config.get("perm", "").split(","))
        if (
            not permissions
            or "read_only" not in permissions
            or permissions - {"read_only", "trade"}
        ):
            raise DemoTransportError("API_PERMISSIONS_UNSAFE_OR_UNKNOWN")
        balances = read_rows(client.privateGetAccountBalance, {"ccy": "USDT"})
        if len(balances) != 1:
            raise DemoTransportError("ACCOUNT_BALANCE_UNKNOWN")
        rows = [r for r in balances[0].get("details", []) if r.get("ccy") == "USDT"]
        if len(rows) != 1:
            raise DemoTransportError("ACCOUNT_BALANCE_UNKNOWN")

        def amount(value):
            if value in (None, ""):
                raise DemoTransportError("ACCOUNT_BALANCE_UNKNOWN")
            result = Decimal(str(value))
            if not result.is_finite():
                raise DemoTransportError("ACCOUNT_BALANCE_UNKNOWN")
            return result

        equity = amount(rows[0].get("eq"))
        available = max(
            Decimal(0), min(amount(rows[0].get("availEq")), amount(rows[0].get("availBal")))
        )
        report.update(
            connected=True,
            equity_usdt=str(equity),
            available_usdt=str(available),
            unrealized_pnl_usdt=(
                str(amount(rows[0]["upl"])) if rows[0].get("upl") not in (None, "") else None
            ),
            account_mode=config.get("acctLv"),
            position_mode=config.get("posMode"),
            trade_permission="trade" in permissions,
            withdrawal_permission=False,
        )
        if display_only:
            positions = []
            for row in read_rows(client.privateGetAccountPositions, {"instType": "SWAP"}):
                if not isinstance(row.get("instId"), str):
                    raise ValueError("Position identity missing")
                if not row["instId"].endswith("-USDT-SWAP"):
                    continue  # Coin-margined P&L is not a USDT amount.
                size = amount(row.get("pos"))
                if not size:
                    continue
                if not row.get("instId"):
                    raise ValueError("Position identity missing")
                positions.append(
                    {
                        "instrument": row["instId"],
                        "signed_contracts": str(size),
                        "position_side": row.get("posSide"),
                        "mark_price": str(amount(row["markPx"]))
                        if row.get("markPx") not in (None, "")
                        else None,
                        "unrealized_pnl_usdt": str(amount(row["upl"]))
                        if row.get("upl") not in (None, "")
                        else None,
                        "return_percent": str(amount(row["uplRatio"]) * 100)
                        if row.get("uplRatio") not in (None, "")
                        else None,
                        "ownership": "NOT_RECONCILED",
                    }
                )
            report["positions"] = positions
        elif mode == "demo":
            report["history_path"] = str(account_history_path(config.get("uid")))
            report["exposure"] = exposure_report(client)
        report["observed_at_ms"] = time.time_ns() // 1_000_000
        report["reason"] = (
            "DEMO_READ_COMPLETE" if mode == "demo" else "LIVE_READ_ONLY_EXECUTION_LOCKED"
        )
    except Exception as error:
        report["connected"] = False
        report["reason"] = (
            str(error) if type(error) is DemoTransportError else "ACCOUNT_READ_FAILED"
        )
    return report


def network_report(*, factory=None):
    """A real public API round trip, including proxy/TLS; never Wi-Fi strength."""
    if factory is None:
        from execution.paper import public_client

        factory = public_client
    report = {"kind": "OKX_NETWORK_V1", "connected": False, "trade_authorization": False}
    try:
        client = factory()
        if any(getattr(client, key, None) for key in ("apiKey", "secret", "password")):
            raise ValueError("Public connection must have no credentials")
        client.timeout = 3000
        measurements = []
        for _ in range(2):
            started = time.monotonic_ns()
            rows = read_rows(client.publicGetPublicTime)
            measurements.append((time.monotonic_ns() - started) // 1_000_000)
            if len(rows) != 1 or int(rows[0]["ts"]) <= 0:
                raise ValueError("Unknown server time")
        elapsed = measurements[1]
        report["cold_latency_ms"] = measurements[0]
        report.update(connected=True, latency_ms=elapsed)
    except Exception:
        report["reason"] = "PUBLIC_CONNECTION_FAILED"
    report["observed_at_ms"] = time.time_ns() // 1_000_000
    return report
