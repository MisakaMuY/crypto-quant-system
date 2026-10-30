import json
from dataclasses import replace

import pytest

from validation_core.contracts import Bar, FrozenPlan, RunManifest, SourceRef, digest
from validation_core.plugins import (
    BackgroundObservation,
    PluginSpec,
    background_asof,
    generate_frozen_plan,
    verify_plugin_archive,
)
from validation_core.replay import SimulationConfig


def inputs():
    cfg = SimulationConfig()
    manifest = RunManifest(
        "plugin-toy",
        1,
        7,
        "TOY",
        300_000,
        300_000,
        0,
        900_000,
        1_800_000,
        "TRAIN",
        "100",
        "fixture",
        digest(cfg),
        (SourceRef("TRADE_OHLCV", "fixture://trade", "0" * 64),),
    )
    bars = tuple(
        Bar(i * 300_000, (i + 1) * 300_000, "100", "101", "99", "100", "1") for i in range(3)
    )
    return manifest, bars


class ToyPlugin:
    spec = PluginSpec("TOY_PLUGIN", "1", 300_000, 2, True, ("IMMEDIATE",))

    def __init__(self):
        self.calls = 0
        self.seen = None

    def analyze(self, history, context):
        self.calls += 1
        self.seen = (history, context)
        return FrozenPlan(
            "plugin-case",
            digest(context.manifest),
            self.spec.strategy_id,
            self.spec.strategy_version,
            context.parameter_set_id,
            context.manifest.decision_at_ms,
            "IMMEDIATE",
            "NO_TRADE",
            ("NO_SIGNAL",),
            1_200_000,
            600_000,
            None,
            None,
            "MARK",
            None,
            None,
            None,
        )


def test_plugin_gets_readonly_prefix_and_archives_no_trade(tmp_path):
    manifest, bars = inputs()
    plugin = ToyPlugin()
    plan = generate_frozen_plan(
        plugin, manifest, {"nested": {"threshold": "1.5"}}, bars, tmp_path / "case"
    )
    assert plan.decision == "NO_TRADE"
    assert verify_plugin_archive(tmp_path / "case") == (manifest, plan)
    with pytest.raises(TypeError):
        plugin.seen[1].parameters["nested"]["threshold"] = "999"
    assert plugin.calls == 1 and len(plugin.seen[0]) == 3
    with pytest.raises(FileExistsError):
        generate_frozen_plan(plugin, manifest, {}, bars, tmp_path / "case")
    assert plugin.calls == 1


@pytest.mark.parametrize("bad", ["future", "gap", "volume", "short", "late"])
def test_bad_data_never_reaches_plugin(tmp_path, bad):
    manifest, bars = inputs()
    if bad == "future":
        bars += (Bar(900_000, 1_200_000, "100", "101", "99", "100", "1"),)
    if bad == "gap":
        bars = (bars[0], bars[2])
    if bad == "volume":
        bars = bars[:2] + (replace(bars[2], volume=None),)
    if bad == "short":
        bars = bars[-1:]
    if bad == "late":
        bars = bars[:2] + (replace(bars[2], available_at_ms=900_001),)
    plugin = ToyPlugin()
    with pytest.raises(ValueError):
        generate_frozen_plan(plugin, manifest, {}, bars, tmp_path / "bad")
    assert plugin.calls == 0 and not (tmp_path / "bad").exists()


@pytest.mark.parametrize("bad", ["identity", "parameters", "time", "type"])
def test_wrong_outputs_are_not_frozen(tmp_path, bad):
    manifest, bars = inputs()

    class Broken(ToyPlugin):
        def analyze(self, history, context):
            plan = super().analyze(history, context)
            if bad == "identity":
                return replace(plan, strategy_id="OTHER")
            if bad == "parameters":
                return replace(plan, parameter_set_id="wrong")
            if bad == "time":
                return replace(plan, known_at_ms=900_001)
            return {"quantity": 100}

    with pytest.raises(ValueError):
        generate_frozen_plan(Broken(), manifest, {}, bars, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_parameter_float_and_archive_change_are_rejected(tmp_path):
    manifest, bars = inputs()
    with pytest.raises(ValueError):
        generate_frozen_plan(ToyPlugin(), manifest, {"threshold": 1.5}, bars, tmp_path / "float")
    root = tmp_path / "case"
    generate_frozen_plan(ToyPlugin(), manifest, {}, bars, root)
    (root / "ParameterSet.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="archive changed"):
        verify_plugin_archive(root)


def observation(vintage, release, value):
    return BackgroundObservation(
        "TOY_CPI", 300_000, release, release, vintage, value, "percent", "fixture://macro"
    )


def test_macro_latest_revision_not_backfilled_into_past(tmp_path):
    old, new = observation("v1", 600_000, "1"), observation("v2", 1_200_000, "2")
    assert background_asof((old, new), 900_000) == (old,)
    assert background_asof((old, new, new), 900_000) == (old,)
    assert background_asof((old, new), 1_300_000) == (new,)
    manifest, bars = inputs()
    plugin = ToyPlugin()
    root = tmp_path / "case"
    generate_frozen_plan(plugin, manifest, {}, bars, root, (old, new))
    assert plugin.seen[1].background == (old,)
    snapshot = json.loads((root / "BackgroundSnapshot.json").read_text())
    assert snapshot["observations"][0]["vintage_id"] == "v1"
    assert "v2" not in (root / "BackgroundSnapshot.json").read_text()


def test_macro_missing_value_and_ambiguous_revisions():
    assert background_asof((observation("missing", 600_000, None),), 900_000)[0].value is None
    with pytest.raises(ValueError, match="Ambiguous"):
        background_asof((observation("a", 600_000, "1"), observation("b", 600_000, "2")), 900_000)


def test_older_simultaneous_revisions_rejected_regardless_of_input_order():
    rows = (
        observation("new", 800_000, "3"),
        observation("a", 600_000, "1"),
        observation("b", 600_000, "2"),
    )
    with pytest.raises(ValueError, match="Ambiguous"):
        background_asof(rows, 900_000)


def test_history_tampering_rejected_before_future_file_access(tmp_path):
    from validation_core.__main__ import run_files

    manifest, bars = inputs()
    root = tmp_path / "case"
    generate_frozen_plan(ToyPlugin(), manifest, {}, bars, root)
    (root / "HistoryPrefix.json").write_text("[]")
    missing = tmp_path / "not-present.json"
    with pytest.raises(ValueError, match="archive changed"):
        run_files(root / "frozen.json", missing, missing, tmp_path / "result")
