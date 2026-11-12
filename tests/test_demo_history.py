from dataclasses import replace

import pytest

from execution.history import AuditEvent, DemoHistory


def event():
    return AuditEvent(
        "start-1",
        "DISABLED",
        "START_DEMO_REQUESTED",
        100,
        "RECONCILE",
        "CHECK_ACCOUNT_FIRST",
        "UNKNOWN",
    )


def test_history_survives_restart_and_duplicate_event_is_not_written_twice(tmp_path):
    path = tmp_path / "demo.sqlite"
    history = DemoHistory(path)
    assert history.snapshot() == ("DISABLED", 0)
    sequence = history.append(event())
    reopened = DemoHistory(path)
    assert reopened.snapshot() == ("RECONCILE", 100)
    assert reopened.append(event()) == sequence and len(reopened.events()) == 1
    with pytest.raises(ValueError, match="different payload"):
        reopened.append(replace(event(), reason="CHANGED"))
    assert len(reopened.events()) == 1


def test_competing_writer_and_old_timestamp_cannot_overwrite_current_state(tmp_path):
    path = tmp_path / "demo.sqlite"
    first, second = DemoHistory(path), DemoHistory(path)
    first.append(event())
    with pytest.raises(ValueError, match="Stale"):
        second.append(replace(event(), event_id="competing"))
    with pytest.raises(ValueError, match="Stale"):
        second.append(replace(event(), event_id="old", from_state="RECONCILE", known_at_ms=99))
    assert first.snapshot() == ("RECONCILE", 100) and len(first.events()) == 1


def test_history_rejects_invalid_records_before_any_state_change(tmp_path):
    history = DemoHistory(tmp_path / "demo.sqlite")
    for invalid in (
        replace(event(), known_at_ms=True),
        replace(event(), position="ASSUMED_FLAT"),
        replace(event(), reason=""),
        replace(event(), to_state="LIVE"),
        replace(event(), evidence_json="[]"),
    ):
        with pytest.raises(ValueError):
            history.append(invalid)
    assert history.snapshot() == ("DISABLED", 0) and history.events() == []


def test_transport_reservation_refuses_identical_second_attempt(tmp_path):
    first = DemoHistory(tmp_path / "demo.sqlite")
    second = DemoHistory(first.path)
    first.append(event(), require_new=True)
    with pytest.raises(ValueError, match="already reserved"):
        second.append(event(), require_new=True)
    assert len(first.events()) == 1
