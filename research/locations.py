"""Read-only archive locations backed by a verified pre-cleanup inventory.

No old directory, junction, report, or receipt is rewritten. This is an explicit
additional catalogue, not a filesystem repair or a new research observation.
"""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path

VARIABLE = "CRYPTOQUANT_RESEARCH_LOCATIONS"
KIND = "RESEARCH_ARCHIVE_LOCATIONS_V1"


def _absolute(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("资料定位必须为不含上级跳转的绝对路径")
    return path


class ArchiveLocations:
    def __init__(self, manifest: Path | None = None):
        configured = os.environ.get(VARIABLE)
        self.manifest = manifest or (Path(configured) if configured else None)
        self.entries: dict[Path, Path] = {}
        if self.manifest is None:
            return
        try:
            self._load()
        except (KeyError, TypeError) as exc:
            raise ValueError("资料定位清单字段缺失或格式不正确") from exc

    def _load(self) -> None:
        assert self.manifest is not None
        data = json.loads(self.manifest.read_bytes())
        if not isinstance(data, dict) or data.get("kind") != KIND:
            raise ValueError("未知资料定位清单")
        root = _absolute(data["workspace_root"]).resolve(strict=True)
        inventory = _absolute(data["inventory"]["path"])
        if not inventory.resolve(strict=True).is_relative_to(root):
            raise ValueError("资料来源清单超出已核对的目录范围")
        raw = inventory.read_bytes()
        if sha256(raw).hexdigest() != data["inventory"]["sha256"]:
            raise ValueError("清理前资料来源清单校验失败")
        originals = {
            _absolute(item["path"]) / link["path"]: _absolute(link["target"])
            for item in json.loads(raw)
            for link in item.get("links", [])
        }
        for entry in data["entries"]:
            alias, target = _absolute(entry["alias"]), _absolute(entry["target"])
            if alias in self.entries:
                raise ValueError("资料定位入口重复")
            if originals.get(alias) != target:
                raise ValueError("资料定位不符合清理前的原始目标")
            if alias.parent.name != "research-runs" or not alias.is_relative_to(root):
                raise ValueError("资料定位入口超出研究目录")
            if "SEALED" in alias.name.upper() or "SEALED" in target.name.upper():
                raise ValueError("封存资料不能加入研究定位")
            if not target.is_dir() or target.resolve(strict=True) != target:
                raise ValueError("资料原始目标缺失或仍经由中转链接")
            if not target.is_relative_to(root):
                raise ValueError("资料原始目标超出已核对的目录范围")
            if alias.is_dir() and alias.resolve(strict=True) != target:
                raise ValueError("旧入口已指向其他目录，请重新核对")
            self.entries[alias] = target
        if any(
            target.is_relative_to(alias)
            for alias in self.entries
            for target in self.entries.values()
        ):
            raise ValueError("资料定位不允许循环或多跳目标")

    def resolve(self, path: Path) -> Path:
        """Resolve an explicitly recorded old alias, including its child files."""
        path = _absolute(path.absolute())
        for alias, target in self.entries.items():
            if path.is_relative_to(alias):
                result = target / path.relative_to(alias)
                if not result.resolve().is_relative_to(target):
                    raise ValueError("资料子路径通过链接越出原始目录")
                return result
        return path

    def catalogue(self, root: Path) -> list[Path]:
        """Configured new attempts plus explicitly registered preserved archives."""
        paths = list(root.iterdir()) if root.is_dir() else []
        paths.extend(self.entries.values())
        found: dict[Path, Path] = {}
        for path in paths:
            if "SEALED" in path.name.upper():
                continue
            actual = self.resolve(path)
            if actual.is_dir():
                found.setdefault(actual.resolve(), actual)
        return list(found.values())


def create_manifest(inventory: Path, plan: Path, root: Path, output: Path) -> dict:
    """Create a new, verifiable catalogue without changing any old entrance."""
    data = {
        "kind": KIND,
        "workspace_root": str(root.resolve(strict=True)),
        "inventory": {
            "path": str(inventory.resolve(strict=True)),
            "sha256": sha256(inventory.read_bytes()).hexdigest(),
        },
        "entries": [
            {"alias": entry["alias"], "target": entry["canonical_target"]}
            for entry in json.loads(plan.read_bytes())
        ],
    }
    # Validate before publication; the temporary file is new and never replaces
    # an original report, filesystem entrance, or previously published manifest.
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_suffix(".pending.json")
    with staging.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    locations = ArchiveLocations(staging)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    return {
        "manifest": str(output.absolute()),
        "aliases": len(locations.entries),
        "distinct_targets": len(set(locations.entries.values())),
        "original_paths_modified": False,
        "original_reports_modified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="保留旧入口，创建已核对的研究资料定位")
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--workspace-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(create_manifest(args.inventory, args.plan, args.workspace_root, args.output)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
