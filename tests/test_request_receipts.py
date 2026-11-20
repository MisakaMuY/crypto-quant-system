import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from research.collector import Collector


def test_engineering_ack_never_consumes_unreviewed_research_and_can_be_requested_again(tmp_path):
    c = Collector(tmp_path)
    c.ingest([{"identity": str(i)} for i in range(100)])
    r = c.request_review("USER_HELP", category="ENGINEERING_HELP")
    immutable = (tmp_path / "requests" / (r["id"] + ".json")).read_bytes()
    c.acknowledge(r["id"])
    c.acknowledge(r["id"])
    assert c.status()["reviewed_count"] == 0 and c.status()["since_last_review"] == 100
    assert c.request_rows()[0]["state"] == "REVIEWED"
    assert (tmp_path / "requests" / (r["id"] + ".json")).read_bytes() == immutable
    new = c.request_review("USER_HELP", category="ENGINEERING_HELP")
    assert new["id"] != r["id"]
    assert c.request_review("USER_HELP", category="ENGINEERING_HELP") == new


def test_research_ack_only_consumes_frozen_prefix_and_keeps_new_evidence(tmp_path):
    c = Collector(tmp_path)
    c.ingest([{"identity": str(i)} for i in range(100)])
    r = c.request_review("REVIEW")
    c.ingest([{"identity": "new"}])
    c.acknowledge(r["id"])
    c.acknowledge(r["id"])
    assert c.status()["since_last_review"] == 1 and c.status()["reviewed_count"] == 100
    assert c.request_rows()[0]["state"] == "REVIEWED"


@pytest.mark.parametrize("change", [{"category": "UNKNOWN"}, {"new_observations": 1001}])
def test_invalid_review_payload_cannot_partially_ack_or_advance_watermark(tmp_path, change):
    c = Collector(tmp_path)
    r = c.request_review("REVIEW")
    with sqlite3.connect(c.path) as db:
        db.execute(
            "UPDATE requests SET payload=? WHERE id=?", (json.dumps({**r, **change}), r["id"])
        )
    with pytest.raises(ValueError):
        c.acknowledge(r["id"])
    assert c.status()["reviewed_count"] == 0
    assert len(c.status()["pending_requests"]) == 1


def test_simultaneous_button_requests_share_one_pending_receipt(tmp_path):
    Collector(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        requests = list(
            pool.map(
                lambda _: Collector(tmp_path).request_review("HELP", category="ENGINEERING_HELP"),
                range(4),
            )
        )
    assert len({r["id"] for r in requests}) == 1
    assert len(Collector(tmp_path).request_rows()) == 1


def test_pending_engineering_request_does_not_suppress_threshold_review(tmp_path):
    c = Collector(tmp_path)
    c.start([], threshold=100)
    c.request_review("HELP", category="ENGINEERING_HELP")
    c.tick([{"identity": str(i)} for i in range(100)])
    assert {r["category"] for r in c.status()["pending_requests"]} == {
        "ENGINEERING_HELP",
        "ITERATION_REVIEW",
    }


def test_desktop_receipt_uses_real_database_state_and_explains_the_schedule(
    qapp, tmp_path, monkeypatch
):
    from app.pages import research

    c = Collector(tmp_path)
    monkeypatch.setattr(research, "Collector", lambda: c)
    page = research.ResearchPage()
    page.request_upgrade()
    r = c.status()["pending_requests"][0]
    assert r["id"] in page.request_receipt.text()
    assert "不设置定时任务" in page.contact_note.text() and "不是即时" in page.contact_note.text()
    assert page.request_table.item(0, 0).text() == "量策复盘 · 待处理 1 条 / 共 1 条"
    assert page.request_table.item(1, 3).text() == "待Codex处理"
    c.acknowledge(r["id"])
    page.refresh_collection()
    assert page.request_table.item(0, 0).text() == "量策复盘 · 待处理 0 条 / 共 1 条"
    assert page.request_table.item(1, 3).text() == "已处理（不代表已升级）"
    page.request_upgrade()
    assert len(c.request_rows()) == 2
    assert page.request_table.item(0, 0).text() == "量策复盘 · 待处理 1 条 / 共 2 条"
    assert page.request_table.item(1, 3).text() == "待Codex处理"
