import json
import shutil
from dataclasses import replace
from decimal import Decimal as D

import pytest

from research.baseline import BASELINE, POINTER, ROOT, baseline_path, load_baseline, strategy_rows
from research.diagnostics import TRAIN_START, diagnose, fit_transform, ranks
from research.features import causal_features
from validation_core.contracts import Bar

STEP = 300_000


def bars(count=100, start=TRAIN_START):
    return tuple(
        Bar(
            start + i * STEP,
            start + (i + 1) * STEP,
            D(100 + i),
            D(102 + i),
            D(99 + i),
            D(101 + i),
            D(1000),
            start + (i + 1) * STEP,
        )
        for i in range(count)
    )


def test_features_are_causal_and_keep_large_real_price_changes():
    history = bars()
    values = causal_features(history, history[-1].end_ms, STEP)
    assert values["rsi14_wilder"] == 100 and values["log_return_volatility_20"] > 0
    changed = (*history[:-1], replace(history[-1], close=D(1000), high=D(1001)))
    assert causal_features(changed, changed[-1].end_ms, STEP)["log_return_1"] > 1
    assert history[-1].close == 200
    with pytest.raises(ValueError, match="future"):
        causal_features(history, history[-2].end_ms, STEP)
    with pytest.raises(ValueError, match="incomplete"):
        causal_features((*history[:50], *history[51:]), history[-1].end_ms, STEP)


def test_feature_missing_availability_or_stale_bar_never_becomes_zero():
    history = bars()
    with pytest.raises(ValueError):
        causal_features(
            (*history[:-1], replace(history[-1], available_at_ms=None)), history[-1].end_ms, STEP
        )
    with pytest.raises(ValueError, match="stale"):
        causal_features(history, history[-1].end_ms + STEP, STEP)
    assert (
        causal_features(
            tuple(replace(b, open=D(100), high=D(100), low=D(100), close=D(100)) for b in history),
            history[-1].end_ms,
            STEP,
        )["rsi14_wilder"]
        == 50
    )


def test_transform_fits_only_train_then_freezes_for_later_observations():
    data = [(TRAIN_START + i * STEP, D(i)) for i in range(100)]
    frozen = fit_transform(data, split="TRAIN")
    assert frozen.lower == 1 and frozen.upper == 98
    before = frozen.training_input_hash
    assert (
        frozen.transform(D(10000), decision_at_ms=data[-1][0] + STEP)
        == (frozen.upper - frozen.mean) / frozen.scale
    )
    assert frozen.training_input_hash == before
    for split in ("VALIDATION", "REGRESSION", "SEALED_OOS"):
        with pytest.raises(ValueError, match="TRAIN"):
            fit_transform(data, split=split)
    with pytest.raises(ValueError, match="later"):
        frozen.transform(D(10), decision_at_ms=data[-1][0])


def test_factor_diagnostics_have_label_boundaries_and_no_admission():
    report = diagnose(bars(120), STEP, split="TRAIN", horizon_bars=3)
    assert report["samples"] == 16
    assert report["formal_admission"] is False
    assert report["historical_validation_success"] is False
    assert report["results"]["rsi14_wilder"]["pearson_ic"] is None
    assert ranks([D(1), D(1), D(2)]) == [D("1.5"), D("1.5"), D(3)]
    with pytest.raises(ValueError, match="TRAIN"):
        diagnose(bars(), STEP, split="VALIDATION")
    with pytest.raises(ValueError, match="TRAIN"):
        diagnose(bars(start=1_767_225_600_000), STEP, split="TRAIN")


def test_s1_inventory_preserves_ideas_and_does_not_admit_runtime_plugins(tmp_path):
    baseline = load_baseline()
    rows = strategy_rows()
    assert len(rows) == 97 and len(baseline["research_plugins"]) == 7
    assert all(r["trade_enabled"] is False for r in rows)
    assert baseline["historical_validation_success"] is False
    references = [BASELINE, *(s["path"] for s in baseline["sources"])]
    if (ROOT / POINTER).is_file():
        references.extend([POINTER, str(baseline_path().relative_to(ROOT))])
    if baseline.get("previous_revision"):
        references.append(baseline["previous_revision"]["path"])
    for source in references:
        dest = tmp_path / source
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / source, dest)
    assert load_baseline(tmp_path) == baseline
    changed = tmp_path / baseline["sources"][0]["path"]
    changed.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        load_baseline(tmp_path)


