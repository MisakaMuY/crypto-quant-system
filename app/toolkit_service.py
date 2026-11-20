"""Read-only toolkit discovery and explicit account queries. No write dispatcher exists."""

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from exchange.okx import ENV_FILE
from execution.okx_account import account_client, account_report, read_rows

OFFICIAL_URL = "https://github.com/okx/agent-skills"
CAPABILITIES = (
    ("行情与指标", "okx-cex-market", "价格、深度、K线、资金费、持仓量及技术指标", "只读查询"),
    (
        "合约与订单",
        "okx-cex-trade",
        "永续、现货、交割、期权、事件合约；下单、撤单、改单",
        "交易草稿",
    ),
    ("保护与条件单", "okx-cex-trade", "止盈止损、OCO、移动止损、追单、冰山与TWAP", "能力说明"),
    (
        "资产与持仓",
        "okx-cex-portfolio",
        "账户权益、可用资金、持仓、账单、费率与转账",
        "查询已接入 · 转账未开放",
    ),
    ("网格与DCA", "okx-cex-bot", "现货/合约网格、马丁、智能组合及定投", "方案预览 · 未部署"),
    ("收益产品", "okx-cex-earn", "活期、定期、闪赚、链上赚币、双币及自动赚币", "官方能力 · 未接入"),
    (
        "聪明钱",
        "okx-cex-smartmoney",
        "交易员排行、持仓、成交记录、共识及历史信号",
        "官方能力 · 未接入",
    ),
    (
        "资讯与情绪",
        "okx-sentiment-tracker",
        "新闻、币种情绪、宏观日历与市场热点",
        "官方能力 · 未接入",
    ),
    ("认证与授权", "okx-cex-auth", "官方OAuth或API Key配置及认证工具管理", "本地配置"),
    ("技能市场", "okx-cex-skill-mp", "搜索、安装、更新及签名校验", "官方能力 · 未接入"),
    ("赚币监控", "earn-hunter", "收益产品机会监控与通知", "未启用自动任务"),
)
OPERATIONS = {
    "balance": ("账户资金", None),
    "positions": ("合约持仓", "privateGetAccountPositions"),
    "orders": ("普通挂单（首100条）", "privateGetTradeOrdersPending"),
    "fills": ("最近成交（首100条）", "privateGetTradeFills"),
}


def local_status(home: Path | None = None) -> dict:
    """Only invoke --version; never run login, upgrade, setup or auth writes."""
    home = home or Path.home()
    found = {}
    for folder in (home / ".agents/skills", home / ".codex/skills"):
        for _, name, _, _ in CAPABILITIES:
            if (folder / name / "SKILL.md").is_file():
                found[name] = str(folder / name)
    executable = shutil.which("okx")
    version = "未安装"
    # Windows npm shims are .cmd files. Invoke Node directly, never through a shell.
    command = cli_version_command(executable)
    if command:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            if result.returncode == 0:
                version = result.stdout.splitlines()[0][:100]
            else:
                version = "已找到，版本检查失败"
        except (OSError, subprocess.SubprocessError):
            version = "已找到，无法启动或超时"
    return {"version": version, "skills": found, "cli_found": bool(command)}


def cli_version_command(executable: str | None) -> list[str] | None:
    if not executable:
        return None
    if Path(executable).suffix.lower() in {".cmd", ".ps1", ".bat"}:
        script = Path(executable).parent / "node_modules/@okx_ai/okx-trade-cli/dist/index.js"
        node = shutil.which("node")
        return [node, str(script), "--version"] if node and script.is_file() else None
    return [executable, "--version"]


def query_account(operation: str, mode: str, path: Path = ENV_FILE) -> dict:
    if operation not in OPERATIONS or mode not in {"demo", "live"}:
        raise ValueError("不支持的只读查询")
    # Existing transport enforces dedicated live-read credentials, permissions,
    # demo headers and secret-safe errors. Never choose credentials by fallback.
    report = account_report(path, mode, display_only=True)
    if not report.get("connected") or operation in {"balance", "positions"}:
        return report
    try:
        client = account_client(path, mode)
        method = getattr(client, OPERATIONS[operation][1])
        params = {"instType": "SWAP", "limit": "100"}
        rows = read_rows(method, params)
        # Project fields rather than forwarding arbitrary exchange JSON to the UI.
        keys = (
            "instId",
            "ordId",
            "side",
            "posSide",
            "ordType",
            "px",
            "sz",
            "state",
            "fillPx",
            "fillSz",
            "fee",
            "feeCcy",
            "ts",
        )
        report["rows"] = [{key: row.get(key, "") for key in keys} for row in rows]
    except Exception:  # noqa: BLE001 — no exchange exception text may expose credentials
        return {"connected": False, "mode": mode, "reason": "ORDER_READ_FAILED"}
    return report


def query_market(symbol: str) -> dict:
    if symbol not in {"BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"}:
        raise ValueError("不支持的USDT永续交易对")
    from execution.paper import public_client

    client = public_client()  # ccxt public transport, never toolkit private credentials.
    client.timeout = 5000
    try:
        ticker = client.fetch_ticker(symbol)
        candles = client.fetch_ohlcv(symbol, "15m", limit=48)
        funding = client.fetch_funding_rate(symbol)
        return {
            "symbol": symbol,
            "last": ticker.get("last"),
            "change": ticker.get("percentage"),
            "high": ticker.get("high"),
            "low": ticker.get("low"),
            "funding": funding.get("fundingRate"),
            "candles": candles,
            "observed": datetime.now(UTC).isoformat(),
        }
    except Exception:
        raise RuntimeError("公开行情读取失败，请检查网络或代理后重试。") from None
    finally:
        if callable(getattr(client, "close", None)):
            client.close()


def prompt_for(topic: str, mode: str) -> str:
    label = "模拟盘" if mode == "demo" else "实盘只读"
    return (
        f"使用OKX官方Skills，在{label}模式下{topic}。先检查本地工具和凭证状态。"
        "密钥只从本地.env读取，不要输出密钥。只做查询或生成交易草稿，"
        "不下单、不改单、不撤单、不转账、不创建机器人；不要更改已有交易服务。"
        "区分实时数据、估算和未验证信息，注明数据时间与来源。"
    )
