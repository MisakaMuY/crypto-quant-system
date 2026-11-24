"""System-wide operational health audit, vulnerability detection, and adjustment history."""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trader.config import DEFAULT_SETTINGS_PATH, TraderSettings
from trader.evolution_hub import EvolutionHub, _utc_str_to_local, default_hub_dir
from trader.generation_manager import GenerationManager
from trader.store import TraderStore
from trader.trading_modes import get_trading_mode

MAX_ADJUSTMENT_HISTORY = 200

DURATION_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<15分钟", 0.0, 15.0),
    ("15~30分钟", 15.0, 30.0),
    ("30~60分钟", 30.0, 60.0),
    ("60~120分钟", 60.0, 120.0),
    (">120分钟", 120.0, float("inf")),
)


def adjustment_history_path(hub_dir: Path | None = None) -> Path:
    return (hub_dir or default_hub_dir()) / "system_adjustment_history.json"


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_json_list(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_adjustment_history(hub_dir: Path | None = None) -> list[dict[str, Any]]:
    return _read_json_list(adjustment_history_path(hub_dir))


def run_system_health_audit(
    *,
    hub_dir: Path | None = None,
    db_path: Path | None = None,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    """Run a comprehensive read-only health & vulnerability scan across OKX trades, blind backtests, and settings."""
    hub = EvolutionHub(hub_dir)
    mgr = GenerationManager()
    active_gen = mgr.get_generation()
    settings = TraderSettings.load(settings_path or DEFAULT_SETTINGS_PATH)
    diag = hub.get_converged_diagnosis(workspace_only=False, eligible_only=True)
    evo_history = hub.ensure_history_backfilled(mgr)

    # Scan OKX SQLite store across demo & live for exact holding duration analytics
    store = TraderStore(db_path) if db_path is not None else TraderStore()
    sqlite_closed = []
    for mode_name in ("demo", "live"):
        for t in store.recent_closed_trades(mode_name, limit=500):
            r_str = str(t.exit_reason or "")
            if t.strategy_id in {"PIPELINE_TEST", ""} or "PIPELINE_TEST" in r_str:
                continue
            if r_str in {"ENTRY_EXPIRED", "ENTRY_CANCELED"}:
                continue
            sqlite_closed.append(t)

    bucket_rows: list[dict[str, Any]] = []
    durations: list[float] = []
    exit_counts: Counter[str] = Counter()
    okx_wins = 0
    okx_pnl_total = 0.0
    okx_fee_total = 0.0

    trade_records: list[dict[str, Any]] = []
    for t in sqlite_closed:
        pnl = float(t.realized_pnl or 0.0)
        fee = float(t.fee or 0.0)
        exit_counts[str(t.exit_reason or "UNKNOWN")] += 1
        okx_pnl_total += pnl
        okx_fee_total += fee
        if pnl >= 0:
            okx_wins += 1
        dur_m = (
            max(0.0, float(t.closed_ms - t.opened_ms) / 60_000.0)
            if (t.opened_ms and t.closed_ms and t.closed_ms > t.opened_ms)
            else 0.0
        )
        if dur_m > 0:
            durations.append(dur_m)
        trade_records.append({"dur_m": dur_m, "pnl": pnl, "fee": fee})

    for b_label, lo_m, hi_m in DURATION_BUCKETS:
        sub = [x for x in trade_records if x["dur_m"] > 0 and lo_m <= x["dur_m"] < hi_m]
        n = len(sub)
        wins = sum(1 for x in sub if x["pnl"] >= 0)
        pnl_sum = round(sum(x["pnl"] for x in sub), 2)
        fee_sum = round(sum(x["fee"] for x in sub), 2)
        wr = round(wins / n, 4) if n else 0.0
        if n == 0:
            verdict = "暂无样本"
        elif lo_m == 0.0 and pnl_sum < 0:
            verdict = "手续费与噪音磨损偏重"
        elif lo_m == 30.0 and pnl_sum > 0 and wr >= 0.55:
            verdict = "黄金盈利区间（高胜率）"
        elif lo_m == 60.0 and pnl_sum < 0:
            verdict = "横盘久持拖成大亏"
        elif pnl_sum >= 0:
            verdict = "整体正收益"
        else:
            verdict = "净亏损区间"
        bucket_rows.append(
            {
                "label": b_label,
                "count": n,
                "wins": wins,
                "win_rate": wr,
                "pnl_usdt": pnl_sum,
                "fee_usdt": fee_sum,
                "verdict_cn": verdict,
            }
        )

    durations.sort()
    dur_n = len(durations)
    dur_stats = {
        "count": dur_n,
        "min_m": round(durations[0], 1) if dur_n else 0.0,
        "p25_m": round(durations[dur_n // 4], 1) if dur_n else 0.0,
        "median_m": round(durations[dur_n // 2], 1) if dur_n else 0.0,
        "p75_m": round(durations[(3 * dur_n) // 4], 1) if dur_n else 0.0,
        "max_m": round(durations[-1], 1) if dur_n else 0.0,
    }

    okx_total_n = len(sqlite_closed)
    okx_wr = round(okx_wins / okx_total_n, 4) if okx_total_n else float(diag.get("okx_win_rate", 0.0) or 0.0)
    if okx_total_n == 0 and int(diag.get("total_okx_trades", 0) or 0) > 0:
        okx_total_n = int(diag["total_okx_trades"])
        okx_pnl_total = float(diag.get("okx_total_pnl_usdt", 0.0) or 0.0)

    bt_cases = int(diag.get("total_backtest_cases", 0) or 0)
    bt_traded = int(diag.get("traded_backtest_cases", 0) or 0)
    bt_wr = float(diag.get("backtest_win_rate", 0.0) or 0.0)
    bt_avg_r = float(diag.get("backtest_avg_r", 0.0) or 0.0)
    bt_ms_r = float(diag.get("mainstream_avg_r", 0.0) or 0.0)
    bt_trade_rate = (bt_traded / bt_cases) if bt_cases > 0 else 0.0

    mods = diag.get("module_breakdown") or {}
    dyn_share = float((mods.get("DYNAMIC_SELECTOR") or {}).get("issue_share_pct", 0.0) or 0.0)
    se = diag.get("smart_exit_analysis") or {}
    se_vc = se.get("verdict_counts") or {}
    late_n = int(se_vc.get("SMART_GIVEBACK_LATE", 0) or 0)
    sl = diag.get("smart_leverage_analysis") or {}
    bt_ld = sl.get("backtest_dynamic") or {}
    lev_vc = sl.get("verdict_counts") or {}
    liq_n = int(bt_ld.get("liq_count", 0) or 0)
    over_lev_n = int(lev_vc.get("LEV_OVER_LEVERAGED", 0) or 0)

    # Automated vulnerability & diagnostic rules
    findings: list[dict[str, str]] = []

    b_lt15 = bucket_rows[0]
    if b_lt15["count"] >= 5 and (b_lt15["pnl_usdt"] < -100.0 or b_lt15["win_rate"] < 0.45):
        findings.append(
            {
                "severity": "HIGH" if b_lt15["pnl_usdt"] < -500.0 else "MEDIUM",
                "category": "超短噪音磨损",
                "title": "<15分钟超短单亏损与手续费磨损偏高",
                "evidence": f"{b_lt15['count']} 笔 | 胜率 {b_lt15['win_rate']:.1%} | 净盈亏 {b_lt15['pnl_usdt']:+.2f}U | 手续费 {b_lt15['fee_usdt']:+.2f}U",
                "suggestion": "维持手续费安全门槛 ≥ 4.0x 与入场结构过滤，避免 5m 随机毛刺触发超短无效单。",
            }
        )

    b_60_120 = bucket_rows[3]
    stag_exits = sum(cnt for reason, cnt in exit_counts.items() if "STAGNATION" in reason.upper())
    timeout_exits = sum(cnt for reason, cnt in exit_counts.items() if "TIMEOUT" in reason.upper())
    if b_60_120["count"] >= 5 and b_60_120["pnl_usdt"] < -100.0:
        findings.append(
            {
                "severity": "HIGH" if b_60_120["pnl_usdt"] < -1000.0 else "MEDIUM",
                "category": "横盘久持风险",
                "title": "60~120分钟持仓区间产生显著回撤",
                "evidence": f"{b_60_120['count']} 笔 | 净盈亏 {b_60_120['pnl_usdt']:+.2f}U | 超时平仓 {timeout_exits} 笔 / 停滞平仓 {stag_exits} 笔",
                "suggestion": "保持开启「持仓停滞自动平仓」（45分钟未走出+0.25R即离场），防止横盘消耗拖成大亏。",
            }
        )

    b_30_60 = bucket_rows[2]
    if b_30_60["count"] >= 3 and b_30_60["pnl_usdt"] > 0 and b_30_60["win_rate"] >= 0.55:
        findings.append(
            {
                "severity": "OK",
                "category": "核心优势区间",
                "title": "30~60分钟短线黄金波段表现优异",
                "evidence": f"{b_30_60['count']} 笔 | 胜率 {b_30_60['win_rate']:.1%} | 净盈亏 {b_30_60['pnl_usdt']:+.2f}U",
                "suggestion": "继续围绕 30~90 分钟短线波段优化择策权重与 ATR 追踪锁盈。",
            }
        )

    if bt_cases >= 10:
        if dyn_share >= 45.0:
            findings.append(
                {
                    "severity": "HIGH" if dyn_share >= 60.0 else "MEDIUM",
                    "category": "动态择策滞后",
                    "title": "盲测「动态择策切换/漏单」占归因比重较高",
                    "evidence": f"DYNAMIC_SELECTOR 问题占比 {dyn_share:.1f}%（总盲测 {bt_cases} 例 / 均R {bt_avg_r:+.3f}R）",
                    "suggestion": "使用 15 分钟定频重扫 + 144 根(12h)短线实证窗口，加速行情切换响应。",
                }
            )
        if bt_trade_rate < 0.45:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "category": "回测开仓门槛",
                    "title": f"随机盲测成交率偏低 ({bt_trade_rate:.1%})",
                    "evidence": f"{bt_cases} 个切点仅成交 {bt_traded} 笔 | 准入门槛 {active_gen.quality_floor:.0f}分 / 费率 {active_gen.min_fee_multiple:.1f}x",
                    "suggestion": "在升级或实盘中观察 SELECTOR_THRESHOLD 占比，避免门槛过高错失有效短线单边。",
                }
            )
        if bt_ms_r <= -0.10:
            findings.append(
                {
                    "severity": "HIGH",
                    "category": "主力币预期负值",
                    "title": "盲测主力核心币平均期望 R 仍为负值",
                    "evidence": f"主力核心币均R {bt_ms_r:+.3f}R | 全库盲测均R {bt_avg_r:+.3f}R（{bt_cases} 例）",
                    "suggestion": "结合「子策略功过榜」继续暂停负贡献策略并优化入场结构过滤，用 4 小时短线盲测回归对比。",
                }
            )

    if late_n >= 2:
        findings.append(
            {
                "severity": "MEDIUM",
                "category": "止盈锁利延迟",
                "title": f"出现 {late_n} 笔浮盈回吐未及时保本/锁盈案例",
                "evidence": f"SMART_GIVEBACK_LATE={late_n} 笔 | 保本线 +{active_gen.breakeven_trigger_r:.2f}R / 追踪 +{active_gen.trailing_trigger_r:.2f}R",
                "suggestion": "若下一轮仍偏高，可通过一键升级微降保本触发门槛。",
            }
        )

    if liq_n > 0 or over_lev_n > 0:
        findings.append(
            {
                "severity": "HIGH",
                "category": "杠杆强平隐患",
                "title": "检测到触发强平或动态杠杆安全缓冲不足案例",
                "evidence": f"强平事件 {liq_n} 笔 / 过高杠杆判例 {over_lev_n} 笔 | 当前系数 {active_gen.dynamic_lev_scale:.2f}x",
                "suggestion": "优先使用「智能动态杠杆」，并确保开启「止损必须在强平价之前」。",
            }
        )

    mode_spec = get_trading_mode(getattr(settings, "trading_mode", None))
    max_ok_lb = max(180, mode_spec.lookback_bars + 36)
    max_ok_rs = max(20, mode_spec.rescan_min + 5)
    param_gaps: list[str] = []
    if int(settings.adaptive_lookback_bars) > max_ok_lb:
        param_gaps.append(f"回看窗口={settings.adaptive_lookback_bars}根(建议≤{mode_spec.lookback_bars})")
    if int(settings.adaptive_rescan_min) > max_ok_rs:
        param_gaps.append(f"重扫间隔={settings.adaptive_rescan_min}m(建议≤{mode_spec.rescan_min}m)")
    if not settings.enable_stagnation_exit:
        param_gaps.append("停滞平仓未开启")
    if param_gaps:
        findings.append(
            {
                "severity": "MEDIUM",
                "category": "短线参数配置",
                "title": f"当前配置与「{mode_spec.short_label}」推荐节奏存在偏差",
                "evidence": f"模式 {mode_spec.short_label} | " + "；".join(param_gaps),
                "suggestion": f"建议对齐 {mode_spec.lookback_bars} 根回看、{mode_spec.rescan_min} 分钟重扫，并保持「持仓停滞自动平仓」开启。",
            }
        )
    else:
        findings.append(
            {
                "severity": "OK",
                "category": "短线参数对齐",
                "title": f"运行节奏已对齐「{mode_spec.short_label}」配置",
                "evidence": f"模式 {mode_spec.short_label} | 回看 {settings.adaptive_lookback_bars} 根 | 重扫 {settings.adaptive_rescan_min} 分钟 | 停滞平仓={'已开启' if settings.enable_stagnation_exit else '关闭'}",
                "suggestion": "持续收集新版运行记录，待积累足够样本后对比前后收益。",
            }
        )

    if not any(f["severity"] != "OK" for f in findings) and okx_total_n == 0 and bt_cases == 0:
        findings.append(
            {
                "severity": "OK",
                "category": "系统就绪",
                "title": "暂无历史样本与异常漏洞",
                "evidence": f"当前激活代数 {active_gen.display_title()}",
                "suggestion": "先运行 4 小时短线随机盲测或在模拟盘跑一轮实盘交易后再体检。",
            }
        )

    penalty = sum(
        15 if f["severity"] == "HIGH" else (7 if f["severity"] == "MEDIUM" else (3 if f["severity"] == "LOW" else 0))
        for f in findings
    )
    health_score = max(25, min(100, 100 - penalty))

    high_cnt = sum(1 for f in findings if f["severity"] == "HIGH")
    med_cnt = sum(1 for f in findings if f["severity"] == "MEDIUM")
    now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")

    summary_lines = [
        f"【体检时间】{_utc_str_to_local(now_utc)} | 综合健康评分：{health_score}/100（高危 {high_cnt} 项 / 中危 {med_cnt} 项）",
        f"【当前配置】模式：{mode_spec.short_label} | 代数：{active_gen.display_title()} | 杠杆：{settings.leverage_mode}({settings.leverage}x) | 回看：{settings.adaptive_lookback_bars}根 | 重扫：{settings.adaptive_rescan_min}m | 停滞平仓：{'开' if settings.enable_stagnation_exit else '关'}",
        f"【欧易实盘/模拟盘】已平仓 {okx_total_n} 笔 | 胜率 {okx_wr:.1%} | 净盈亏 {okx_pnl_total:+.2f}U | 手续费 {okx_fee_total:+.2f}U | 持仓中位 {dur_stats['median_m']:.1f} 分钟（最长 {dur_stats['max_m']:.1f}m）",
        f"【随机盲测验证】{diag.get('total_batches', 0)} 批 / {bt_cases} 切点（成交 {bt_traded} 笔, 成交率 {bt_trade_rate:.1%}）| 胜率 {bt_wr:.1%} | 全均R {bt_avg_r:+.3f}R | 主力均R {bt_ms_r:+.3f}R | 动态择策问题占比 {dyn_share:.1f}%",
        "",
        "【持仓时长分段体检】",
    ]
    for b in bucket_rows:
        summary_lines.append(
            f"  · {b['label']:8s}：{b['count']:3d} 笔 | 胜率 {b['win_rate']:.1%} | 净盈亏 {b['pnl_usdt']:+9.2f}U | 手续费 {b['fee_usdt']:+8.2f}U -> {b['verdict_cn']}"
        )
    summary_lines.append("")
    summary_lines.append("【检出漏洞与优化建议】")
    for idx, f in enumerate(findings, 1):
        summary_lines.append(f"  {idx}. [{f['severity']}] {f['title']}（{f['evidence']}）-> {f['suggestion']}")

    return {
        "audited_at_utc": now_utc,
        "audited_at_local": _utc_str_to_local(now_utc),
        "health_score": health_score,
        "high_count": high_cnt,
        "medium_count": med_cnt,
        "active_gen_id": active_gen.gen_id,
        "active_gen_label": active_gen.display_title(),
        "okx_total_trades": okx_total_n,
        "okx_win_rate": okx_wr,
        "okx_total_pnl_usdt": round(okx_pnl_total, 2),
        "okx_total_fee_usdt": round(okx_fee_total, 2),
        "duration_stats": dur_stats,
        "duration_buckets": bucket_rows,
        "exit_counts": dict(exit_counts),
        "backtest_batches": int(diag.get("total_batches", 0) or 0),
        "backtest_cases": bt_cases,
        "backtest_traded": bt_traded,
        "backtest_trade_rate": round(bt_trade_rate, 4),
        "backtest_win_rate": bt_wr,
        "backtest_avg_r": bt_avg_r,
        "backtest_mainstream_avg_r": bt_ms_r,
        "dynamic_selector_share_pct": dyn_share,
        "evolution_rounds": len(evo_history),
        "findings": findings,
        "summary_text": "\n".join(summary_lines),
    }


def record_adjustment_entry(
    *,
    kind: str,
    title: str,
    changes_summary: str,
    notes: str = "",
    audit: dict[str, Any] | None = None,
    hub_dir: Path | None = None,
    entry_id: str = "",
    timestamp_utc: str = "",
) -> dict[str, Any]:
    """Append or update an entry in system_adjustment_history.json (newest first)."""
    path = adjustment_history_path(hub_dir)
    items = _read_json_list(path)
    ts_utc = timestamp_utc.strip() or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    ts_local = _utc_str_to_local(ts_utc)
    eid = entry_id.strip() or f"adj_{datetime.now(UTC):%Y%m%d%H%M%S}_{len(items) + 1}"

    aud = audit or {}
    entry = {
        "entry_id": eid,
        "timestamp_utc": ts_utc,
        "timestamp_local": ts_local,
        "kind": kind,
        "title": title,
        "generation_id": str(aud.get("active_gen_id") or GenerationManager().get_active_generation_id()),
        "generation_label": str(aud.get("active_gen_label") or GenerationManager().get_generation().display_title()),
        "health_score": int(aud.get("health_score", 0) or 0),
        "okx_snapshot": {
            "trades": int(aud.get("okx_total_trades", 0) or 0),
            "win_rate": float(aud.get("okx_win_rate", 0.0) or 0.0),
            "pnl_usdt": float(aud.get("okx_total_pnl_usdt", 0.0) or 0.0),
        },
        "backtest_snapshot": {
            "cases": int(aud.get("backtest_cases", 0) or 0),
            "win_rate": float(aud.get("backtest_win_rate", 0.0) or 0.0),
            "avg_r": float(aud.get("backtest_avg_r", 0.0) or 0.0),
            "mainstream_avg_r": float(aud.get("backtest_mainstream_avg_r", 0.0) or 0.0),
        },
        "changes_summary": changes_summary,
        "notes": notes,
    }
    filtered = [x for x in items if str(x.get("entry_id") or "") != eid]
    filtered.insert(0, entry)
    _write_json_list(path, filtered[:MAX_ADJUSTMENT_HISTORY])
    return entry


def ensure_baseline_adjustments(
    *,
    hub_dir: Path | None = None,
    db_path: Path | None = None,
    settings_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Seed adjustment history from existing evolution archives + current v2.0.17 short-term milestone if empty."""
    existing = load_adjustment_history(hub_dir)
    if existing:
        return existing

    audit = run_system_health_audit(hub_dir=hub_dir, db_path=db_path, settings_path=settings_path)
    hub = EvolutionHub(hub_dir)
    evo_history = hub.ensure_history_backfilled()

    for h in reversed(evo_history):
        record_adjustment_entry(
            entry_id=f"evo_{h.get('new_gen_id', '')}",
            kind="量策代数进化",
            title=f"策略升级：{h.get('new_gen_label') or h.get('new_gen_id')}",
            changes_summary=str(h.get("adjustment_summary") or h.get("notes") or "策略参数迭代升级"),
            notes=str(h.get("notes") or ""),
            audit={
                "active_gen_id": h.get("new_gen_id"),
                "active_gen_label": h.get("new_gen_label"),
                "health_score": audit["health_score"],
                "okx_total_trades": h.get("total_okx_trades", 0),
                "okx_win_rate": h.get("okx_win_rate", 0.0),
                "okx_total_pnl_usdt": h.get("okx_total_pnl_usdt", 0.0),
                "backtest_cases": h.get("total_backtest_cases", 0),
                "backtest_win_rate": h.get("backtest_win_rate", 0.0),
                "backtest_avg_r": h.get("backtest_avg_r", 0.0),
                "mainstream_avg_r": h.get("mainstream_avg_r", 0.0),
            },
            hub_dir=hub_dir,
            timestamp_utc=str(h.get("archived_at_utc") or ""),
        )

    record_adjustment_entry(
        entry_id="milestone_v2_0_17_short_term",
        kind="短线参数改造",
        title="v2.0.17 短线黄金节奏与停滞平仓综合改造",
        changes_summary=(
            "29策略停滞平仓45分钟/+0.25R激活；定时重扫30m→15m；滚动回看240根→144根(12h)；"
            "随机盲测T后验证时长默认4.0h(0.5~24h)并对齐90m预测验收；候选池v2中文化；设置中心支持最大化；新增品牌图标双击体检与调整历史"
        ),
        notes="基于 95 笔欧易平仓分段分析（30~60m胜率81.8% / 60~120m死扛亏7,480U）与 BTC/ETH/SOL 10m~120m 真实波幅实证校准。",
        audit=audit,
        hub_dir=hub_dir,
    )
    return load_adjustment_history(hub_dir)


def build_audit_ai_brief(
    audit: dict[str, Any],
    *,
    hub_dir: Path | None = None,
) -> tuple[Path, str]:
    """Write SYSTEM_HEALTH_AUDIT_LATEST.md and return (brief_path, Antigravity prompt)."""
    resolved_hub = hub_dir or default_hub_dir()
    resolved_hub.mkdir(parents=True, exist_ok=True)
    brief_path = resolved_hub / "SYSTEM_HEALTH_AUDIT_LATEST.md"
    adj_history = load_adjustment_history(resolved_hub)

    lines = [
        "# 加密货币量化系统 v2 · 全系统综合运行体检与漏洞审计报告",
        f"- 体检时间：{audit['audited_at_local']} (UTC {audit['audited_at_utc']})",
        f"- 综合健康评分：**{audit['health_score']} / 100**（高危 {audit['high_count']} 项 / 中危 {audit['medium_count']} 项）",
        f"- 当前激活代数：`{audit['active_gen_id']}` ({audit['active_gen_label']})",
        "",
        "## 一、核心指标总览",
        f"- 欧易实盘/模拟盘：{audit['okx_total_trades']} 笔 | 胜率 {audit['okx_win_rate']:.1%} | 净盈亏 {audit['okx_total_pnl_usdt']:+.2f} USDT | 手续费 {audit['okx_total_fee_usdt']:+.2f} USDT",
        f"- 持仓时长分布：中位 {audit['duration_stats']['median_m']:.1f} 分钟（P25={audit['duration_stats']['p25_m']:.1f}m / P75={audit['duration_stats']['p75_m']:.1f}m / Max={audit['duration_stats']['max_m']:.1f}m）",
        f"- 随机盲测：{audit['backtest_batches']} 批 / {audit['backtest_cases']} 切点（成交 {audit['backtest_traded']} 笔，成交率 {audit['backtest_trade_rate']:.1%}）| 胜率 {audit['backtest_win_rate']:.1%} | 全均R {audit['backtest_avg_r']:+.3f}R | 主力均R {audit['backtest_mainstream_avg_r']:+.3f}R",
        "",
        "## 二、欧易平仓按持仓时长分段表现",
    ]
    for b in audit["duration_buckets"]:
        lines.append(
            f"- **{b['label']}**：{b['count']} 笔 | 胜率 {b['win_rate']:.1%} | 净盈亏 {b['pnl_usdt']:+.2f}U | 手续费 {b['fee_usdt']:+.2f}U -> {b['verdict_cn']}"
        )

    lines.extend(["", "## 三、自动检出漏洞与优化建议"])
    for idx, f in enumerate(audit["findings"], 1):
        lines.append(f"{idx}. **[{f['severity']} · {f['category']}] {f['title']}**")
        lines.append(f"   - 证据：{f['evidence']}")
        lines.append(f"   - 建议：{f['suggestion']}")

    lines.extend(["", "## 四、近期综合调整历史（最近 8 条）"])
    if adj_history:
        for h in adj_history[:8]:
            lines.append(
                f"- `{h.get('timestamp_local')}` [{h.get('kind')}] **{h.get('title')}** | 健康分 {h.get('health_score', '-')} | {h.get('changes_summary')}"
            )
    else:
        lines.append("- 暂无调整历史。")

    brief_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    prompt = (
        f"请阅读最新生成的「系统综合运行体检与漏洞审计报告」：\n"
        f"`{brief_path}`\n\n"
        f"当前综合健康评分 {audit['health_score']}/100（高危 {audit['high_count']} 项 / 中危 {audit['medium_count']} 项），"
        f"当前激活代数 `{audit['active_gen_id']}`，欧易 {audit['okx_total_trades']} 笔净盈亏 {audit['okx_total_pnl_usdt']:+.2f}U，"
        f"随机盲测 {audit['backtest_cases']} 例（主力均R {audit['backtest_mainstream_avg_r']:+.3f}R）。\n\n"
        f"请逐项复核报告中的高/中危漏洞、持仓时长分段盈亏漏损点与最近综合调整历史，"
        f"给出进一步代码级或参数级修复建议，并在修改后跑全量测试验证收益与胜率改善！"
    )
    return brief_path, prompt
