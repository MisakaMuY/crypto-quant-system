import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.validation import runner
from app.validation.results import (
    bar_counts,
    explain,
    fmt_ratio,
    fmt_usdt,
    list_runs,
    load_summary,
    null_note,
)

NOW = datetime(2026, 10, 30, 12, tzinfo=UTC)
T = datetime(2024, 1, 22, tzinfo=UTC)


def test_valid_default_case_passes():
    assert runner.validate(runner.CaseInput("BTCUSDT", T), NOW) == []


@pytest.mark.parametrize(
    ("case", "fragment"),
    [
        (runner.CaseInput("btc", T), "交易对"),
        (runner.CaseInput("BTCUSDT", datetime(2024, 1, 22, 0, 3, tzinfo=UTC)), "5 分钟"),
        (runner.CaseInput("BTCUSDT", T, history_days=10), "历史天数"),
        (runner.CaseInput("BTCUSDT", T, eval_hours=1), "评估时长"),
        (runner.CaseInput("BTCUSDT", T, split="SEALED_OOS"), "数据切分"),
        (runner.CaseInput("BTCUSDT", datetime(2026, 10, 30, tzinfo=UTC)), "上个月底"),
    ],
)
def test_invalid_cases_are_explained(case, fragment):
    assert any(fragment in e for e in runner.validate(case, NOW))


def test_request_payload_has_exact_local_case_request_fields():
    case = runner.CaseInput("BTCUSDT", T)
    payload = runner.request_payload(case, "rid", "abc")
    assert payload == {
        "availability_model": "BAR_CLOSE_ASSUMED",
        "code_version": "abc",
        "decision_at_ms": 1705881600000,
        "evaluation_end_ms": 1705896000000,
        "front_start_ms": 1704067200000,
        "generation": 1,
        "run_id": "rid",
        "seed": 7,
        "split": "TRAIN",
        "symbol": "BTCUSDT",
    }


def test_run_ids_are_unique_per_launch():
    case = runner.CaseInput("BTCUSDT", T)
    a = runner.make_run_id(case, NOW)
    b = runner.make_run_id(case, NOW.replace(second=1))
    assert a != b and a.startswith("BTCUSDT-20240122T0000Z-g1-TRAIN-")


def test_month_span_crosses_month_boundary():
    assert runner.month_span(runner.CaseInput("BTCUSDT", T)) == ("2024-01", "2024-01")
    feb = runner.CaseInput("BTCUSDT", datetime(2024, 2, 10, tzinfo=UTC))
    assert runner.month_span(feb) == ("2024-01", "2024-02")


def test_steps_use_cli_in_order(tmp_path):
    case = runner.CaseInput("BTCUSDT", T)
    request = runner.write_request(case, tmp_path / "run", "rid", "abc")
    steps = runner.plan_steps(case, tmp_path / "run", request)
    assert [s.key for s in steps] == ["data", "prepare", "plan", "run"]
    assert steps[0].args[:3] == ("-m", "data", "download")
    assert all(s.args[:2] == ("-m", "validation_core") for s in steps[1:])
    assert str(runner.COST_PROFILE) in steps[1].args
    assert steps[3].args[-1].endswith("results")
    with pytest.raises(FileExistsError):  # 同一目录不能重复创建
        runner.write_request(case, tmp_path / "run", "rid", "abc")


