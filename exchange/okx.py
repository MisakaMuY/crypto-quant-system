"""欧易接入：默认官方Agent Trade Kit，显式旧版回退；模拟盘与风险约束继续保留。

这里只做只读的连通检查，不下单。密钥只从本地 .env 读取，任何输出都不显示密钥原文。
"""

import os
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"
KEY_NAMES = ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")
CHECK_SYMBOL = "BTC/USDT:USDT"


def load_env(path: Path = ENV_FILE) -> dict[str, str]:
    """读取 KEY=VALUE 格式的 .env；忽略空行和 # 注释，去掉两端引号。没有文件就返回空。"""
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def live_trading(env: dict[str, str]) -> bool:
    """只有显式写 LIVE_TRADING=true 才是实盘；其他任何值都按模拟盘处理（红线 7）。"""
    value = os.environ.get("LIVE_TRADING", env.get("LIVE_TRADING", ""))
    return value.strip().lower() == "true"


def has_keys(env: dict[str, str]) -> bool:
    return all(env.get(name) for name in KEY_NAMES)


def mask(value: str) -> str:
    """只露前 4 位，用于确认填的是哪把 Key。"""
    return f"{value[:4]}…（共 {len(value)} 位）" if value else "（未填）"


def proxy_url(env: dict[str, str]) -> str | None:
    """OKX_PROXY 优先；否则用系统代理（Windows 注册表 / 环境变量）。ccxt 不会自己读系统代理。"""
    return env.get("OKX_PROXY") or urllib.request.getproxies().get("https")


def make_client(env: dict[str, str], demo: bool | None = None):
    """demo=None 按 LIVE_TRADING 决定；诊断时可显式指定模拟盘 / 实盘（只用于只读查询）。"""
    selected_demo = not live_trading(env) if demo is None else demo
    backend = env.get("OKX_TRANSPORT", "official")
    if backend == "official":
        from exchange.official import OfficialClient

        return OfficialClient(env, demo=selected_demo, allow_writes=selected_demo and has_keys(env))
    if backend != "legacy_ccxt":
        raise ValueError("Unknown OKX transport")
    import ccxt

    options = {"enableRateLimit": True, "timeout": 20_000}
    if proxy := proxy_url(env):
        options["httpsProxy"] = proxy
    if has_keys(env):
        options |= {
            "apiKey": env["OKX_API_KEY"],
            "secret": env["OKX_API_SECRET"],
            "password": env["OKX_API_PASSPHRASE"],
        }
    client = ccxt.okx(options)
    if (not live_trading(env)) if demo is None else demo:
        client.set_sandbox_mode(True)  # 请求头带 x-simulated-trading: 1，走欧易模拟交易
    return client


# ---------- 诊断：不显示密钥，只报告格式和这把 Key 属于哪个环境 ----------

UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
SECRET = re.compile(r"[0-9a-zA-Z]{32}")
# 欧易私有接口常见错误码（以欧易文档为准）
ERROR_HINTS = {
    "50101": "这把 Key 和当前环境不匹配（模拟盘 Key 连了实盘，或反过来）",
    "50105": "Passphrase 不对",
    "50110": "IP 不在这把 Key 的白名单里",
    "50111": "欧易不认识这个 API Key（复制错了，或者 Key 已删除）",
    "50113": "签名不对，通常是 Secret Key 填错",
    "50119": "这个 API Key 不存在",
}
LABELS = {
    "OKX_API_KEY": "API Key",
    "OKX_API_SECRET": "Secret Key",
    "OKX_API_PASSPHRASE": "Passphrase",
}


def shape_report(env: dict[str, str]) -> list[str]:
    """只检查格式，不输出内容：长度、有没有空格 / 中文全角字符、像不像欧易的格式。"""
    lines = []
    for name in KEY_NAMES:
        value, label = env.get(name, ""), LABELS[name]
        if not value:
            lines.append(f"✕ {label}：没有填")
            continue
        issues = []
        if any(ch.isspace() for ch in value):
            issues.append("中间有空格")
        if not value.isascii():
            issues.append("含中文、全角或不可见字符")
        if name == "OKX_API_KEY" and not UUID.fullmatch(value):
            issues.append("不像欧易 API Key 的格式（应为 36 位、8-4-4-4-12 带横线）")
        if name == "OKX_API_SECRET" and not SECRET.fullmatch(value):
            issues.append("不像欧易 Secret Key 的格式（通常 32 位字母数字）")
        mark = "✕" if issues else "✓"
        lines.append(
            f"{mark} {label}：{len(value)} 位" + (f"，{'；'.join(issues)}" if issues else "")
        )
    return lines


