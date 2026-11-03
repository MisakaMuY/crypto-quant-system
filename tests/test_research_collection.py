from decimal import Decimal as D

from research.collector import Collector
from research.universe_modes import select_universe


def test_iteration_button_is_distinct_deduplicated_and_default_threshold_is_100(
    qapp, tmp_path, monkeypatch
):
    from app.pages.research import ResearchPage

    collector = Collector(tmp_path)
    monkeypatch.setattr("app.pages.research.Collector", lambda: collector)
    page = ResearchPage()
    assert page.threshold.value() == 100
    page.request_upgrade()
    page.request_upgrade()
    page.request_help()
    requests = collector.status()["pending_requests"]
    assert len(requests) == 2
    assert {r["category"] for r in requests} == {"ITERATION_REVIEW", "ENGINEERING_HELP"}
    assert all(r["automatic_trade_authorization"] is False for r in requests)
    assert collector.status()["enabled"] is False
    page.threshold.setValue(150)
    page.save_threshold()
    assert collector.status()["threshold"] == 150 and not collector.status()["enabled"]


def test_collection_watermarks_old_data_deduplicates_and_only_requests_review(tmp_path):
    collector = Collector(tmp_path)
    old = [{"identity": "old", "source": "HISTORICAL_REPLAY"}]
    collector.start(old, threshold=10)
    collector.tick(old)
    assert collector.status()["new_observations"] == 0
    new = [{"identity": f"new{i}", "source": "LOCAL_PAPER_MODEL"} for i in range(10)]
    collector.tick(old + new)
    collector.tick(old + new)
    state = collector.status()
    assert state["new_observations"] == 10 and len(state["pending_requests"]) == 1
    request = state["pending_requests"][0]
    assert request["automatic_trade_authorization"] is False and request["baseline"] == "S1"
    assert len(list((tmp_path / "requests").glob("*.json"))) == 1
    collector.tick([{"identity": "during_review", "source": "LOCAL_PAPER_MODEL"}])
    collector.acknowledge(request["id"])
    assert collector.status()["since_last_review"] == 1
    collector.tick(old + new)
    assert not collector.status()["pending_requests"]
    collector.update(enabled=False)
    collector.tick([{"identity": "ignored"}])
    assert collector.status()["new_observations"] == 11


def test_engineering_contact_is_persistent_and_does_not_need_threshold(tmp_path):
    collector = Collector(tmp_path)
    first = collector.request_review("INPUT_UNVERIFIABLE", category="ENGINEERING_HELP")
    second = Collector(tmp_path).request_review("INPUT_UNVERIFIABLE", category="ENGINEERING_HELP")
    assert first == second
    assert len(collector.status()["pending_requests"]) == 1


def test_runtime_error_and_circuit_request_help_without_unlocking_risk(tmp_path):
    collector = Collector(tmp_path)
    collector.start([], threshold=50)
    collector.update(heartbeat_ms=1000, launch_requested_at_ms=1)
    runtime = {
        "execution_enabled": True,
        "started_at_ms": 1,
        "heartbeat_ms": 1000,
        "status": "LOCAL_PAPER_DATA_UNKNOWN",
        "error": "ValueError",
        "pause_requested": True,
        "circuit": {"latched": True},
    }
    collector.check_health(runtime, now_ms=2000)
    collector.check_health(runtime, now_ms=3000)
    assert len(collector.status()["pending_requests"]) == 2
    assert runtime["pause_requested"] is True and runtime["circuit"]["latched"] is True


def test_stopped_enabled_services_generate_deduplicated_help_without_threshold(tmp_path):
    collector = Collector(tmp_path)
    collector.start([], threshold=50)
    collector.update(heartbeat_ms=10, launch_requested_at_ms=1)
    runtime = {"execution_enabled": True, "status": "LOCAL_PAPER_RUNNING", "heartbeat_ms": 20}
    assert len(collector.check_health(runtime, now_ms=100_000)) == 2
    collector.check_health(runtime, now_ms=200_000)
    assert len(collector.status()["pending_requests"]) == 2
    assert collector.status()["since_last_review"] == 0
    collector.update(enabled=False)
    assert collector.check_health(runtime, now_ms=300_000) == []


def test_collection_start_has_a_short_health_grace_and_ui_reports_task_start_failure(
    qapp, tmp_path, monkeypatch
):

    from app.pages.research import ResearchPage

    collector = Collector(tmp_path)
    collector.start([], threshold=50)
    now = collector.settings()["launch_requested_at_ms"]
    assert collector.check_health(None, now_ms=now + 89_999) == []
    collector.update(enabled=False)
    monkeypatch.setattr("app.pages.research.Collector", lambda: collector)
    monkeypatch.setattr("app.pages.research.observations", lambda **_: [])

    def failed_start():
        raise RuntimeError("WINDOWS_BACKGROUND_TASK_NOT_STARTED")

    monkeypatch.setattr("app.pages.research.spawn_collector", failed_start)
    page = ResearchPage()
    page.start_collection()
    assert "未能启动" in page.collection_label.text()


def test_mainstream_research_track_keeps_same_eligibility_and_uses_turnover_order():
    rows = [{"instrument": f"C{i}-USDT-SWAP", "turnover_30d_usdt": str(i)} for i in range(50)]
    universe = {
        "eligible": rows,
        "excluded": [],
        "known_at_ms": 123,
        "policy": {"min_age_days": 60},
    }
    normal = select_universe(universe, "NORMAL")
    main = select_universe(universe, "MAINSTREAM")
    assert len(normal["eligible"]) == 50 and len(main["eligible"]) == 10
    assert main["research_track"] == "S1-MAINSTREAM-01"
    assert normal["research_track"] == "S1-NORMAL-01"
    assert main["policy"] == universe["policy"] and len(universe["eligible"]) == 50
    assert all(D(r["turnover_30d_usdt"]) >= 40 for r in main["eligible"])
    assert len(main["excluded"]) == 40
