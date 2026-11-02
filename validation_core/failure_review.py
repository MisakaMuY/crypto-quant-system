"""Receipt-bound failure observations and a gated research work queue.

This never tunes on validation, invents a cause from a loss, changes a strategy,
or treats a new generation label as model improvement.
"""

import json
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from validation_core.contracts import canonical, digest
from validation_core.generation import load_previous


def summarize_failures(spec, report, paper=None):
    jobs = {j["run_id"]: j for j in spec["jobs"]}
    splits = {j["split"] for j in spec["jobs"]}
    if "SEALED_OOS" in splits:
        raise ValueError("Sealed samples cannot feed iteration review")
    tuning = splits <= {"TRAIN", "REGRESSION"}
    findings = []
    outcomes = Counter()
    categories = Counter()
    by_strategy = defaultdict(Counter)
    no_trade_gates = Counter()
    no_trade_watched_bars = 0
    for row in report["rows"]:
        job = jobs[row["run_id"]]
        status = row["status"]
        codes = row.get("reason_codes", [])
        outcomes[status] += 1
        version = (
            row.get("strategy_version") or row.get("strategy") or job.get("strategy", "UNKNOWN")
        )
        by_strategy[version][status] += 1
        tags = []
        if status in {"ERROR", "INCOMPLETE_DATA", "CENSORED"}:
            tags.append("DATA_OR_REPLAY_INCOMPLETE")
        if status == "CLOSED" and row.get("net_return") is None:
            tags.append("COSTS_UNPRICED")
        if (
            status == "CLOSED"
            and row.get("r_multiple") is not None
            and Decimal(str(row["r_multiple"])) < 0
        ):
            tags.append("MODELED_LOSS_OBSERVATION")
        if any(
            "STOP" in code or code in {"STRUCTURE_FAILED", "NO_FOLLOW_THROUGH", "LIQUIDATED"}
            for code in codes
        ):
            tags.append("EXIT_RULE_OBSERVATION")
        if status in {"REJECTED", "EXPIRED", "CANCELLED"}:
            tags.append("ENTRY_OR_RISK_REVIEW")
        if status == "NO_TRADE":
            by_strategy[version]["NORMAL_NO_TRADE"] += 1
            scan = row.get("scan") or {}
            no_trade_gates.update(scan.get("first_failed_gate_counts", {}))
            no_trade_watched_bars += scan.get("bars_watched", 0)
        for tag in tags:
            categories[tag] += 1
        if tags:
            findings.append(
                {
                    "run_id": row["run_id"],
                    "strategy": job.get("strategy"),
                    "symbol": row.get("symbol") or job.get("symbol"),
                    "split": row["split"],
                    "status": status,
                    "categories": tags,
                    "reason_codes": codes,
                    "artifact_dir": row.get("artifact_dir"),
                    "observed_model_r": row.get("r_multiple"),
                    "net_return": row.get("net_return"),
                    "causal_conclusion": False,
                }
            )
    blockers = [k for k in ("DATA_OR_REPLAY_INCOMPLETE", "COSTS_UNPRICED") if categories[k]]
    tasks = []
    if categories["DATA_OR_REPLAY_INCOMPLETE"]:
        tasks.append(
            {
                "action": "REPAIR_DATA_AND_REPLAY_SAME_FROZEN_CASES",
                "priority": 1,
                "state": "READY_FOR_ENGINEERING",
                "reason": "输入未完整，先修数据，不能算作策略失败或静默剔除。",
            }
        )
    if categories["COSTS_UNPRICED"]:
        tasks.append(
            {
                "action": "PRICE_FEES_SLIPPAGE_AND_FUNDING",
                "priority": 1,
                "state": "READY_FOR_ENGINEERING",
                "reason": "补全净成本前，不用模型R宣称真实收益或准入。",
            }
        )
    if tuning:
        tasks.append(
            {
                "action": "FREEZE_NEXT_TRAIN_HYPOTHESIS",
                "priority": 2,
                "state": "BLOCKED_BY_DATA_OR_COSTS" if blockers else "READY_FOR_RESEARCH_REVIEW",
                "reason": (
                    "从TRAIN诊断形成可检验假设；先登记改动，"
                    "旧窗口只作REGRESSION，新样本排除全部已观察窗口。"
                ),
            }
        )
    else:
        tasks.append(
            {
                "action": "VALIDATION_REPORT_ONLY_NO_PARAMETER_TUNING",
                "priority": 2,
                "state": "REPORT_ONLY",
                "reason": "VALIDATION和独立FORWARD_RESEARCH只作评估报告，不能据此反复调参。",
            }
        )
    paper_summary = {"available": False}
    if paper is not None:
        if paper.get("venue") != "LOCAL_PAPER" or paper.get("formal_admission") is not False:
            raise ValueError("Only identified local research paper feedback may be joined")
        settlements = paper.get("local_settlements", [])
        failures = Counter(paper.get("failure_counts", {}))
        for contract in paper.get("contract_reports", []):
            failures.update(contract.get("failure_counts", {}))
        paper_summary = {
            "available": True,
            "source_kind": "LOCAL_PAPER_MODEL_NOT_EXCHANGE_FILLS",
            "closed_positions": len(settlements),
            "failure_counts": dict(failures),
            "positions": [
                {
                    "strategy_id": p["strategy_id"],
                    "strategy_version": p["strategy_version"],
                    "symbol": p["symbol"],
                    "exit_reason": p["exit_reason"],
                    "modeled_net_pnl": p["modeled_net_pnl"],
                    "trading_fee": p["trading_fee"],
                    "funding_fee": p["funding_fee"],
                    "cost_basis": p["cost_basis"],
                }
                for p in settlements
            ],
            "combined_performance_with_backtest": False,
        }
    return {
        "kind": "RESEARCH_FAILURE_REVIEW_V1",
        "no_trade_observations": {
            "watched_bars": no_trade_watched_bars,
            "first_failed_gate_counts": dict(sorted(no_trade_gates.items())),
            "all_failed_conditions_measured": False,
            "no_trade_is_strategy_failure": False,
            "missed_profit_inferred": False,
        },
        "source_spec_hash": digest(spec),
        "source_report_hash": digest(report),
        "generation_label": spec["generation"],
        "generation_label_is_not_strategy_revision": True,
        "splits": sorted(splits),
        "historical_cases": len(report["rows"]),
        "outcome_counts": dict(outcomes),
        "category_counts": dict(categories),
        "strategy_outcomes": dict(by_strategy),
        "observations": findings,
        "blockers": blockers,
        "paper_feedback": paper_summary,
        "iteration_tasks": tasks,
        "automatic_strategy_admission": False,
        "automatic_parameter_changes": False,
        "historical_validation_success": False,
        "interpretation": "OBSERVATIONS_AND_ACTIONS_NOT_CAUSAL_PROOFS",
    }


