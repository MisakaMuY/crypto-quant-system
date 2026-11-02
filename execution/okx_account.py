"""Explicit environment-specific account reads, with no trading methods."""

import subprocess
import time
from decimal import Decimal
from pathlib import Path

import ccxt

from exchange.okx import ENV_FILE, has_keys, load_env, make_client
from execution.okx_demo import DemoTransportError, account_history_path, client_from_local_env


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


def account_report(path: Path, mode: str, *, factory=account_client):
    report = {
        "kind": "OKX_ACCOUNT_READ_ONLY_V1",
        "mode": mode,
        "connected": False,
        "execution_enabled": False,
        "live_execution_enabled": False,
        "observed_at_ms": time.time_ns() // 1_000_000,
    }
    try:
        client = factory(path, mode)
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
        if mode == "demo":
            report["history_path"] = str(account_history_path(config.get("uid")))
        report["observed_at_ms"] = time.time_ns() // 1_000_000
        report["reason"] = (
            "DEMO_READ_COMPLETE" if mode == "demo" else "LIVE_READ_ONLY_EXECUTION_LOCKED"
        )
    except Exception as error:
        report["reason"] = (
            str(error) if type(error) is DemoTransportError else "ACCOUNT_READ_FAILED"
        )
    return report
