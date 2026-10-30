import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.validation import batch

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)


def _input(tmp_path: Path, **changes) -> batch.BatchInput:
    pool = tmp_path / "pool_top50.csv"
    pool.write_text("month,symbol,rank,quote_volume\n2024-01,AUSDT,1,1\n", encoding="utf-8")
    values = {"pool": pool, "first_month": "2021-01", "last_month": "2024-12", **changes}
    return batch.BatchInput(**values)


def test_default_batch_is_valid_and_covers_watch_entry_and_hold(tmp_path):
    b = _input(tmp_path)
    assert batch.validate(b, NOW) == []
    assert b.eval_hours == 24 + 5  # 盯盘 24h + 条件等待 1h + 持有 4h
    assert _input(tmp_path, modes=("IMMEDIATE",)).eval_hours == 6


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"last_month": "2026-10"}, "早于本月"),
        ({"first_month": "2025-01", "last_month": "2024-12"}, "不能晚于"),
        ({"first_month": "2021-1"}, "YYYY-MM"),
        ({"split": "SEALED_OOS"}, "数据切分"),
        ({"modes": ()}, "至少选一种"),
        ({"risk_pct": Decimal("2")}, "每笔风险"),
        ({"leverage": 101}, "杠杆"),
        ({"windows_per_symbol": 6}, "每币窗口"),
    ],
)
def test_invalid_batches_are_explained(tmp_path, changes, fragment):
    assert any(fragment in e for e in batch.validate(_input(tmp_path, **changes), NOW))


def test_steps_call_the_cli_in_order_with_frozen_settings(tmp_path):
    b = _input(tmp_path, count=12, leverage=10, risk_pct=Decimal("0.5"))
    config = batch.write_config(b, tmp_path / "b1")
    payload = json.loads(config.read_text(encoding="utf-8"))
    assert payload["risk_fraction"] == "0.005" and payload["exchange_leverage"] == "10"
    steps = batch.plan_steps(b, tmp_path / "b1", config, "abc")
    assert [s.key for s in steps] == ["candidates", "sample", "run"]
    assert steps[0].args[2] == "pool-candidates" and "29" in steps[0].args
    sample = steps[1].args
    assert sample[sample.index("--modes") + 1 : sample.index("--scan-hours")] == (
        "IMMEDIATE", "CONDITIONAL", "SCAN",
    )  # fmt: skip
    assert sample[sample.index("--count") + 1] == "12" and str(config) in sample
    assert steps[2].args[2] == "run-generation"
    no_scan = batch.plan_steps(_input(tmp_path, modes=("IMMEDIATE",)), tmp_path / "x", config, "a")
    assert "--scan-hours" not in no_scan[1].args


def test_progress_lines_are_parsed():
    assert batch.parse_progress("x\nPROGRESS 3/10\nPROGRESS 4/10\n") == (4, 10)
    assert batch.parse_progress("no progress here") is None


def _report(tmp_path: Path) -> Path:
    rows = []
    for symbol, mode, status, r, reasons in [
        ("A", "SCAN", "CLOSED", "2", []), ("A", "SCAN", "CLOSED", "2", []),
        ("B", "SCAN", "CLOSED", "-1", ["LIQUIDATED"]), ("B", "SCAN", "NO_TRADE", None, []),
        ("A", "IMMEDIATE", "NO_TRADE", None, []), ("B", "IMMEDIATE", "ERROR", None, []),
    ]:  # fmt: skip
        rows.append({"symbol": symbol, "mode": mode, "status": status, "r_multiple": r,
                     "reason_codes": reasons})  # fmt: skip
    run = tmp_path / "batch-1" / "run"
    run.mkdir(parents=True)
    report = {"generation": 1, "status": "COMPLETE_WITH_ERRORS", "rows": rows,
              "limitations": ["NO_LIVE_EXECUTION"]}  # fmt: skip
    (run / "BatchReport.json").write_text(json.dumps(report), encoding="utf-8")
    return tmp_path / "batch-1"


def test_summary_is_per_mode_and_clusters_by_coin(tmp_path):
    report = batch.load_report(_report(tmp_path))
    by_mode = {s.mode: s for s in batch.summarize(report["rows"])}
    scan = by_mode["SCAN"]
    assert scan.cases == 4 and scan.trades == 3 and scan.liquidations == 1
    assert scan.win_rate == Decimal(2) / 3 and scan.mean_r == Decimal(1)
    assert scan.mean_of_symbol_mean_r == Decimal("0.5")  # 币 A 均 +2，币 B 均 −1
    assert scan.symbols_with_trades == 2 and scan.symbols_positive == 1
    assert by_mode["IMMEDIATE"].trades == 0 and by_mode["IMMEDIATE"].mean_r is None
    assert "CONDITIONAL" not in by_mode


def test_batch_page_lists_reports_without_running(qapp, tmp_path):
    from app.pages.batch import BatchPage

    _report(tmp_path)
    (tmp_path / "unfinished" / "run").mkdir(parents=True)  # 没有报告的批次不列出
    page = BatchPage(runs_dir=tmp_path)
    assert page.batches.count() == 1 and page.report["generation"] == 1
    assert page.start_button.isEnabled() and not page.cancel_button.isEnabled()
    assert page.leverage.maximum() == batch.runner.LEVERAGE_MAX and page.leverage.value() == 3


def test_main_window_has_batch_page(qapp):
    from app.main_window import MainWindow
    from app.pages.batch import BatchPage

    window = MainWindow(start_page="batch")
    assert isinstance(window.stack.currentWidget(), BatchPage)
