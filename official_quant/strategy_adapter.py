"""Stdlib-only migrated strategy catalogue; no legacy execution imports or writes."""

import importlib
import json
import sys
from dataclasses import asdict
from pathlib import Path

BINDINGS = [
    ("p01_dual", "P01DualPlugin", "DUAL_PARAMETERS"),
    ("trend_pullback", "TrendPullbackPlugin", "PARAMETERS"),
    ("breakout_pullback", "BreakoutPullbackPlugin", "PARAMETERS"),
    ("range_reversion", "RangeReversionPlugin", "PARAMETERS"),
    ("false_break", "FalseBreakPlugin", "PARAMETERS"),
    ("nr7", "Nr7BreakoutPlugin", "PARAMETERS"),
    ("multifactor", "ShortHorizonMultifactorPlugin", "PARAMETERS"),
]


def catalogue():
    root = Path(__file__).resolve().parent
    rows = []
    for module, name, parameters in BINDINGS:
        package = importlib.import_module("validation_strategies." + module)
        if not Path(package.__file__).resolve().is_relative_to(root):
            raise ValueError("Strategy resolved outside independent extension")
        plugin = getattr(package, name)()
        rows.append(
            {
                "spec": asdict(plugin.spec),
                "parameters": dict(getattr(package, parameters)),
                "scope": "LOCAL_PAPER_ONLY" if module == "multifactor" else "RESEARCH_ONLY",
                "execution_authorized": False,
            }
        )
    forbidden = {"app", "execution", "exchange", "risk", "ccxt", "PySide6"}
    if forbidden.intersection({name.split(".")[0] for name in sys.modules}):
        raise ValueError("Legacy runtime imported")
    return {
        "strategies": rows,
        "legacy_runtime_loaded": False,
        "strategy_origin": str(root),
        "orders_submitted": 0,
    }


if __name__ == "__main__":
    print(json.dumps(catalogue(), ensure_ascii=False))
