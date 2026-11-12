import json
from dataclasses import replace
from hashlib import sha256

import pytest

from execution import model_release
from tests.validation_core.test_range_reversion import STEP, fixture
from tests.validation_core.test_research_core import setup_case
from validation_core.__main__ import run_files
from validation_core.contracts import Bar, SourceRef, canonical, digest
from validation_core.plugins import generate_frozen_plan
from validation_strategies.range_reversion import PARAMETERS, RangeReversionPlugin


def candidate(tmp_path, monkeypatch):
    # Synthetic deployment test only: generate the same immutable archives and
    # replay output as the research tools, never a production admission receipt.
    original = model_release.ROOT
    copied = tmp_path / "validation_strategies" / "range_reversion.py"
    copied.parent.mkdir()
    copied.write_bytes((original / "validation_strategies" / "range_reversion.py").read_bytes())
    monkeypatch.setattr(model_release, "ROOT", tmp_path)
    builtins = {"STR011_RANGE_5M_RESEARCH": (RangeReversionPlugin, PARAMETERS, "RANGE")}
    m, _plan, cfg, _bars = setup_case()
    history = fixture()
    future = tuple(
        Bar(i * STEP, (i + 1) * STEP, "198", "199", "197", "198", "1", (i + 1) * STEP)
        for i in range(100, 110)
    )
    trade = tmp_path / "trade.json"
    trade.write_text(canonical(history + future), encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(canonical(cfg), encoding="utf-8")
    m = replace(
        m,
        run_id="synthetic-release-test",
        decision_at_ms=100 * STEP,
        evaluation_end_ms=110 * STEP,
        sources=(SourceRef("TRADE_OHLCV", "trade.json", sha256(trade.read_bytes()).hexdigest()),),
    )
    plugin = RangeReversionPlugin()
    plugin.spec = replace(plugin.spec, strategy_version="0.1.1-test")
    params = dict(PARAMETERS) | {"side_policy": "SHORT"}
    frozen = tmp_path / "historical-plan"
    plan = generate_frozen_plan(plugin, m, params, history, frozen)
    result = tmp_path / "historical-result"
    run_files(frozen / "frozen.json", config, trade, result)
    feedback = tmp_path / "paper.json"
    feedback.write_text(
        json.dumps(
            {
                "venue": "LOCAL_PAPER",
                "formal_admission": False,
                "local_settlements": [
                    {
                        "strategy_id": plugin.spec.strategy_id,
                        "strategy_version": "0.1.0",
                        "modeled_net_pnl": "-1",
                        "synthetic_test": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def ref(path):
        return {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}

    release = {
        "kind": "RESEARCH_MODEL_RELEASE_V1",
        "formal_admission": False,
        "change_reason": "SYNTHETIC TEST: isolate short-side research",
        "runtime_sha256": model_release.implementation_hashes(builtins)["runtime_sha256"],
        "strategies": [
            {
                "strategy_id": plugin.spec.strategy_id,
                "strategy_version": plugin.spec.strategy_version,
                "parent_version": "0.1.0",
                "implementation_sha256": sha256(copied.read_bytes()).hexdigest(),
                "parameters": params,
                "parameter_set_id": digest(params),
                "historical_archive": str(frozen),
                "historical_result": ref(result / "ReplayResult.json"),
                "paper_feedback": ref(feedback),
            }
        ],
    }
    directory = tmp_path / "docs" / "strategy_releases"
    directory.mkdir(parents=True)
    released = directory / "synthetic-test.json"
    released.write_text(json.dumps(release), encoding="utf-8")
    pointer = tmp_path / "pointer.json"
    pointer.write_text(
        json.dumps({"schema_version": "1.0", "active_release": ref(released)}), encoding="utf-8"
    )
    return builtins, pointer, released, feedback, plan


def test_published_research_version_is_used_by_new_plans_without_changing_old_factory(
    tmp_path, monkeypatch
):
    builtins, pointer, released, feedback, plan = candidate(tmp_path, monkeypatch)
    bindings = model_release.released_plugins(builtins, pointer=pointer)
    factory, params, _regime = bindings["STR011_RANGE_5M_RESEARCH"]
    assert factory.spec.strategy_version == "0.1.1-test" and params["side_policy"] == "SHORT"
    assert RangeReversionPlugin.spec.strategy_version == "0.1.0"
    assert model_release.native_demo_release_ready(pointer=pointer) is False
    assert plan.strategy_version == "0.1.1-test"


def test_tampered_evidence_blocks_model_updates(tmp_path, monkeypatch):
    builtins, pointer, released, feedback, plan = candidate(tmp_path, monkeypatch)
    feedback.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        model_release.released_plugins(builtins, pointer=pointer)


def test_code_changes_require_worker_restart_and_cannot_silently_use_old_loaded_classes(
    monkeypatch,
):
    from execution import live_engine

    monkeypatch.setattr(live_engine, "implementation_hashes", lambda _: {"changed": "yes"})
    with pytest.raises(model_release.ModelCodeChanged, match="RESTART_REQUIRED"):
        live_engine.deployed_plugins()


def test_open_position_keeps_frozen_version_after_new_entry_version_changes(tmp_path, monkeypatch):
    from tests.test_local_paper import paper

    engine, client, store, now, scan = paper(tmp_path)
    assert engine.cycle(scan) == "OPEN"
    monkeypatch.setattr(
        "execution.live_engine.research_versions",
        lambda: (("STR011_RANGE_5M_RESEARCH", "0.1.1-test"),),
    )
    now[0] += 8 * STEP
    assert engine.manage() == "READY"
    assert engine.broker.closed()[0]["strategy_version"] == "0.1.0"
