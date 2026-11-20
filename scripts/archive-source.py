"""Create a verified source-only backup; never delete or archive credentials/raw data."""

import argparse
import hashlib
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOTS = [
    "app",
    "exchange",
    "execution",
    "risk",
    "validation_core",
    "validation_strategies",
    "research",
    "config",
    "docs",
    "packaging",
    "scripts",
    "tests",
    "data",
    "relay",
]
TOP = ["AGENTS.md", "README.md", "CLAUDE.md", "pyproject.toml", ".gitignore", ".env.example"]
SUFFIXES = {
    ".py",
    ".md",
    ".toml",
    ".json",
    ".yaml",
    ".yml",
    ".ps1",
    ".svg",
    ".ico",
    ".png",
    ".mjs",
    ".cjs",
    ".txt",
    ".lock",
}


def archive(root, output):
    if output.exists():
        raise FileExistsError("Use a new archive directory")
    output.mkdir(parents=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    tracked = set(
        subprocess.check_output(
            ["git", "ls-tree", "--name-only", revision], cwd=root, text=True
        ).splitlines()
    )
    args = [x for x in ROOTS + TOP if x in tracked]
    data = subprocess.check_output(
        ["git", "archive", "--format=tar", revision, "--", *args], cwd=root
    )
    manifest, omitted = {}, []
    target = output / "OriginalSystemSource.zip"
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as source,
        zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, compresslevel=9) as dest,
    ):
        for member in source:
            if not member.isfile():
                continue
            path = Path(member.name)
            allowed = path.suffix.lower() in SUFFIXES or member.name in TOP
            forbidden = (
                path.is_absolute()
                or ".." in path.parts
                or ".local." in path.name
                or path.name == ".env"
                or ("SEALED" in member.name.upper() and path.suffix != ".py")
            )
            if not allowed or forbidden:
                omitted.append(member.name)
                continue
            content = source.extractfile(member).read()
            dest.writestr(member.name, content)
            manifest[member.name] = {
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
    with zipfile.ZipFile(target) as check:
        assert check.testzip() is None
        assert set(check.namelist()) == set(manifest)
        for name, entry in manifest.items():
            assert hashlib.sha256(check.read(name)).hexdigest() == entry["sha256"]
    report = {
        "git_revision": revision,
        "archive": str(target),
        "files": manifest,
        "omitted": omitted,
        "uncompressed_bytes": sum(e["bytes"] for e in manifest.values()),
        "zip_bytes": target.stat().st_size,
        "archive_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "deleted_files": 0,
        "raw_research_data_included": False,
        "account_databases_included": False,
        "git_history_included": False,
        "credentials_included": False,
    }
    (output / "Manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    (output / "RESTORE.md").write_text(
        "# 原系统源代码备份\n\n这是迁移前Git提交的源码快照，含策略、风控、回溯代码和文档；"
        "不是完整电脑备份。\n"
        "先核对Manifest.json中的ZIP SHA-256，解压到新的空目录，按pyproject.toml安装依赖。\n"
        "原始行情、研究档案、SQLite账户/待办、密钥、安装包与Git完整历史未包含；这些仍保留原处。\n"
        "本地.env须单独恢复，不要发送到聊天或公共仓库。云盘上传此包后也不应据此删除未归档的原始资料。\n"
        "本次没有删除文件，压缩包大小不等于已释放磁盘空间。\n",
        encoding="utf8",
    )
    return {k: v for k, v in report.items() if k not in {"files", "omitted"}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(archive(args.root, args.output), ensure_ascii=False))
