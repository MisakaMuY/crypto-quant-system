"""Read and verify the immutable S1 inventory, without loading credentials or trading."""

import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "docs/research/S1/Baseline.json"
POINTER = "config/research_baseline.json"


def reference_hash(raw: bytes, reference: dict) -> str:
    mode = reference.get("hash_mode", "RAW")
    if mode not in {"RAW", "TEXT_LF"}:
        raise ValueError("Unknown research reference hash mode")
    return sha256(raw.replace(b"\r\n", b"\n") if mode == "TEXT_LF" else raw).hexdigest()


def baseline_path(root: Path = ROOT) -> Path:
    pointer = root / POINTER
    if not pointer.is_file():
        return root / BASELINE
    data = json.loads(pointer.read_bytes())
    if set(data) != {"schema_version", "active"} or data["schema_version"] != "1.0":
        raise ValueError("Unknown research baseline pointer")
    path = (root / data["active"]["path"]).resolve()
    if not path.is_relative_to((root / "docs/research/S1/revisions").resolve()):
        raise ValueError("Research revision escaped the committed revision directory")
    if reference_hash(path.read_bytes(), data["active"]) != data["active"]["sha256"]:
        raise ValueError("Research revision checksum changed")
    return path


def load_baseline(root: Path = ROOT) -> dict:
    baseline = json.loads(baseline_path(root).read_bytes())
    if (
        baseline.get("kind") != "QUANT_RESEARCH_BASELINE_V1"
        or baseline.get("baseline_id") != "S1"
        or baseline.get("formal_admission") is not False
        or baseline.get("historical_validation_success") is not False
    ):
        raise ValueError("Unknown or misleading research baseline")
    parent = baseline.get("previous_revision")
    if parent:
        path = (root / parent["path"]).resolve()
        if not path.is_relative_to((root / "docs/research/S1").resolve()):
            raise ValueError("Research parent escaped the baseline directory")
        if reference_hash(path.read_bytes(), parent) != parent["sha256"]:
            raise ValueError("Previous immutable research baseline changed")
    for entry in baseline["sources"]:
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("Research inventory source path escaped repository")
        if sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError("Research baseline source changed; freeze a new reviewed revision")
    return baseline


def strategy_rows(root: Path = ROOT) -> list[dict]:
    baseline = load_baseline(root)
    catalog = json.loads((root / baseline["knowledge_catalog"]).read_bytes())
    components = {}
    for plugin in baseline["research_plugins"]:
        for card in plugin.get("source_cards", []):
            components.setdefault(card, []).append(plugin["id"])
    rows = [
        {
            "id": s["id"],
            "name": s["name"],
            "scope": s["scope"],
            "family": s["family"],
            "role": {
                "alpha": "交易信号候选",
                "risk_overlay": "风险过滤方法",
                "portfolio": "组合分配方法",
                "execution": "订单执行方法",
            }.get(s["kind"], "待分类方法"),
            "scope_label": (
                "未来股票 · 当前不适用"
                if s["scope"] == "FUTURE_STOCK"
                else "加密市场 · 须适配永续短线"
            ),
            "state": (
                "已有组合研究组件 · 未正式准入"
                if s["id"] in components
                else "未来扩展 · 未实现"
                if s["scope"] == "FUTURE_STOCK"
                else "已有研究规格 · 待实现"
                if s["validation_status"] == "SPECIFIED"
                else "方法已收录 · 待适配实现"
            ),
            "details": (
                f"{s['id']} · {s['name']}\n类别：{s['family']}\n"
                f"假设：{s['hypothesis']}\n所需数据：{s['data_requirements']}\n"
                f"失败风险：{s['failure_modes']}\n验证要求：{s['validation_plan']}\n"
                "状态：知识卡片，不代表代码已实现、数据已齐备或通过回测。"
                "加密范围也不代表可直接用于单交易所USDT永续；需核验产品、周期、成本及风控。"
                + (
                    "\n已应用到组合研究组件："
                    + "、".join(components[s["id"]])
                    + "。这是分钟级研究适配，尚未完整实现原方法或通过净收益验证。"
                    if s["id"] in components
                    else ""
                )
            ),
            "version": s["version"],
            "trade_enabled": False,
        }
        for s in catalog["strategies"]
    ]
    rows.extend(
        {
            **entry,
            "state": entry.get("state", "已实现研究插件 · 未正式准入"),
            "trade_enabled": False,
            "family": "已登记研究插件",
            "role": "研究信号实现",
            "scope_label": "仅专用本地实验 · 默认服务未启用"
            if entry.get("allowed_execution_venues") == ["LOCAL_PAPER"]
            else "本地/欧易研究模拟 · 须独立检查",
            "details": (
                f"{entry['id']} · {entry['version']}\n"
                "已实现并登记研究信号插件；是否正在运行，须以交易页实际部署版本和服务状态为准。\n"
                "研究模拟资格不等于完整成本历史验证或正式准入；本列表不会启用任何交易。"
            ),
        }
        for entry in baseline["research_plugins"]
    )
    return rows
