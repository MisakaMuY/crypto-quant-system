"""Persistent categories layered on the existing user-owned todo database."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from research.todos import TodoStore

CATEGORIES = (
    "欧易模拟交易",
    "历史回溯与资料收集",
    "策略整合与S2研发",
    "界面与工程",
    "后续实时分析与可视化",
)
CATEGORIES += ("应用响应与性能", "工程排查 · DeepSeek", "总体收尾")
# A checkbox records a narrow delivered result, never overall trading success.
TASKS = [
    (0, "short-history", "修复30/40/60根K线策略请求被拒绝", "PR116；1.0.34实际副本复放通过"),
    (0, "pause-display", "恢复后立即清除旧暂停显示", "PR116；1.0.34运行界面已核验"),
    (0, "unsent-recovery", "修复未发单却永久等待订单的状态", "PR118；1.0.35实际恢复READY"),
    (
        0,
        "exchange-clock",
        "修复时钟偏差造成新报价被误判过期",
        "PR120；1.0.36公开报价probe通过、实际恢复通过",
    ),
    (0, "cost-mode", "部署并验收模拟成本观察模式", None),
    (0, "funding-input", "查清资金费快照失败并给出具体原因", None),
    (0, "entry", "策略自动提交订单并实际成交", None),
    (0, "stop", "逐笔核验策略仓位交易所保护止损", None),
    (0, "exit", "完成策略自动退出和费用对账", None),
    (0, "repeat", "平仓后继续寻找机会并连续完成多轮", None),
    (1, "classify", "区分无信号、输入错误、执行拒绝、未成交及完整成本成交", None),
    (1, "regression", "修复后优先同窗REGRESSION验证，减少重复错误计算", None),
    (1, "dedupe", "优化有效证据去重，重复空仓不凑升级门槛", None),
    (1, "sampling", "优化抽样资源使用，保留随机无信号对照", None),
    (1, "hypothesis", "根据TRAIN证据冻结改进假设并做对照验证", None),
    (
        2,
        "inventory",
        "校正技术与已实现策略范围清单",
        "docs/research/S2/IntegrationRoadmap.md；7插件/默认6个，90卡片分别标明范围",
    ),
    (2, "layers", "技术按数据、环境、信号、风险、执行和组合分层", None),
    (2, "route", "完成可解释的行情适配、候选比较与策略选择", None),
    (2, "adapt", "逐类适配可用技术并列出缺失数据和前置条件", None),
    (2, "s2", "按成交闭环、历史对照和整合证据验收S2", None),
    (3, "navigation", "移除单点测试、转达板、本地模拟交易入口", "1.0.34/1.0.36安装核验为4页"),
    (3, "account-top", "账户读取和刷新选项上移、折叠冗长说明", "PR116；1.0.34桌面布局已核验"),
    (3, "goal-board", "总体目标1分类折叠、完成记录和新增要求归类", None),
    (4, "live-analysis", "选择持仓或分析对象后显示实时数据依据", None),
    (4, "scenario", "实现区分真实K线与不确定情景的可视化", None),
]


class GoalStore(TodoStore):
    def __init__(self, path):
        super().__init__(path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS goal_members("
                "todo_id TEXT PRIMARY KEY, goal TEXT, category TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS goal_view(key TEXT PRIMARY KEY, expanded INTEGER)"
            )

    def attach(self, identity, category):
        if category not in CATEGORIES:
            raise ValueError("未知目标分类")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO goal_members VALUES (?,?,?)",
                (identity, "总体目标1", category),
            )

    def ensure_seed(self):
        existing = {r["id"] for r in self.rows() + self.rows(completed=True)}
        for index, key, title, evidence in TASKS:
            identity = "goal1:" + key
            self.add(
                title,
                "验收范围："
                + title
                + "。"
                + ("完成证据：" + evidence if evidence else "尚未完成；以实际验证结果更新。"),
                identity=identity,
            )
            self.attach(identity, CATEGORIES[index])
            if identity not in existing and evidence:
                self.complete_verified(identity, evidence)

    def ensure_roadmap(self):
        from research.delivery_roadmap import load_plan

        for stage in load_plan()["stages"]:
            for task in stage["tasks"]:
                self.add(
                    task["title"],
                    "负责人：" + task["owner"] + "。验收：" + task["acceptance"],
                    identity=task["id"],
                )
                self.attach(task["id"], task["category"])

    def complete_verified(self, identity, evidence):
        if not evidence.strip():
            raise ValueError("完成必须提供证据")
        at = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT completed_at FROM todos WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise ValueError("事项不存在")
            if row[0]:
                return
            db.execute(
                "UPDATE todos SET completed_at=?,progress=? WHERE id=?",
                (at, "已完成 · 有证据", identity),
            )
            db.execute(
                "INSERT INTO events(todo_id,action,at_utc,payload) VALUES (?,?,?,?)",
                (
                    identity,
                    "AGENT_COMPLETED",
                    at,
                    json.dumps({"evidence": evidence}, ensure_ascii=False),
                ),
            )

    def members(self):
        with closing(sqlite3.connect(self.path)) as db:
            return dict(
                db.execute("SELECT todo_id,category FROM goal_members WHERE goal='总体目标1'")
            )

    def expanded(self, key, default=False):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT expanded FROM goal_view WHERE key=?", (key,)).fetchone()
        return bool(row[0]) if row else default

    def save_expanded(self, key, value):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO goal_view VALUES (?,?) ON CONFLICT(key) "
                "DO UPDATE SET expanded=excluded.expanded",
                (key, int(value)),
            )


def main(argv=None):
    import argparse

    from research.todos import DEFAULT_PATH

    parser = argparse.ArgumentParser(description="总体目标1事项维护")
    parser.add_argument("action", choices=["list", "add", "complete", "deliver"])
    parser.add_argument("--id")
    parser.add_argument("--title")
    parser.add_argument("--detail", default="")
    parser.add_argument("--category", choices=CATEGORIES)
    parser.add_argument("--standalone", action="store_true", help="独立子交付，不改变总体目标分母")
    parser.add_argument("--evidence")
    args = parser.parse_args(argv)
    store = GoalStore(DEFAULT_PATH)
    store.ensure_seed()
    if args.action == "add":
        if not args.title or bool(args.category) == args.standalone:
            parser.error("add requires title and exactly one of category or standalone")
        identity = store.add(args.title, args.detail, identity=args.id)
        if args.category:
            store.attach(identity, args.category)
        print(json.dumps({"ok": True, "id": identity}))
    elif args.action in {"complete", "deliver"}:
        if not args.id or not args.evidence:
            parser.error("complete requires id and evidence")
        if args.action == "deliver":
            store.record_delivery(args.id, args.evidence)
        else:
            store.complete_verified(args.id, args.evidence)
        print(json.dumps({"ok": True, "id": args.id}))
    else:
        print(
            json.dumps(
                {
                    "members": store.members(),
                    "pending": store.rows(),
                    "completed": store.rows(completed=True),
                },
                ensure_ascii=False,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