def write_failure_review(run: Path, output: Path, paper_path: Path | None = None):
    metadata = json.loads((run / "GenerationSpec.json").read_bytes())
    if any(j["split"] == "SEALED_OOS" for j in metadata["jobs"]):
        raise ValueError("Sealed samples cannot feed iteration review")
    spec, report = load_previous(run)
    paper = json.loads(paper_path.read_bytes()) if paper_path else None
    review = summarize_failures(spec, report, paper)
    provenance = {
        "batch_receipt_sha256": sha256((run / "BatchReceipt.json").read_bytes()).hexdigest(),
        "batch_directory": str(run.resolve()),
        "paper_feedback_sha256": sha256(paper_path.read_bytes()).hexdigest()
        if paper_path
        else None,
    }
    review["sources"] = provenance
    output.mkdir(parents=True, exist_ok=False)
    queue = {
        "kind": "RESEARCH_ITERATION_QUEUE_V1",
        "review_hash": digest(review),
        "parent_spec_hash": digest(spec),
        "tasks": review["iteration_tasks"],
        "auto_trade": False,
        "auto_promote": False,
    }
    for name, payload in [("FailureReview.json", review), ("IterationQueue.json", queue)]:
        (output / name).write_text(canonical(payload) + "\n", encoding="utf-8")
    lines = [
        "# 回溯失败复盘与下一轮待办",
        f"本批代次标签：{spec['generation']}；案例：{review['historical_cases']}。代次标签不是模型升级证明。",
        "正常无交易：" + str(outcomes_count(review, "NO_TRADE")),
        "观察分类：" + canonical(review["category_counts"]),
        "阻塞项：" + (", ".join(review["blockers"]) or "无已识别的数据/费用阻塞；仍需研究审查。"),
        "## 下一步",
        *[
            "- " + task["reason"] + "（" + task["state"] + "）"
            for task in review["iteration_tasks"]
        ],
        "## 口径",
        "失败标签是观察，不是因果证明；未成交与无信号不算已成交亏损。",
        "历史回溯与本地模拟结果按来源和策略版本分开，不合并成收益成绩；未自动晋级或改参数。",
    ]
    (output / "Review.md").write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    checks = {p.name: sha256(p.read_bytes()).hexdigest() for p in output.iterdir()}
    (output / "ReviewReceipt.json").write_text(
        canonical(
            {"kind": "REVIEW_FILE_HASHES_NOT_BATCH_RECEIPT", "sources": provenance, "files": checks}
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "kind": review["kind"],
        "output": str(output),
        "blockers": review["blockers"],
        "categories": review["category_counts"],
        "tasks": queue["tasks"],
    }


def outcomes_count(review, status):
    return review["outcome_counts"].get(status, 0)