def test_sealed_snapshot_rejects_before_reading_any_result(tmp_path):
    from research.evidence import observed_evidence

    (tmp_path / "GenerationSpec.json").write_text(json.dumps({"jobs": [{"split": "SEALED_OOS"}]}))
    # No result or receipt exists: rejecting sealed metadata must be the first step.
    with pytest.raises(ValueError, match="Sealed"):
        observed_evidence([{"kind": "BATCH", "path": str(tmp_path)}])


def test_revision_pointer_cannot_escape_or_accept_a_changed_manifest(tmp_path):
    pointer = tmp_path / POINTER
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "active": {
                    "path": "../foreign.json",
                    "sha256": "0" * 64,
                },
            }
        )
    )
    with pytest.raises(ValueError, match="escaped"):
        baseline_path(tmp_path)
    path = tmp_path / "docs/research/S1/revisions/1.0.1.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    pointer.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "active": {
                    "path": str(path.relative_to(tmp_path)),
                    "sha256": "0" * 64,
                },
            }
        )
    )
    with pytest.raises(ValueError, match="checksum"):
        baseline_path(tmp_path)


def test_revision_reference_handles_windows_checkout_line_endings(tmp_path):
    from hashlib import sha256

    pointer = tmp_path / POINTER
    pointer.parent.mkdir(parents=True)
    path = tmp_path / "docs/research/S1/revisions/1.0.1.json"
    path.parent.mkdir(parents=True)
    raw = b'{\n  "version": "1.0.1"\n}\n'
    path.write_bytes(raw.replace(b"\n", b"\r\n"))
    pointer.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "active": {
                    "path": str(path.relative_to(tmp_path)),
                    "hash_mode": "TEXT_LF",
                    "sha256": sha256(raw).hexdigest(),
                },
            }
        )
    )
    assert baseline_path(tmp_path) == path
    path.write_bytes(raw.replace(b"1.0.1", b"1.0.2"))
    with pytest.raises(ValueError, match="checksum"):
        baseline_path(tmp_path)


def test_new_sampling_excludes_union_including_warmup_but_regression_is_explicit(monkeypatch):
    from research.evidence import isolate_candidates

    observed = [{"symbol": "BTCUSDT", "front_start_ms": 600000, "evaluation_end_ms": 1200000}]
    monkeypatch.setattr(
        "research.evidence.observed_evidence",
        lambda _: {
            "sources": [],
            "observed_windows": observed,
        },
    )
    rows = [
        {
            "symbol": "BTCUSDT",
            "front_start_ms": 1200000,
            "evaluation_end_ms": 1800000,
            "decision_at_ms": 1500000,
            "split": "TRAIN",
        },
        {
            "symbol": "ETHUSDT",
            "front_start_ms": 1200000,
            "evaluation_end_ms": 1800000,
            "decision_at_ms": 1500000,
            "split": "TRAIN",
        },
    ]
    eligible, receipt = isolate_candidates(rows, [])
    assert [r["symbol"] for r in eligible] == ["ETHUSDT"]
    assert receipt["candidates_before"] == 2 and receipt["candidates_after"] == 1
    assert len(isolate_candidates([{**r, "split": "REGRESSION"} for r in rows], [])[0]) == 2


def test_research_page_shows_s1_and_separate_runtime_research_plugins(qapp):
    from app.pages.research import ResearchPage

    page = ResearchPage()
    assert "90" in page.summary.text() and "S1" in page.summary.text()
    assert page.table.rowCount() == 97
    assert "专用实验候选1个" in page.summary.text()
    assert "尚未实现" in page.workflow.text()
    assert "工程版" in page.summary.text() and "第1代" in page.summary.text()
    assert page.table.columnCount() == 7
    page.show_strategy_details(32, 1)
    assert "STR-033" in page.details.toPlainText()
    assert "所需数据" in page.details.toPlainText()
    assert "当前不适用" in page.table.item(32, 4).text()
    assert "未正式准入" in page.table.item(90, 6).text()


def test_knowledge_applicability_is_separate_from_implementation_and_admission():
    rows = strategy_rows()
    assert sum("当前不适用" in r["scope_label"] for r in rows) == 10
    assert sum(r["scope"] == "CRYPTO_CORE" for r in rows) == 80
    assert {r["role"] for r in rows[:90]} == {
        "交易信号候选",
        "风险过滤方法",
        "组合分配方法",
        "订单执行方法",
    }
    for row in rows:
        assert row["trade_enabled"] is False and row["details"]
    assert next(r for r in rows if r["id"] == "STR-036")["version"] == "0.1.0"
