from decimal import Decimal as D

from research.collector import Collector
from research.universe_modes import select_universe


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
