from app.validation.batch import _note


def test_zero_baseline_remains_unknown_and_gets_specific_explanation():
    row = {
        "status": "INCOMPLETE_DATA",
        "reason_codes": ["SCAN_DATA_UNKNOWN"],
        "scan": {"relative_volume_unknown_causes": {"NONPOSITIVE_BASELINE": 288}},
        "net_return": None,
        "decision": None,
    }
    assert "基准为0" in _note(row)
    assert "未生成交易或盈亏结论" in _note(row)
    assert row["status"] == "INCOMPLETE_DATA" and row["net_return"] is None
    old = {**row, "scan": {}}
    assert "基准为0" not in _note(old)  # Old reports cannot acquire invented diagnoses.
