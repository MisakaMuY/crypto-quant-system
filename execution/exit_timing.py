"""Separate execution time from when a delayed settlement became known."""

import json


def _stamp(value) -> int:
    if type(value) is int or isinstance(value, str) and value.isdigit():
        return int(value)
    raise ValueError("Unknown execution timestamp")


def _confirmed_execution_time(event: dict) -> int:
    observed = event["known_at_ms"]
    try:
        evidence = json.loads(event.get("evidence_json") or "{}")
        proof = evidence["stop_proof"]
        closing = proof["closing_order"]
        entry = proof["entry_order"]
        actual = _stamp(closing["fillTime"])
        updated = _stamp(closing["uTime"])
        opened = _stamp(entry["fillTime"])
        if (
            event["event"] == "LIVE_POSITION_SETTLED"
            and proof["kind"] == "OWNED_STOP_SETTLEMENT_V1"
            and proof["symbol"] == event["symbol"]
            and proof["entry_client_id"] == evidence["entry_order_id"] == event["order_ids"][0]
            and closing["ordId"] == proof["exit_order_id"] == event["order_ids"][-1]
            and closing["state"] == "filled"
            and closing["reduceOnly"] in {True, "true"}
            and closing["tdMode"] == "isolated"
            and proof["settlement"]["complete"] is True
            and evidence["settlement"] == proof["settlement"]
            and 0 <= opened <= actual <= updated <= observed
        ):
            return actual
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    # Legacy/partial/unconfirmed exits retain their conservative old behavior.
    return observed


def last_exit_at(events: list[dict], cutoff: int) -> int | None:
    exits = [
        event
        for event in events
        if event["event"] in {"LIVE_POSITION_SETTLED", "LOCAL_PAPER_POSITION_SETTLED"}
    ]
    if any(event["known_at_ms"] > cutoff for event in exits):
        raise ValueError("Execution state was not available at the decision cutoff")
    return max((_confirmed_execution_time(event) for event in exits), default=None)
