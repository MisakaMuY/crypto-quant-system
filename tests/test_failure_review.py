from validation_core.failure_review import summarize_failures


def inputs(split="TRAIN"):
    statuses = ["NO_TRADE", "ERROR", "INCOMPLETE_DATA", "CLOSED", "REJECTED"]
    jobs = [
        {"run_id": str(i), "strategy": "S1", "split": split, "symbol": "BTCUSDT"} for i in range(5)
    ]
    rows = [
        {
            "run_id": str(i),
            "status": status,
            "split": split,
            "reason_codes": (["STOP"] if status == "CLOSED" else []),
            "r_multiple": "-.4" if status == "CLOSED" else None,
            "net_return": None,
        }
        for i, status in enumerate(statuses)
    ]
    return {"jobs": jobs, "generation": 17}, {"rows": rows}


def test_failure_classes_preserve_normal_no_trade_and_do_not_claim_causation():
    spec, report = inputs()
    summary = summarize_failures(spec, report)
    assert summary["outcome_counts"]["NO_TRADE"] == 1
    assert summary["category_counts"]["DATA_OR_REPLAY_INCOMPLETE"] == 2
    assert summary["category_counts"]["COSTS_UNPRICED"] == 1
    assert summary["category_counts"]["MODELED_LOSS_OBSERVATION"] == 1
    assert summary["generation_label_is_not_strategy_revision"]
    assert all(not case["causal_conclusion"] for case in summary["observations"])
    assert summary["iteration_tasks"][-1]["state"] == "BLOCKED_BY_DATA_OR_COSTS"
    assert (
        not summary["automatic_parameter_changes"] and not summary["automatic_strategy_admission"]
    )


def test_validation_is_report_only_and_sealed_samples_are_not_opened_for_tuning():
    import pytest

    spec, report = inputs("VALIDATION")
    summary = summarize_failures(spec, report)
    assert not any(
        task["action"] == "FREEZE_NEXT_TRAIN_HYPOTHESIS" for task in summary["iteration_tasks"]
    )
    assert summary["iteration_tasks"][-1]["state"] == "REPORT_ONLY"
    spec, report = inputs("SEALED_OOS")
    with pytest.raises(ValueError, match="Sealed"):
        summarize_failures(spec, report)


def test_paper_and_historical_performance_are_not_mixed():
    spec, report = inputs()
    paper = {
        "venue": "LOCAL_PAPER",
        "formal_admission": False,
        "local_settlements": [],
        "contract_reports": [{"failure_counts": {"NO_EXPOSURE": 2}}],
    }
    summary = summarize_failures(spec, report, paper)
    assert summary["paper_feedback"]["failure_counts"] == {"NO_EXPOSURE": 2}
    assert summary["paper_feedback"]["combined_performance_with_backtest"] is False
