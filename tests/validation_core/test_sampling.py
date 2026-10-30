import json
from dataclasses import replace

import pytest

from validation_core.contracts import canonical, digest
from validation_core.sampling import (
    Candidate,
    SamplingConfig,
    freeze_batch,
    release_final,
    select_cases,
)


def candidates():
    result = []
    for index in range(40):
        for interval in (60_000, 300_000, 900_000):
            for window in range(2):
                for final in (False, True):
                    start = 9_000_000 if final else 0
                    decision = (12_600_000 if final else 3_600_000) + 900_000 * window
                    result.append(
                        Candidate(
                            f"{'F' if final else 'R'}-{index}-{interval}-{window}",
                            f"TOY{index:03}",
                            interval,
                            start,
                            decision,
                            decision + 900_000,
                        )
                    )
    return tuple(result)


def config():
    return SamplingConfig(
        7,
        30,
        6,
        (60_000, 300_000, 900_000),
        7_200_000,
        900_000,
        "SYNTHETIC_METADATA_ONLY",
        "toy-windows-v1",
    )


def test_seeded_selection_does_not_depend_on_input_order():
    pool, cfg = candidates(), config()
    assert select_cases(pool, cfg) == select_cases(tuple(reversed(pool)), cfg)
    assert select_cases(pool, cfg) != select_cases(pool, replace(cfg, seed=8))


def test_30_symbols_three_intervals_six_cells_and_separate_final_times():
    cfg = config()
    research, final = select_cases(candidates(), cfg)
    assert len({x["candidate"].symbol for x in research}) == 30
    assert len(final) == 6
    for interval in cfg.execution_intervals_ms:
        for mode in ("IMMEDIATE", "CONDITIONAL"):
            assert (
                sum(
                    x["candidate"].execution_interval_ms == interval and x["mode"] == mode
                    for x in research
                )
                == 5
            )
    assert all(x["candidate"].evaluation_end_ms <= cfg.split_at_ms for x in research)
    assert all(x["candidate"].front_start_ms >= cfg.split_at_ms + cfg.embargo_ms for x in final)


def test_no_silent_relaxation_or_duplicate_candidate_ids(tmp_path):
    with pytest.raises(ValueError, match="Insufficient"):
        freeze_batch(candidates(), replace(config(), research_count=41), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    with pytest.raises(ValueError, match="Duplicate"):
        select_cases(candidates() + candidates()[:1], config())


def test_final_ids_not_in_public_manifest_or_status(tmp_path):
    root = tmp_path / "batch"
    status = freeze_batch(candidates(), config(), root)
    public_text = (root / "BatchManifest.json").read_text()
    sealed = json.loads((root / ".sealed/final_cases.json").read_text())
    for item in sealed["cases"]:
        assert item["candidate"]["case_id"] not in public_text
        assert item["candidate"]["case_id"] not in canonical(status)
    assert "cases" not in status and status["final_status"] == "SEALED_NOT_EVALUATED"
    with pytest.raises(FileExistsError):
        freeze_batch(candidates(), config(), root)


def test_final_is_not_opened_before_closed_study_gate(tmp_path, monkeypatch):
    root = tmp_path / "batch"
    freeze_batch(candidates(), config(), root)
    gate = tmp_path / "closed.json"
    gate.write_text("{}")
    original = type(root).read_text

    def guarded(path, *args, **kwargs):
        assert ".sealed" not in path.parts
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(root), "read_text", guarded)
    with pytest.raises(ValueError, match="closed-study"):
        release_final(root, gate, tmp_path / "release.json")
    assert not (tmp_path / "release.json").exists()


def test_final_release_needs_matching_commitment_and_never_overwrites(tmp_path):
    root = tmp_path / "batch"
    freeze_batch(candidates(), config(), root)
    public = json.loads((root / "BatchManifest.json").read_text())
    gate = tmp_path / "closed.json"
    gate.write_text(
        canonical(
            {
                "status": "CLOSED",
                "batch_manifest_hash": digest(public),
                "authorization_ref": "SYNTHETIC_TEST_AUTHORIZATION",
                "study_version": "toy-final-v1",
            }
        )
    )
    output = tmp_path / "release.json"
    status = release_final(root, gate, output)
    assert status == {"final_count": 6, "split": "FINAL_TEST", "data_loaded": False}
    with pytest.raises(FileExistsError):
        release_final(root, gate, output)
    with pytest.raises(FileExistsError):
        release_final(root, gate, tmp_path / "second-release.json")
    other = tmp_path / "other-batch"
    freeze_batch(candidates(), config(), other)
    private = other / ".sealed/final_cases.json"
    private.write_text("{}")
    with pytest.raises(ValueError, match="commitment"):
        release_final(other, gate, tmp_path / "tampered.json")


def test_supported_intervals_and_nonzero_final_required():
    with pytest.raises(ValueError):
        replace(config(), execution_intervals_ms=(3_600_000,))
    with pytest.raises(ValueError):
        replace(config(), final_count=0)