def _code(error: Exception) -> str | None:
    code = getattr(error, "exchange_code", None)
    if isinstance(code, str) and re.fullmatch(r"[0-9]{3,6}", code):
        return code
    found = re.search(r'"code"\s*:\s*"(\d+)"', str(error))
    return found.group(1) if found else None


def safe_error(error: Exception) -> str:
    """Do not expose exception text: request URLs/headers may contain credentials."""
    code = _code(error)
    if code in ERROR_HINTS:
        return f"{type(error).__name__}（错误码 {code}：{ERROR_HINTS[code]}）"
    return type(error).__name__


def environment_report(env: dict[str, str], factory=make_client) -> list[str]:
    """默认只查模拟盘；显式开启实盘时才额外查询实盘账户配置。"""
    lines = []
    environments = [(True, "模拟盘")]
    if live_trading(env):
        environments.append((False, "实盘"))
    for demo, name in environments:
        try:
            perm = factory(env, demo=demo).privateGetAccountConfig()["data"][0].get("perm")
            lines.append(f"✓ 这把 Key 在【{name}】可用，权限：{perm}")
        except Exception as error:  # noqa: BLE001 — 只读诊断，把原因翻译出来
            code = _code(error)
            hint = ERROR_HINTS.get(code, f"{type(error).__name__}")
            lines.append(f"✕ 【{name}】不可用：{hint}" + (f"（错误码 {code}）" if code else ""))
    return lines


@dataclass
class CheckReport:
    demo: bool
    lines: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def check(client, env: dict[str, str]) -> CheckReport:
    """只读检查：公开行情 → （有 Key 时）账户配置、Key 权限、USDT 余额。"""
    report = CheckReport(demo=not live_trading(env))
    try:
        report.lines.append(f"欧易服务器时间：{client.iso8601(client.fetch_time())}")
        last = client.fetch_ticker(CHECK_SYMBOL)["last"]
        report.lines.append(f"公开行情正常：BTC-USDT 永续最新价 {last}")
    except Exception as error:  # noqa: BLE001 — 网络问题原样报告，不吞掉
        report.problems.append(f"连不上欧易公开接口：{safe_error(error)}")
        return report

    if not has_keys(env):
        missing = [name for name in KEY_NAMES if not env.get(name)]
        report.problems.append(
            "还没有填 API Key：在仓库根目录的 .env 里填好 " + "、".join(missing)
            + "（见 docs/exchange/okx-demo-setup.md）"
        )  # fmt: skip
        return report
    report.lines.append(f"使用的 API Key：{mask(env['OKX_API_KEY'])}")

    try:
        config = client.privateGetAccountConfig()["data"][0]
    except Exception as error:  # noqa: BLE001
        report.problems.append(
            f"私有接口失败：{safe_error(error)}。常见原因：Key / Secret / Passphrase "
            "填错；用实盘 Key 连了模拟盘（或反过来）；Key 绑定了 IP 白名单但出口 IP 不同。"
        )
        return report
    perms = {p.strip() for p in str(config.get("perm", "")).split(",") if p.strip()}
    report.lines.append(f"Key 权限：{'、'.join(sorted(perms)) or '（未返回）'}")
    if "withdraw" in perms:
        report.problems.append(
            "这把 Key 开了提币权限，违反风控红线 6：请删除它，重新创建只有读取 + 交易的 Key"
        )
    if "trade" not in perms:
        report.problems.append("这把 Key 没有交易权限：模拟盘下单测试会失败，请重建时勾上交易")
    report.lines.append(
        f"账户模式 acctLv={config.get('acctLv')}，持仓模式 posMode={config.get('posMode')}"
    )

    try:
        balance = client.fetch_balance()
        usdt = balance.get("USDT", {})
        report.lines.append(f"USDT 余额：总额 {usdt.get('total')}，可用 {usdt.get('free')}")
    except Exception as error:  # noqa: BLE001
        report.problems.append(f"查询余额失败：{safe_error(error)}")
    return report
