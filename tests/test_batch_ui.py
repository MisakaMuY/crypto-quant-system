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
        ({"last_month": "2025-03"}, "TRAIN 只能用 2021-01 至 2024-12"),
        ({"split": "VALIDATION"}, "VALIDATION 只能用 2025-01 至 2025-12"),
        ({"split": "VALIDATION", "first_month": "2025-01", "last_month": "2026-02"}, "2025-12"),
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
    assert [s.key for s in steps] == ["candidates", "sample", "run", "feedback"]
    assert steps[0].args[2] == "pool-candidates" and "29" in steps[0].args
    sample = steps[1].args
    assert sample[sample.index("--modes") + 1 : sample.index("--strategies")] == (
        "IMMEDIATE", "CONDITIONAL", "SCAN",
    )  # fmt: skip
    strat_slice = sample[sample.index("--strategies") + 1 : sample.index("--scan-hours")]
    assert set(strat_slice) == set(batch.STRATEGIES)
    assert sample[sample.index("--count") + 1] == "12" and str(config) in sample
    assert steps[2].args[2] == "run-generation"
    no_scan = batch.plan_steps(_input(tmp_path, modes=("IMMEDIATE",)), tmp_path / "x", config, "a")
    assert "--scan-hours" not in no_scan[1].args


def test_progress_lines_are_parsed():
    assert batch.parse_progress("x\nPROGRESS 3/10\nPROGRESS 4/10\n") == (4, 10)
    assert batch.parse_progress("no progress here") is None


def test_failed_and_interrupted_attempts_remain_in_history(qapp, tmp_path, monkeypatch):
    from app.pages.batch import BatchPage

    failed = tmp_path / "failed"
    failed.mkdir()
    (failed / "config.json").write_text("{}")
    (failed / "run.log").write_text("not enough eligible symbols")
    monkeypatch.setattr(batch, "default_pool", lambda: None)
    assert batch.list_batches(tmp_path) == []
    assert batch.list_attempts(tmp_path) == [failed]
    page = BatchPage(tmp_path)
    assert page.batches.count() == 1 and "未生成完整报告" in page.summary.text()
    assert page.generation.maximum() > 999
    assert "S1" in page.baseline_label.text()


def test_too_many_symbols_is_explained_before_launching_sampler(qapp, tmp_path, monkeypatch):
    from app.pages.batch import BatchPage
    from app.validation.runner import Step

    monkeypatch.setattr(batch, "default_pool", lambda: None)
    folder = tmp_path / "batch"
    folder.mkdir()
    (folder / "candidates.json").write_text(
        json.dumps([{"symbol": str(i % 155)} for i in range(600)])
    )
    page = BatchPage(tmp_path)
    page._batch_dir = folder
    page._running_input = _input(tmp_path, count=200)
    page._steps = [Step("sample", "抽样", ())]
    page._step_index = -1
    page.progress.setRange(0, 276)
    page.progress.setValue(276)
    page._next_step()
    assert "155" in page.form_error.text() and "200" in page.form_error.text()
    assert page.progress.value() == 0 and page._proc is None
    assert "155" in (folder / "run.log").read_text(encoding="utf-8")


