import json
from hashlib import sha256

import pytest

from research.locations import VARIABLE, ArchiveLocations, create_manifest


@pytest.fixture
def archives(tmp_path, monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    source = tmp_path / "original/research-runs/train-batch"
    source.mkdir(parents=True)
    (source / "config.json").write_text("{}")
    aliases = [tmp_path / f"old{i}/research-runs/train-batch" for i in range(2)]
    inventory = tmp_path / "Inventory.json"
    inventory.write_text(
        json.dumps(
            [
                {
                    "path": str(a.parent.parent),
                    "links": [{"path": str(a.relative_to(a.parent.parent)), "target": str(source)}],
                }
                for a in aliases
            ]
        )
    )
    plan = tmp_path / "Plan.json"
    plan.write_text(
        json.dumps([{"alias": str(a), "canonical_target": str(source)} for a in aliases])
    )
    manifest = tmp_path / "Locations.json"
    receipt = create_manifest(inventory, plan, tmp_path, manifest)
    return source, aliases, inventory, manifest, receipt


def test_verified_aliases_work_without_creating_or_deleting_original_paths(archives, tmp_path):
    source, aliases, _, manifest, receipt = archives
    locations = ArchiveLocations(manifest)
    assert receipt["aliases"] == 2 and receipt["distinct_targets"] == 1
    assert receipt["original_paths_modified"] is False
    assert all(not a.exists() for a in aliases)
    assert locations.resolve(aliases[0] / "config.json") == source / "config.json"
    assert locations.catalogue(tmp_path / "absent-runs") == [source]
    assert locations.resolve(tmp_path / "unrelated") == tmp_path / "unrelated"
    assert (source / "config.json").read_bytes() == b"{}"


def test_changed_inventory_and_unrecorded_target_fail_closed(archives, tmp_path):
    source, _, inventory, manifest, _ = archives
    raw = inventory.read_bytes()
    inventory.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="校验失败"):
        ArchiveLocations(manifest)
    inventory.write_bytes(raw)
    another = tmp_path / "unrelated"
    another.mkdir()
    data = json.loads(manifest.read_bytes())
    data["entries"][0]["target"] = str(another)
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="原始目标"):
        ArchiveLocations(manifest)
    assert source.is_dir()


