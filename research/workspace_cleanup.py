"""Delivery-time maintenance of disposable Codex worktrees; never a scheduler.

Only sibling worktrees in this repository are eligible. Git history is retained;
local files not recognized as test caches are archived and verified first.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import zipfile
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

CACHE_PARTS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
NAME = re.compile(r"crypto-quant-system-codex-(?:\d+(?:-resume)?|review\d+)$")


def git(workspace: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(workspace), *args], encoding="utf-8", errors="strict"
    ).strip()


def worktrees(workspace: Path) -> list[dict]:
    result = []
    for block in git(workspace, "worktree", "list", "--porcelain").split("\n\n"):
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if "locked" in block.splitlines():
            fields["locked"] = True
        if "worktree" in fields:
            result.append(fields)
    return result


@lru_cache(maxsize=1024)
def pytest_directory(folder: Path) -> bool:
    children = list(folder.iterdir()) if folder.is_dir() else []
    return bool(children) and all(
        c.name.startswith(("test_", "pytest-")) or c.name in {".lock", ".gitignore"}
        for c in children
    )


def disposable(relative: Path, workspace: Path) -> bool:
    if any(part in CACHE_PARTS for part in relative.parts) or relative.suffix in {".pyc", ".pyo"}:
        return True
    first = relative.parts[0]
    if re.fullmatch(r"\.t\d*|\.cleanup-tests|pytest-of-[\w-]+", first):
        # A directory name alone is insufficient: it must contain pytest cases.
        return pytest_directory(workspace / first)
    return False


def inventory(workspace: Path) -> tuple[list[Path], list[dict], int]:
    def link_record(path: Path) -> dict:
        raw = os.readlink(path)
        for prefix in ("\\\\?\\Global\\", "\\\\?\\"):
            if raw.startswith(prefix):
                raw = raw[len(prefix) :]
                break
        if raw.startswith("UNC\\"):
            raw = "\\\\" + raw[4:]
        direct = Path(raw)
        if not direct.is_absolute():
            direct = path.parent / direct
        # Do not resolve this path: the intermediate worktree is a dependency
        # even when its own link eventually resolves to a protected data store.
        return dict(
            path=str(path.relative_to(workspace)),
            target=str(path.resolve()),
            direct_target=str(direct.absolute()),
        )

    files, links, size = [], [], 0
    for base, directories, names in os.walk(workspace, followlinks=False):
        for name in list(directories):
            path = Path(base) / name
            if path.is_symlink() or path.is_junction():
                links.append(link_record(path))
                directories.remove(name)
        for name in names:
            path = Path(base) / name
            if path.is_symlink() or path.is_junction():
                links.append(link_record(path))
            else:
                files.append(path.relative_to(workspace))
                size += path.stat().st_size
    return files, links, size


def contains_reference(workspace: Path, reference: str) -> bool:
    value = reference.replace("/", "\\").casefold()
    prefix = str(workspace).replace("/", "\\").casefold()
    return prefix in value and (
        value.endswith(prefix) or bool(re.search(re.escape(prefix) + r"[\\\s\"']", value))
    )


def runtime_references(local: Path) -> list[str]:
    """Read path settings, not credentials. Fail closed if process lookup fails."""
    references = []
    for file in (local / "Programs/CryptoQuantSystem").glob("*/Settings/desktop.json"):
        settings = json.loads(file.read_text(encoding="utf-8-sig"))
        references.extend(value for value in settings.values() if isinstance(value, str))
        if settings.get("research_locations"):
            from research.locations import ArchiveLocations

            locations = ArchiveLocations(Path(settings["research_locations"]))
            references.extend(str(target) for target in locations.entries.values())
    if os.name == "nt":
        command = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "Get-CimInstance Win32_Process | Select-Object -ExpandProperty CommandLine "
            "| ConvertTo-Json -Compress"
        )
        output = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", command], encoding="utf-8-sig"
        )
        processes = json.loads(output)
        references.extend(processes if isinstance(processes, list) else [processes])
        # Active worker arguments may point at a service job containing its cwd.
        jobs = local / "CryptoQuantSystem/service-jobs"
        for file in jobs.glob("*.json"):
            if any(str(file).casefold() in (r or "").casefold() for r in references):
                references.append(file.read_text(encoding="utf-8-sig"))
    return [r for r in references if isinstance(r, str)]


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_local(workspace: Path, files: list[Path], target: Path, links: list[dict]) -> dict:
    tracked = set(git(workspace, "ls-files", "-z").split("\0"))
    local_files = [
        p
        for p in files
        if p.as_posix() not in tracked and p.name != ".git" and not disposable(p, workspace)
    ]
    manifest = dict(
        workspace=str(workspace),
        head=git(workspace, "rev-parse", "HEAD"),
        branch=git(workspace, "symbolic-ref", "HEAD"),
        files=[],
        links=links,
    )
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for relative in local_files:
            source = workspace / relative
            sha = digest(source)
            archive.write(source, relative.as_posix())
            manifest["files"].append(
                dict(path=relative.as_posix(), sha256=sha, bytes=source.stat().st_size)
            )
        archive.writestr(
            "CLEANUP-MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2)
        )
    # Verify the compressed bytes and the still-existing originals before removal.
    with zipfile.ZipFile(target) as archive:
        for entry in manifest["files"]:
            with archive.open(entry["path"]) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                    raise ValueError("Archive verification failed")
            if digest(workspace / entry["path"]) != entry["sha256"]:
                raise ValueError("Local file changed during archive")
    return manifest


def plan(current: Path, local: Path, references: list[str] | None = None) -> list[dict]:
    pytest_directory.cache_clear()
    current = current.resolve(strict=True)
    root = current.parent
    candidates = []
    all_trees = worktrees(current)
    eligible = sorted(
        [
            Path(t["worktree"])
            for t in all_trees
            if NAME.fullmatch(Path(t["worktree"]).name) and Path(t["worktree"]).resolve() != current
        ],
        key=lambda p: int(re.search(r"(?:codex-|review)(\d+)", p.name)[1]),
        reverse=True,
    )
    previous = eligible[0].resolve() if eligible else None
    references = runtime_references(local) if references is None else list(references)
    scans = {}
    for tree in all_trees:
        path = Path(tree["worktree"])
        if NAME.fullmatch(path.name) and path.parent.resolve() == root:
            scans[str(path)] = inventory(path)
            references.extend(
                value
                for link in scans[str(path)][1]
                for value in (link["target"], link["direct_target"])
            )
    for tree in all_trees:
        path = Path(tree["worktree"])
        if str(path) not in scans:
            continue
        files, links, size = scans[str(path)]
        reason = ""
        if path.is_symlink() or path.is_junction() or path.resolve().parent != root:
            reason = "outside_workspace_or_link"
        elif path.resolve() == current:
            reason = "current_worktree"
        elif path.resolve() == previous:
            reason = "previous_worktree"
        elif tree.get("locked") or "branch" not in tree:
            reason = "locked_or_detached"
        elif any(contains_reference(path, value) for value in references):
            reason = "runtime_or_link_reference"
        elif git(path, "status", "--porcelain", "--untracked-files=no"):
            reason = "uncommitted_changes"
        elif any(
            p.name.startswith(".env") and p.name != ".env.example" and not disposable(p, path)
            for p in files
        ):
            reason = "local_credentials"
        elif any(p.parts[0] in {"research-runs", "data_store"} for p in files):
            reason = "original_research_data"
        elif any(
            p.suffix in {".db", ".sqlite", ".sqlite3", ".parquet"}
            and not disposable(p, path)
            and p.parts[0] not in {".a", ".preview"}
            for p in files
        ):
            reason = "local_database_or_data"
        candidates.append(
            dict(
                path=str(path),
                branch=tree.get("branch"),
                head=tree["HEAD"],
                bytes=size,
                keep_reason=reason,
                links=links,
            )
        )
    return candidates


def clean(
    current: Path,
    local: Path,
    output: Path,
    *,
    apply: bool = False,
    references: list[str] | None = None,
) -> dict:
    current = current.resolve(strict=True)
    output = output.resolve()
    # Archive must never sit inside a worktree selected for removal.
    if output.is_relative_to(current.parent) and not output.is_relative_to(
        current.parent / "crypto-quant-checkpoints"
    ):
        raise ValueError(
            "Store cleanup receipts under crypto-quant-checkpoints or outside workspaces"
        )
    output.mkdir(parents=True, exist_ok=False)
    rows = plan(current, local, references)
    report = dict(
        at_utc=datetime.now(UTC).isoformat(),
        applied=apply,
        worktrees=rows,
        removed=0,
        removed_bytes=0,
        archive_bytes=0,
    )
    receipt = output / "CleanupReceipt.json"

    def save():
        receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    save()
    if not apply:
        return report
    for row in rows:
        if row["keep_reason"]:
            continue
        path = Path(row["path"])
        # Re-plan before each mutation: changing files or runtime references retain the directory.
        fresh = next(r for r in plan(current, local, references) if r["path"] == str(path))
        if fresh["keep_reason"] or fresh["head"] != row["head"]:
            row["keep_reason"] = fresh["keep_reason"] or "head_changed"
            save()
            continue
        archive = output / (path.name + ".zip")
        files, links, _ = inventory(path)
        manifest = archive_local(path, files, archive, links)
        row["archive"] = str(archive)
        row["archive_sha256"] = digest(archive)
        # Final absolute target, Git state, and HEAD checks immediately before deletion.
        if (
            path.resolve().parent != current.parent
            or path.is_junction()
            or path.is_symlink()
            or git(path, "status", "--porcelain", "--untracked-files=no")
            or git(path, "rev-parse", "HEAD") != row["head"]
        ):
            raise ValueError("Workspace changed before removal")
        final_files, final_links, _ = inventory(path)
        if (
            {p for p in files if not disposable(p, path)}
            != {p for p in final_files if not disposable(p, path)}
            or links != final_links
            or any(digest(path / e["path"]) != e["sha256"] for e in manifest["files"])
        ):
            raise ValueError("Local files changed before removal")
        save()
        for link in links:
            target = path / link["path"]
            if not target.parent.resolve().is_relative_to(path.resolve()):
                raise ValueError("Link parent escaped worktree")
            # Unlink only; never recurse through a Windows junction.
            if target.is_junction():
                os.rmdir(target)
            elif target.is_symlink():
                target.unlink()
            else:
                raise ValueError("Link changed before removal")
        git(current, "worktree", "remove", "--force", str(path))
        if path.exists() or git(current, "rev-parse", row["branch"]) != row["head"]:
            raise ValueError("Removal or branch preservation check failed")
        row["removed"] = True
        report["removed"] += 1
        report["removed_bytes"] += row["bytes"]
        report["archive_bytes"] += archive.stat().st_size
        save()
        print(f"Removed {path.name}", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = clean(
        Path(__file__).resolve().parents[1],
        Path(os.environ["LOCALAPPDATA"]),
        args.output,
        apply=args.apply,
    )
    print(
        json.dumps({k: result[k] for k in ("applied", "removed", "removed_bytes", "archive_bytes")})
    )


if __name__ == "__main__":
    main()