def _report(tmp_path: Path) -> Path:
    rows, jobs = [], []
    t0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
    for i, (symbol, mode, status, r, reasons, decision) in enumerate([
        ("A", "SCAN", "CLOSED", "2", ["OHLC_MODEL_NOT_LIVE_EXECUTION", "TARGET"], "LONG"),
        ("A", "SCAN", "CLOSED", "2", ["TARGET"], "SHORT"),
        ("B", "SCAN", "CLOSED", "-1", ["LIQUIDATED", "LIQUIDATION_FEE_NOT_MODELED"], "LONG"),
        ("B", "SCAN", "NO_TRADE", None, ["SCAN_NO_SIGNAL"], "NO_TRADE"),
        ("A", "IMMEDIATE", "NO_TRADE", None, ["NO_TRADE"], "NO_TRADE"),
        ("B", "IMMEDIATE", "ERROR", None, [], None),
    ]):  # fmt: skip
        run_id = f"case{i}"
        signal = ["RELATIVE_VOLUME_NOT_CONFIRMED"] if mode == "IMMEDIATE" else reasons
        error = {"message": "Unavailable historical data"} if status == "ERROR" else None
        row = {"run_id": run_id, "mode": mode, "status": status,  # 早期报告没有币种字段
               "decision": decision, "r_multiple": r, "reason_codes": reasons,
               "signal_reasons": signal, "artifact_dir": f"cases/{run_id}",
               "error": error}  # fmt: skip
        if mode == "SCAN":
            row["scan"] = {"signal_at_ms": t0 + i * 3_600_000 + 1_800_000 if r else None}
        rows.append(row)
        jobs.append({"run_id": run_id, "symbol": symbol, "decision_at_ms": t0 + i * 3_600_000})
    run = tmp_path / "batch-1" / "run"
    run.mkdir(parents=True)
    for i, pnl in ((0, "1.9"), (1, "2.1"), (2, "-33.3")):
        result = run / "cases" / f"case{i}" / "results"
        result.mkdir(parents=True)
        (result / "ReplayResult.json").write_text(json.dumps({"modeled_pnl": pnl}), "utf-8")
    report = {"generation": 1, "status": "COMPLETE_WITH_ERRORS", "rows": rows,
              "limitations": ["NO_LIVE_EXECUTION"]}  # fmt: skip
    (run / "BatchReport.json").write_text(json.dumps(report), encoding="utf-8")
    (run / "GenerationSpec.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    return tmp_path / "batch-1"


def test_case_list_shows_coin_time_judgment_and_result_in_plain_words(tmp_path):
    folder = _report(tmp_path)
    cases = batch.case_rows(folder, batch.load_report(folder))
    first = cases[0]
    assert (first.symbol, first.mode, first.decision, first.outcome) == (
        "A",
        "盯盘",
        "做多",
        "已平仓",
    )
    assert f"{first.watch_start:%Y-%m-%d %H:%M}" == "2024-01-01 00:00"
    assert f"{first.decided_at:%H:%M}" == "00:30"  # 盯盘：出信号的时刻，不是 T
    assert first.pnl == Decimal("1.9") and first.r == 2 and "目标" in first.note
    assert cases[2].note.startswith("跳空穿过强平价") and cases[2].pnl == Decimal("-33.3")
    assert cases[3].decided_at is None and "没出现信号" in cases[3].note
    assert cases[4].decided_at == cases[4].watch_start and "成交量" in cases[4].note
    assert cases[5].outcome == "出错" and "Unavailable" in cases[5].note


def test_summary_is_per_mode_and_clusters_by_coin(tmp_path):
    folder = _report(tmp_path)
    rows = batch.report_rows(folder, batch.load_report(folder))
    assert [r["symbol"] for r in rows[:3]] == ["A", "A", "B"]  # 从批次设置补回的币种
    by_mode = {s.mode: s for s in batch.summarize(rows)}
    scan = by_mode["SCAN"]
    assert scan.cases == 4 and scan.trades == 3 and scan.liquidations == 1
    assert scan.win_rate == Decimal(2) / 3 and scan.mean_r == Decimal(1)
    assert scan.mean_of_symbol_mean_r == Decimal("0.5")  # 币 A 均 +2，币 B 均 −1
    assert scan.symbols_with_trades == 2 and scan.symbols_positive == 1
    assert by_mode["IMMEDIATE"].trades == 0 and by_mode["IMMEDIATE"].mean_r is None
    assert "CONDITIONAL" not in by_mode


def test_batch_page_lists_reports_without_running(qapp, tmp_path, monkeypatch):
    from app.pages.batch import BatchPage

    pool = tmp_path / "pool.csv"
    pool.write_text("symbol,month\nBTCUSDT,2024-01\n", encoding="utf-8")
    monkeypatch.setattr(batch, "default_pool", lambda: pool)
    _report(tmp_path)
    (tmp_path / "unfinished" / "run").mkdir(parents=True)  # 没有报告的批次不列出
    page = BatchPage(runs_dir=tmp_path)
    assert page.batches.count() == 1 and page.report["generation"] == 1
    assert page.start_button.isEnabled() and not page.cancel_button.isEnabled()
    assert page.leverage.maximum() == batch.runner.LEVERAGE_MAX and page.leverage.value() == 3
    assert page.auto_seed.isChecked() and not page.seed.isEnabled()
    page.auto_seed.setChecked(False)
    assert page.seed.isEnabled()
    assert page.table.rowCount() == 6 and "共检验 6 次" in page.summary.text()
    page.split.setCurrentText("VALIDATION")  # 换切分时月份自动跟着换（决策 0011）
    assert (page.first_month.text(), page.last_month.text()) == ("2025-01", "2025-12")
    assert batch.validate(page.batch_input(), NOW) == []
    page.split.setCurrentText("TRAIN")
    assert (page.first_month.text(), page.last_month.text()) == ("2021-01", "2024-12")
    assert page.table.item(0, 1).text() == "2024-01-01 00:00"  # 默认按时间先后
    assert "（有成交的 2 个币里 1 个为正）" in page.summary.text()
    assert "盯盘：检验 4 次，成交 3 笔" in page.summary.text()
    page.show_filter.setCurrentText("只看成交的")
    assert page.table.rowCount() == 3
    page.mode_filter.setCurrentText("即时")
    assert page.table.rowCount() == 0 and page.count_label.text() == "显示 0 / 6 条"
    page.show_filter.setCurrentText("全部")
    page.mode_filter.setCurrentText("全部方式")
    page.table.sortItems(6)  # 按盈亏排序：数值顺序，不是文字顺序
    assert page.table.item(0, 6).text() == "—" and page.table.item(5, 6).text() == "+2.10"


def test_main_window_has_batch_page(qapp):
    from app.main_window import MainWindow
    from app.pages.batch import BatchPage

    window = MainWindow(start_page="batch")
    assert isinstance(window.stack.currentWidget(), BatchPage)
