"""Evidence-bound parameter releases for new research entries, never live admission.

Only registered implementations can be selected. No downloaded code, dynamic
imports, silent parameter optimization, or rewritten historical evidence.
"""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from validation_core.contracts import digest
from validation_core.plugins import verify_plugin_archive

ROOT = Path(__file__).resolve().parents[1]
DEPLOYMENT = ROOT / "config" / "strategy_deployment.json"


class ModelCodeChanged(RuntimeError):
    pass


def implementation_hashes(plugins):
    result = {
        name: sha256(
            (ROOT / (factory.__module__.replace(".", "/") + ".py")).read_bytes()
        ).hexdigest()
        for name, (factory, _parameters, _regime) in plugins.items()
    }
    result["runtime_sha256"] = digest(
        {
            str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest()
            for folder in ("validation_core", "validation_strategies")
            for p in sorted((ROOT / folder).glob("*.py"))
        }
    )
    return result


def checked_json(reference, base=ROOT):
    path = Path(reference["path"])
    if not path.is_absolute():
        path = base / path
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != reference["sha256"]:
        raise ValueError("Model evidence checksum changed")
    return json.loads(raw), path


def released_plugins(builtins, *, pointer=DEPLOYMENT):
    config = json.loads(pointer.read_bytes())
    if set(config) != {"schema_version", "active_release"} or config["schema_version"] != "1.0":
        raise ValueError("Unknown deployment pointer")
    if config["active_release"] is None:
        return builtins
    release, path = checked_json(config["active_release"])
    if not path.resolve().is_relative_to((ROOT / "docs" / "strategy_releases").resolve()):
        raise ValueError("Model release must be committed under docs/strategy_releases")
    if (
        release.get("kind") != "RESEARCH_MODEL_RELEASE_V1"
        or release.get("formal_admission") is not False
        or not release.get("change_reason")
        or not release.get("strategies")
    ):
        raise ValueError("Incomplete research model release")
    result = dict(builtins)
    if release.get("runtime_sha256") != implementation_hashes(builtins)["runtime_sha256"]:
        raise ValueError("Release runtime source differs from the reviewed model")
    seen = set()
    for entry in release["strategies"]:
        name = entry["strategy_id"]
        if name in seen or name not in builtins:
            raise ValueError("Unregistered or duplicate model implementation")
        seen.add(name)
        factory, _defaults, regime = builtins[name]
        implementation = ROOT / (factory.__module__.replace(".", "/") + ".py")
        if sha256(implementation.read_bytes()).hexdigest() != entry["implementation_sha256"]:
            raise ValueError("Model implementation changed; publish a new release")
        version = entry["strategy_version"]
        if not isinstance(version, str) or not version or version == entry["parent_version"]:
            raise ValueError("New model release requires a distinct frozen version")
        parameters = entry["parameters"]
        if digest(parameters) != entry["parameter_set_id"]:
            raise ValueError("Released parameter identity changed")
        historical, _report_path = checked_json(entry["historical_result"])
        frozen = Path(entry["historical_archive"])
        if not frozen.is_absolute():
            frozen = ROOT / frozen
        manifest, plan = verify_plugin_archive(frozen)
        if (
            manifest.split not in {"TRAIN", "REGRESSION"}
            or (plan.strategy_id, plan.strategy_version, plan.parameter_set_id)
            != (name, version, digest(parameters))
            or historical.get("plan_hash") != digest(plan)
            or historical.get("status") not in {"CLOSED", "NO_TRADE"}
        ):
            raise ValueError("Historical result does not validate this research candidate")
        paper, _paper_path = checked_json(entry["paper_feedback"])
        if (
            paper.get("venue") != "LOCAL_PAPER"
            or paper.get("simulation_circuit_test_only") is True
            or paper.get("formal_admission") is not False
            or not any(
                p.get("strategy_id") == name
                and p.get("strategy_version") == entry["parent_version"]
                for p in paper.get("local_settlements", [])
            )
        ):
            raise ValueError("Parent model paper feedback is missing")

        # The frozen spec travels with each plan; old open positions are managed
        # from their own archives and are not rewritten by this pointer change.
        class Released(factory):
            spec = replace(factory.spec, strategy_version=version)

        result[name] = (Released, MappingProxyType(parameters), regime)
    return MappingProxyType(result)


def native_demo_release_ready(*, pointer=DEPLOYMENT):
    config = json.loads(pointer.read_bytes())
    if config["active_release"] is None:
        return True
    release, _path = checked_json(config["active_release"])
    for entry in release["strategies"]:
        historical, _history_path = checked_json(entry["historical_result"])
        paper, _paper_path = checked_json(entry["paper_feedback"])
        if (
            paper.get("simulation_circuit_test_only") is True
            or historical.get("cost_complete") is not True
            or not any(
                p.get("strategy_id") == entry["strategy_id"]
                and p.get("strategy_version") == entry["strategy_version"]
                for p in paper.get("local_settlements", [])
            )
        ):
            return False
    return True


def model_status(plugins):
    names = {
        "P01_DUAL_5M": "双向趋势突破（5分钟）",
        "STR011_RANGE_5M_RESEARCH": "震荡均值回归（5分钟）",
        "STR017_FALSE_BREAK_15M_RESEARCH": "假突破反转（15分钟）",
        "STR036_SHORT_HORIZON_5M_RESEARCH": "短线多因子候选A（研究）",
    }
    return {
        name: {
            "version": factory.spec.strategy_version,
            "parameter_set_id": digest(dict(parameters)),
            "display_name": names.get(name, name),
        }
        for name, (factory, parameters, _regime) in plugins.items()
    }
