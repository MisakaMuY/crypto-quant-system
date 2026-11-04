from types import SimpleNamespace

import pytest

from execution.live_engine import LiveDemoEngine


def reader(read):
    engine = object.__new__(LiveDemoEngine)
    engine.broker = SimpleNamespace(client=SimpleNamespace(privateGetAccountBills=object()))
    engine.circuit = SimpleNamespace(epoch_start=lambda: 0)
    engine._rows = lambda method, params: read(params)
    return engine


def test_more_than_five_thousand_bills_are_traversed_to_the_actual_end():
    rows = [{"billId": str(i)} for i in range(7534, 0, -1)]
    calls = []

    def read(params):
        calls.append(params)
        cursor = int(params.get("after", "7535"))
        return [r for r in rows if int(r["billId"]) < cursor][:100]

    result = reader(read)._bills(1000)
    assert len(result) == 7534 and len(calls) == 76
    assert all(c["begin"] == "0" and c["end"] == "1000" for c in calls)


def test_repeating_or_missing_identifiers_never_turn_a_prefix_into_complete_history():
    for rows in ([{"billId": "5"}] * 100, [{"billId": ""}], [{"billId": "1"}] * 2):
        with pytest.raises(ValueError, match="coverage incomplete"):
            reader(lambda params, rows=rows: rows)._bills(1000)


def test_unique_but_unbounded_pages_remain_incomplete_at_the_traversal_limit():
    calls = []

    def read(params):
        offset = len(calls) * 100
        calls.append(params)
        return [{"billId": str(100000 - offset - i)} for i in range(100)]

    with pytest.raises(ValueError, match="coverage incomplete"):
        reader(read)._bills(1000)
    assert len(calls) == 200
