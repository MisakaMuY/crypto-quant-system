"""Read-only demo connection check. No command for enabling or sending orders."""

import argparse
import json
from pathlib import Path

from exchange.okx import ENV_FILE
from execution.okx_demo import DemoTransportError, OkxDemoBroker, client_from_local_env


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
    parser = argparse.ArgumentParser(description="只读检查欧易模拟账户，不下单")
    parser.add_argument("command", choices=["check"])
    parser.add_argument("--env-file", type=Path, default=ENV_FILE)
    args = parser.parse_args(argv)
    result = check_demo(args.env_file)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["connected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