def _write_results(run_dir: Path, *, net=None, decision="NO_TRADE") -> None:
    res = run_dir / "results"
    res.mkdir(parents=True)
    files = {
        "RunManifest.json": {"run_id": run_dir.name, "symbol": "BTCUSDT",
                             "decision_at_ms": 1705881600000, "split": "TRAIN", "generation": 1},
        "FrozenPlan.json": {"strategy_id": "G1_P01_5M_LONG", "strategy_version": "1.0.0",
                            "decision": decision, "reason_codes": ["TREND_GATE_NOT_PASSED"]},
        "ReplayResult.json": {"status": "CLOSED", "reason_codes": ["X_UNKNOWN"],
                              "initial_equity": "100", "modeled_return": "0.0123",
                              "net_return": net, "modeled_pnl": "1.23", "net_pnl": net,
                              "cost_complete": net is not None, "ledger": [{}, {}],
                              "slippage_sensitivity": [{"slippage_bps": "2", "status": "CLOSED",
                                                        "modeled_return": "0.01",
                                                        "net_return": None}]},
        "LocalDataReceipt.json": {"quality": {"requested_bars": {"history": 10, "future": 4},
                                              "present_bars": {"history": 10, "trade": 4,
                                                               "mark": 3},
                                              "limitations": ["FEE_VENUE_UNVERIFIED", "NEW_ONE"]}},
    }  # fmt: skip
    for name, payload in files.items():
        (res / name).write_text(json.dumps(payload), encoding="utf-8")


def test_summary_keeps_nulls_and_all_limitations(tmp_path):
    _write_results(tmp_path / "r1")
    s = load_summary(tmp_path / "r1")
    assert s.net_return is None and not s.cost_complete
    assert fmt_ratio(s.net_return).startswith("不计算")  # null 不显示成 0
    assert fmt_usdt(s.net_pnl).startswith("不计算")
    assert fmt_ratio("0") == "0.00%"  # NO_TRADE 的已知零收益照常显示
    assert fmt_ratio(s.modeled_return) == "1.23%"
    assert s.limitations == ["FEE_VENUE_UNVERIFIED", "NEW_ONE"]
    assert explain("NEW_ONE") == "NEW_ONE"  # 不认识的代码原样显示
    assert "手续费" in explain("FEE_VENUE_UNVERIFIED")
    assert bar_counts(s) == "历史 10 / 10；成交价 4 / 4；标记价格 4 / 3"


@pytest.mark.parametrize(
    ("status", "cost_complete", "note"),
    [
        ("CENSORED", False, "不计算（数据不足或截尾）"),
        ("INCOMPLETE_DATA", None, "不计算（数据不足或截尾）"),
        ("CLOSED", False, "不计算（成本不完整）"),
        ("CLOSED", None, "不计算（见回放状态与说明）"),  # 模型收益：与成本无关
        ("SOMETHING_NEW", True, "不计算（见回放状态与说明）"),
    ],
)
def test_null_note_follows_replay_status(status, cost_complete, note):
    assert null_note(status, cost_complete) == note
    assert fmt_ratio(None, null_note(status, cost_complete)) == note


def test_incomplete_run_has_no_summary_and_is_not_listed(tmp_path):
    (tmp_path / "failed" / "input").mkdir(parents=True)
    _write_results(tmp_path / "ok")
    assert load_summary(tmp_path / "failed") is None
    assert list_runs(tmp_path) == [tmp_path / "ok"]


def test_page_shows_summary_without_running_anything(qapp, tmp_path):
    from app.pages.validation import ValidationPage

    _write_results(tmp_path / "BTCUSDT-x", net="0.01", decision="LONG")
    page = ValidationPage(runs_dir=tmp_path)
    assert page.runs.count() == 1
    assert page.summary is not None and page.summary.decision == "LONG"
    assert page.start_button.isEnabled() and not page.cancel_button.isEnabled()


def test_page_default_decision_time_is_utc(qapp, tmp_path):
    from app.pages.validation import ValidationPage

    case = ValidationPage(runs_dir=tmp_path).case_input()
    assert case.decision_at == T  # 不能被本地时区（UTC+8）偏移成前一天 16:00


def test_page_rejects_invalid_form_before_creating_anything(qapp, tmp_path):
    from app.pages.validation import ValidationPage

    page = ValidationPage(runs_dir=tmp_path)
    page.symbol.setText("bad symbol")
    page.start()
    assert "交易对" in page.form_error.text()
    assert list(tmp_path.iterdir()) == []
