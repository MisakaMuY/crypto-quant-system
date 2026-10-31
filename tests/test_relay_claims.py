from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from relay.board import Source, build_board
from relay.claims import ClaimError, ClaimStore, claim_lock
from relay.state import DoneState

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


def store(tmp_path):
    return ClaimStore(tmp_path / "claims.json", tmp_path / "done.json", tmp_path / "lock")


def sources():
    return [
        Source(
            "https://github.com/o/r/issues/1#issuecomment-1",
            "Issue #1",
            NOW,
            "【DeepSeek】\n### 接下来该谁动\n- → Codex：审查 PR #43\n",
        )
    ]


def test_claim_is_not_done_until_success_and_does_not_duplicate(tmp_path):
    claims = store(tmp_path)
    claim_id, directives = claims.reserve("Codex", sources(), NOW)
    assert claim_id and len(directives) == 1
    assert not DoneState(claims.done_path).keys
    assert claims.reserve("Codex", sources(), NOW) == (None, [])
    assert claims.finish(claim_id, success=True, now=NOW) == 1
    assert DoneState(claims.done_path).keys == {directives[0].key}
    assert claims.reserve("Codex", sources(), NOW) == (None, [])


def test_crash_expiry_release_and_renew_are_recoverable(tmp_path):
    claims = store(tmp_path)
    first, _ = claims.reserve("Codex", sources(), NOW)
    claims.renew(first, NOW + timedelta(minutes=80))
    assert claims.reserve("Codex", sources(), NOW + timedelta(minutes=100)) == (None, [])
    second, directives = claims.reserve("Codex", sources(), NOW + timedelta(minutes=171))
    assert second and second != first and len(directives) == 1
    with pytest.raises(ClaimError, match="不存在或已过期"):
        claims.finish(first, success=True, now=NOW + timedelta(minutes=171))
    assert claims.finish(second, success=False, now=NOW + timedelta(minutes=171)) == 1
    assert not DoneState(claims.done_path).keys
    assert claims.reserve("Codex", sources(), NOW + timedelta(minutes=172))[0]


def test_corrupted_claim_or_done_state_never_overwritten(tmp_path):
    claims = store(tmp_path)
    claims.path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ClaimError, match="损坏"):
        claims.reserve("Codex", sources(), NOW)
    assert claims.path.read_text() == "{broken"
    claims.path.unlink()
    claims.done_path.write_text('{"entries":"bad"}', encoding="utf-8")
    with pytest.raises(ValueError, match="损坏"):
        claims.reserve("Codex", sources(), NOW)
    assert claims.done_path.read_text() == '{"entries":"bad"}'


def test_atomic_lock_prevents_simultaneous_claims(tmp_path):
    claims = store(tmp_path)
    with claim_lock(claims.lock_path):
        with pytest.raises(ClaimError, match="写入"):
            claims.reserve("Codex", sources(), NOW)

    def attempt(_):
        try:
            return claims.reserve("Codex", sources(), NOW)[0]
        except ClaimError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(attempt, range(4)))
    assert len([claim_id for claim_id in ids if claim_id]) == 1


def test_parenthesized_no_action_is_not_a_task():
    board = build_board(
        [
            Source(
                "https://github.com/o/r/issues/1#issuecomment-1",
                "Issue #1",
                NOW,
                "【DeepSeek】\n### 接下来该谁动\n- → Codex：无需动作（等待复审）",
            )
        ]
    )
    assert board["Codex"][0].is_noop
