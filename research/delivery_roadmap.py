import json
from pathlib import Path

PLAN = Path(__file__).resolve().parents[1] / "config/delivery_roadmap.json"


def load_plan():
    return json.loads(PLAN.read_bytes())


def progress(store):
    plan = load_plan()
    rows = {r["id"]: r for r in store.rows() + store.rows(completed=True)}
    members = store.members()
    stages = []
    known = set()
    for stage in plan["stages"]:
        tasks = [
            dict(t, completed=bool(rows.get(t["id"], {}).get("completed_at")))
            for t in stage["tasks"]
        ]
        known.update(t["id"] for t in tasks)
        stages.append(dict(stage, tasks=tasks, done=sum(t["completed"] for t in tasks)))
    extras = [
        dict(
            id=i,
            title=rows[i]["title"],
            owner="Codex",
            acceptance=rows[i]["detail"],
            completed=bool(rows[i]["completed_at"]),
        )
        for i in members
        if i not in known and i in rows
    ]
    if extras:
        stages.append(
            dict(
                id="extra",
                title="新增要求",
                depends_on=[],
                tasks=extras,
                done=sum(t["completed"] for t in extras),
            )
        )
    done = sum(s["done"] for s in stages)
    total = sum(len(s["tasks"]) for s in stages)
    finished = {s["id"] for s in stages if s["done"] == len(s["tasks"])}
    available = [
        s for s in stages if s["done"] < len(s["tasks"]) and set(s["depends_on"]) <= finished
    ]
    next_task = next(
        (t for s in available for t in s["tasks"] if not t["completed"] and t["owner"] == "Codex"),
        None,
    )
    return dict(
        stages=stages,
        done=done,
        total=total,
        percent=done * 100 // total if total else 0,
        next=next_task,
    )