@pytest.mark.parametrize("fault", ["missing", "duplicate", "traversal", "sealed", "cycle"])
def test_invalid_location_is_rejected_before_reading_any_report(archives, tmp_path, fault):
    source, aliases, inventory, manifest, _ = archives
    data = json.loads(manifest.read_bytes())
    original = json.loads(inventory.read_bytes())
    if fault == "missing":
        source.rename(source.with_name("retained"))
    elif fault == "duplicate":
        data["entries"].append(data["entries"][0])
    elif fault == "traversal":
        data["entries"][0]["alias"] = str(aliases[0] / "../different")
    elif fault == "sealed":
        name = aliases[0].with_name("SEALED_OOS")
        data["entries"][0]["alias"] = str(name)
        original[0]["links"][0]["path"] = str(name.relative_to(name.parent.parent))
    else:
        # Recorded target itself lives inside a mapped alias: no multi-hop maps.
        aliases[0].mkdir(parents=True)
        data["entries"][0]["target"] = str(aliases[0])
        original[0]["links"][0]["target"] = str(aliases[0])
    inventory.write_text(json.dumps(original))
    data["inventory"]["sha256"] = sha256(inventory.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        ArchiveLocations(manifest)


def test_batch_history_lists_canonical_archive_once_and_keeps_new_attempts(
    archives, tmp_path, monkeypatch
):
    from app.validation.batch import list_attempts

    source, _, _, manifest, _ = archives
    monkeypatch.setenv(VARIABLE, str(manifest))
    runs = tmp_path / "current-runs"
    attempt = runs / "new-attempt"
    attempt.mkdir(parents=True)
    (attempt / "config.json").write_text("{}")
    assert set(list_attempts(runs)) == {source, attempt}


def test_collector_keeps_receipt_validation_and_deduplicates_aliases(
    archives, tmp_path, monkeypatch
):
    import research.collector as collector

    source, _, _, manifest, _ = archives
    run = source / "run"
    run.mkdir()
    (run / "GenerationSpec.json").write_text(json.dumps({"jobs": [{"split": "TRAIN"}]}))
    (run / "BatchReceipt.json").write_text('{"verified_by":"test-double"}')
    calls = []

    def verified(path):
        calls.append(path)
        return {}, {
            "rows": [
                {"run_id": "r1", "status": "CLOSED", "split": "TRAIN"},
                {"run_id": "r2", "status": "NO_TRADE", "split": "TRAIN"},
            ]
        }

    monkeypatch.setenv(VARIABLE, str(manifest))
    monkeypatch.setattr(collector, "load_previous", verified)
    rows = collector.observations(tmp_path / "absent")
    assert calls == [run]
    assert len(rows) == 1
    assert rows[0]["status"] == "CLOSED" and rows[0]["receipt_path"] == str(
        run / "BatchReceipt.json"
    )

    def rejected(_path):
        raise ValueError("source receipt changed")

    monkeypatch.setattr(collector, "load_previous", rejected)
    with pytest.raises(ValueError, match="source receipt changed"):
        collector.observations(tmp_path / "absent")


def test_sealed_metadata_is_checked_before_report_or_collector_read(
    archives, tmp_path, monkeypatch
):
    from app.validation.batch import load_report
    from research.collector import observations

    source, _, _, manifest, _ = archives
    run = source / "run"
    run.mkdir()
    (run / "GenerationSpec.json").write_text(json.dumps({"jobs": [{"split": "SEALED_OOS"}]}))
    (run / "BatchReceipt.json").write_text("{}")
    monkeypatch.setenv(VARIABLE, str(manifest))
    # No BatchReport exists. Reading it before checking the boundary would fail.
    with pytest.raises(ValueError, match="封存"):
        load_report(source)
    assert observations(tmp_path / "absent") == []


def test_invalid_manifest_has_a_visible_ui_reason(qapp, tmp_path, monkeypatch):
    from app.pages.batch import BatchPage

    manifest = tmp_path / "invalid.json"
    manifest.write_text('{"kind":"invalid"}')
    monkeypatch.setenv(VARIABLE, str(manifest))
    monkeypatch.setattr("app.validation.batch.default_pool", lambda: None)
    page = BatchPage(tmp_path)
    assert page.batches.count() == 0
    assert "历史资料定位未通过核对" in page.summary.text()
    assert "原始记录未修改" in page.summary.text()


def test_evidence_resolves_old_alias_but_still_rejects_sealed_before_results(archives, monkeypatch):
    from research.evidence import observed_evidence

    source, aliases, _, manifest, _ = archives
    (source / "GenerationSpec.json").write_text(json.dumps({"jobs": [{"split": "SEALED_OOS"}]}))
    monkeypatch.setenv(VARIABLE, str(manifest))
    with pytest.raises(ValueError, match="Sealed"):
        observed_evidence([{"kind": "BATCH", "path": str(aliases[0])}])


def test_manifest_publication_never_overwrites_previous_delivery(archives, tmp_path):
    _, _, inventory, manifest, _ = archives
    before = manifest.read_bytes()
    with pytest.raises(FileExistsError):
        create_manifest(inventory, tmp_path / "Plan.json", tmp_path, manifest)
    assert manifest.read_bytes() == before


def test_missing_manifest_fields_are_explained_instead_of_crashing(tmp_path):
    from research.locations import KIND

    manifest = tmp_path / "incomplete.json"
    manifest.write_text(json.dumps({"kind": KIND}))
    with pytest.raises(ValueError, match="字段缺失"):
        ArchiveLocations(manifest)


def test_cleanup_protects_original_targets_from_installed_location_settings(
    archives, tmp_path, monkeypatch
):
    from research.workspace_cleanup import runtime_references

    source, _, _, manifest, _ = archives
    settings = tmp_path / "Programs/CryptoQuantSystem/test/Settings/desktop.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"research_locations": str(manifest)}))
    monkeypatch.setattr("research.workspace_cleanup.subprocess.check_output", lambda *a, **k: "[]")
    assert str(source) in runtime_references(tmp_path)
