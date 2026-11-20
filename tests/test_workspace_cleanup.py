import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from research.workspace_cleanup import clean, contains_reference, plan


def command(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repos(tmp_path):
    repo = tmp_path / "crypto-quant-system"
    repo.mkdir()
    command(repo, "init")
    command(repo, "config", "user.name", "Test")
    command(repo, "config", "user.email", "test@example.invalid")
    (repo / "code.py").write_text("original\n")
    command(repo, "add", "code.py")
    command(repo, "commit", "-m", "test baseline")
    trees = []
    for i in range(1, 6):
        path = tmp_path / f"crypto-quant-system-codex-{i}"
        command(repo, "worktree", "add", "-b", f"codex/{i}", str(path))
        trees.append(path)
    return repo, trees


def test_removal_archives_unique_files_preserves_history_data_and_changes(repos, tmp_path):
    repo, trees = repos
    old, data, dirty, previous, current = trees
    (old / "notes.txt").write_text("unique notes")
    cache = old / ".t/test_example0"
    cache.mkdir(parents=True)
    (cache / "temporary.txt").write_text("disposable")
    (data / "research-runs").mkdir()
    (data / "research-runs/evidence.json").write_text("keep")
    (dirty / "code.py").write_text("unfinished change")
    preview = plan(current, tmp_path, references=[])
    reasons = {Path(r["path"]).name: r["keep_reason"] for r in preview}
    assert reasons[data.name] == "original_research_data"
    assert reasons[dirty.name] == "uncommitted_changes"
    # The preceding tree is always protected, independently of user settings.
    assert reasons[previous.name] == "previous_worktree"
    out = tmp_path / "crypto-quant-checkpoints/cleanup"
    result = clean(current, tmp_path, out, apply=True, references=[])
    assert result["removed"] == 1 and not old.exists()
    assert all(p.exists() for p in trees[1:])
    with zipfile.ZipFile(out / (old.name + ".zip")) as archive:
        assert archive.read("notes.txt") == b"unique notes"
        assert not any("test_example" in n for n in archive.namelist())
    command(repo, "show-ref", "--verify", "refs/heads/codex/1")
    assert json.loads((out / "CleanupReceipt.json").read_text())["removed"] == 1


def test_references_and_credentials_are_kept_and_preview_never_removes(repos, tmp_path):
    _, trees = repos
    (trees[1] / ".env").write_text("synthetic test value")
    data = clean(
        trees[-1],
        tmp_path,
        tmp_path / "crypto-quant-checkpoints/preview",
        references=[str(trees[0] / "research-runs")],
    )
    reasons = {Path(r["path"]).name: r["keep_reason"] for r in data["worktrees"]}
    assert reasons[trees[0].name] == "runtime_or_link_reference"
    assert reasons[trees[1].name] == "local_credentials"
    assert all(p.exists() for p in trees)
    assert contains_reference(trees[0], str(trees[0] / "input"))
    assert not contains_reference(trees[0], str(trees[0]) + "0/input")


def test_junction_target_is_preserved_and_link_only_removal(repos, tmp_path):
    import os

    _, trees = repos
    old, target = trees[:2]
    link = old / "alias"
    if os.name == "nt":
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"New-Item -ItemType Junction -Path '{link}' -Target '{target}'",
            ],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)
    result = clean(
        trees[-1], tmp_path, tmp_path / "crypto-quant-checkpoints/links", apply=True, references=[]
    )
    assert not old.exists() and target.exists()
    assert (target / "code.py").read_text() == "original\n"
    row = next(r for r in result["worktrees"] if r["path"] == str(target))
    assert row["keep_reason"] == "runtime_or_link_reference"


def test_archive_failure_prevents_removal(repos, tmp_path, monkeypatch):
    import research.workspace_cleanup as cleanup

    def fail(*_args):
        raise ValueError("Archive verification failed")

    monkeypatch.setattr(cleanup, "archive_local", fail)
    with pytest.raises(ValueError, match="Archive verification"):
        clean(
            repos[1][-1],
            tmp_path,
            tmp_path / "crypto-quant-checkpoints/failed",
            apply=True,
            references=[],
        )
    assert all(p.exists() for p in repos[1])


def test_multilevel_link_keeps_intermediate_worktree(repos, tmp_path, monkeypatch):
    import os

    _, trees = repos
    intermediate, target, _, _, current = trees

    def link(path, destination):
        if os.name == "nt":
            # PowerShell resolves the destination before creating a junction;
            # this case needs the actual intermediate path preserved.
            import _winapi

            _winapi.CreateJunction(str(destination), str(path))
        else:
            path.symlink_to(destination, target_is_directory=True)

    link(intermediate / "alias", target)
    link(current / "data", intermediate / "alias")
    # Some Windows virtualization layers canonicalize a newly created junction.
    # Model the direct path returned by existing native multi-hop junctions.
    original_readlink = os.readlink

    def direct_readlink(path, *args, **kwargs):
        if Path(path) == current / "data":
            return str(intermediate / "alias")
        return original_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", direct_readlink)
    result = clean(
        current, tmp_path, tmp_path / "crypto-quant-checkpoints/chained", apply=True, references=[]
    )
    rows = {Path(r["path"]).name: r for r in result["worktrees"]}
    assert rows[intermediate.name]["keep_reason"] == "runtime_or_link_reference"
    assert rows[target.name]["keep_reason"] == "runtime_or_link_reference"
    assert (current / "data/code.py").read_text() == "original\n"


def test_new_file_after_archive_blocks_removal(repos, tmp_path, monkeypatch):
    import research.workspace_cleanup as cleanup

    original = cleanup.archive_local

    def add_file(workspace, *args):
        manifest = original(workspace, *args)
        (workspace / "new-unsaved-notes.txt").write_text("new content")
        return manifest

    monkeypatch.setattr(cleanup, "archive_local", add_file)
    with pytest.raises(ValueError, match="Local files changed"):
        clean(
            repos[1][-1],
            tmp_path,
            tmp_path / "crypto-quant-checkpoints/changed",
            apply=True,
            references=[],
        )
    assert all(p.exists() for p in repos[1])
