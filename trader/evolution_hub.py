"""Converged evolution hub: unifies random blind backtest discrepancies and OKX demo losses.

Keeps storage compact (metrics, diagnostics, and loss summaries only — never bulky bar arrays)
so historical accumulation stays fast and lightweight while driving Gen-N -> Gen-(N+1) upgrades
and generating concise AI summon briefs.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from data.catalog_optimizer import TIER1_MAINSTREAM_SYMBOLS, TIER_WEIGHTS
from trader.adaptive_leverage import (
    SMART_LEVERAGE_VERDICT_LABELS,
    evaluate_leverage_verdict,
    normalize_leverage_mode,
)
from trader.config import DEFAULT_RUNTIME_DIR
from trader.generation_manager import GenerationManager, QuantGenerationSpec
from trader.store import ManagedTrade, TraderStore
from trader.trading_modes import get_trading_mode, normalize_trading_mode

MAX_STORED_BATCHES = 50
MAX_STORED_OKX_LOSSES = 300
MAX_STORED_OKX_TRADES = 500
MAX_STORED_HISTORY = 200


def _utc_str_to_local(ts_utc: str) -> str:
    """Convert stored UTC timestamp string into local wall-clock YYYY-MM-DD HH:MM:SS."""
    raw = str(ts_utc or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=UTC)
            return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class NoNewSamplesError(ValueError):
    """Raised when attempting to evolve a new generation without any new backtest or OKX samples."""

SMART_EXIT_VERDICT_LABELS: dict[str, str] = {
    "SMART_SAVED_PROFIT": "保本/追踪锁盈有效",
    "SMART_TP_HIT": "精准命中自适应止盈",
    "SMART_TOO_TIGHT": "追踪/保本偏紧踏空后段",
    "SMART_GIVEBACK_LATE": "锁盈偏迟导致浮盈回吐",
    "SMART_DIRECT_SL": "直接止损/未入浮盈",
    "WINDOW_CUTOFF": "测试窗口截止(非策略止损)",
    "MANUAL_EXIT": "手动固定止盈止损对照",
    "NO_TRADE": "未触发入场",
}

MODULE_LABELS_CN: dict[str, str] = {
    "MATCHED": "表现吻合 (盈利/避险有效)",
    "DYNAMIC_SELECTOR": "动态择策层 (切换速度/选策权重)",
    "STRATEGY_LOGIC": "策略内容层 (子策略逻辑/假突破)",
    "EXIT_AND_TRAIL": "止盈保本追踪层 (浮盈回吐/锁利)",
    "SELECTOR_THRESHOLD": "择策门槛层 (过滤太严漏大单边)",
}


def default_hub_dir() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_RUNTIME_DIR"):
        return Path(env_dir) / "evolution_hub"
    return DEFAULT_RUNTIME_DIR / "evolution_hub"


def _to_binance_symbol(inst_id: str) -> str:
    s = inst_id.upper().strip()
    if s.endswith("-USDT-SWAP"):
        return s[:-10] + "USDT"
    if s.endswith("-USDT"):
        return s[:-5] + "USDT"
    return s.replace("-", "")


def _infer_tier_weight(inst_or_sym: str) -> tuple[str, float]:
    sym = _to_binance_symbol(inst_or_sym)
    if sym in TIER1_MAINSTREAM_SYMBOLS:
        return "TIER1_MAINSTREAM", TIER_WEIGHTS["TIER1_MAINSTREAM"]
    return "TIER2_ACTIVE_PERP", TIER_WEIGHTS["TIER2_ACTIVE_PERP"]


@dataclass(frozen=True)
class OkxLossRecord:
    case_key: str
    mode: str
    trade_id: int
    inst_id: str
    tier: str
    evolution_weight: float
    side: str
    strategy_id: str
    entry_price: float
    exit_price: float
    stop_price: float
    peak_price: float
    realized_pnl: float
    fee: float
    peak_r: float
    realized_r: float
    exit_reason: str
    closed_at_utc: str
    upgrade_module: str
    diagnosis_cn: str
    is_open_floating: bool = False
    exit_mode: str = "SMART_ADAPTIVE"
    breakeven_armed: bool = False
    smart_exit_verdict: str = ""
    is_loss: bool = True
    leverage_mode: str = "dynamic"
    max_leverage: int = 3
    used_leverage: int = 3
    leverage_verdict: str = ""


OkxTradeRecord = OkxLossRecord


class EvolutionHub:
    """Persistent lightweight store unifying blind backtests, OKX demo/live trades, and smart-exit analytics."""

    def __init__(self, hub_dir: Path | None = None) -> None:
        self.hub_dir = hub_dir or default_hub_dir()
        self.hub_dir.mkdir(parents=True, exist_ok=True)
        self.batches_path = self.hub_dir / "backtest_batches.json"
        self.okx_losses_path = self.hub_dir / "okx_loss_cases.json"
        self.okx_trades_path = self.hub_dir / "okx_trade_records.json"
        self.history_path = self.hub_dir / "evolution_history.json"
        self.workspace_state_path = self.hub_dir / "workspace_state.json"
        self.brief_path = self.hub_dir / "AI_EVOLUTION_BRIEF_LATEST.md"

    def _read_json_list(self, path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write_json_list(self, path: Path, items: list[dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _read_json_dict(self, path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_json_dict(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def load_batches(self) -> list[dict[str, Any]]:
        return self._read_json_list(self.batches_path)

    def load_okx_losses(self) -> list[dict[str, Any]]:
        return self._read_json_list(self.okx_losses_path)

    def load_okx_trades(self) -> list[dict[str, Any]]:
        if self.okx_trades_path.is_file():
            return self._read_json_list(self.okx_trades_path)
        return self.load_okx_losses()

    def load_workspace_state(self) -> dict[str, Any]:
        raw = self._read_json_dict(self.workspace_state_path)
        return {
            "cleared_batch_ids": [str(x) for x in raw.get("cleared_batch_ids", []) if x],
            "cleared_okx_keys": [str(x) for x in raw.get("cleared_okx_keys", []) if x],
            "last_cleared_at_utc": str(raw.get("last_cleared_at_utc") or ""),
            "last_cleared_at_local": str(raw.get("last_cleared_at_local") or ""),
            "clear_count": int(raw.get("clear_count", 0) or 0),
        }

    def save_workspace_state(self, state: dict[str, Any]) -> None:
        self._write_json_dict(self.workspace_state_path, state)

    def load_evolution_history(self) -> list[dict[str, Any]]:
        return self._read_json_list(self.history_path)

    def record_backtest_batch(self, batch_result: dict[str, Any]) -> str:
        """Persist compact summary & case attribution from a random blind backtest run."""
        compact_cases: list[dict[str, Any]] = []
        for c in batch_result.get("cases", []):
            compact_cases.append(
                {
                    "case_id": c.get("case_id"),
                    "symbol": c.get("symbol"),
                    "tier": c.get("tier"),
                    "evolution_weight": c.get("evolution_weight", 1.0),
                    "has_okx_perp": c.get("has_okx_perp", True),
                    "month": c.get("month"),
                    "cut_time_utc": c.get("cut_time_utc"),
                    "regime_at_t": c.get("regime_at_t"),
                    "predicted_direction": c.get("predicted_direction"),
                    "predicted_change_pct": c.get("predicted_change_pct"),
                    "direction_correct": bool(c.get("direction_correct", False)),
                    "final_decision": c.get("final_decision"),
                    "lead_strategy_id": c.get("lead_strategy_id", ""),
                    "lead_strategy_name": c.get("lead_strategy_name", ""),
                    "dynamic_switches": c.get("dynamic_switches", 0),
                    "trade_mfe_r": c.get("trade_mfe_r", 0.0),
                    "trade_mae_r": c.get("trade_mae_r", 0.0),
                    "net_r": c.get("net_r", 0.0),
                    "net_pnl_usdt": c.get("net_pnl_usdt", 0.0),
                    "unit_1u_end": c.get("unit_1u_end", 1.0),
                    "actual_change_pct": c.get("actual_change_pct", 0.0),
                    "exit_reason": c.get("exit_reason", ""),
                    "upgrade_module": c.get("upgrade_module", "MATCHED"),
                    "discrepancy_code": c.get("discrepancy_code", ""),
                    "diagnosis_cn": c.get("diagnosis_cn", ""),
                    "enable_smart_exit": bool(c.get("enable_smart_exit", True)),
                    "exit_mode": str(c.get("exit_mode", "SMART_ADAPTIVE")),
                    "target_r_planned": float(c.get("target_r_planned", 0.0) or 0.0),
                    "breakeven_triggered": bool(c.get("breakeven_triggered", False)),
                    "trailing_triggered": bool(c.get("trailing_triggered", False)),
                    "mfe_capture_ratio": float(c.get("mfe_capture_ratio", 0.0) or 0.0),
                    "smart_exit_verdict": str(c.get("smart_exit_verdict", "NO_TRADE")),
                    "leverage_mode": normalize_leverage_mode(c.get("leverage_mode")),
                    "max_leverage": int(c.get("max_leverage") or batch_result.get("max_leverage") or 3),
                    "used_leverage": int(c.get("used_leverage") or c.get("max_leverage") or 3),
                    "liq_triggered": bool(c.get("liq_triggered", False)),
                    "leverage_verdict": str(c.get("leverage_verdict", "NO_TRADE")),
                    "leverage_reason_cn": str(c.get("leverage_reason_cn", "")),
                }
            )

        summary_in = batch_result.get("summary", {}) or {}
        cfg_in = batch_result.get("config", {}) or {}
        fwd_h = batch_result.get("forward_hours") or summary_in.get("forward_hours")
        if fwd_h is None and isinstance(cfg_in, dict) and cfg_in.get("forward_hours") is not None:
            fwd_h = cfg_in.get("forward_hours")
        risk_p = batch_result.get("risk_pct") or summary_in.get("risk_pct")
        if risk_p is None and isinstance(cfg_in, dict) and cfg_in.get("risk_pct") is not None:
            risk_p = cfg_in.get("risk_pct")
        elig = batch_result.get("evolution_eligible")
        if elig is None:
            elig = summary_in.get("evolution_eligible", True)
        q_flag = str(batch_result.get("quality_flag") or summary_in.get("quality_flag") or ("VALID" if elig else "EXPERIMENTAL"))
        q_reason = str(batch_result.get("quality_reason_cn") or summary_in.get("quality_reason_cn") or "")
        ps_in = batch_result.get("params_snapshot") or {}
        raw_tmode = (
            batch_result.get("trading_mode")
            or summary_in.get("trading_mode")
            or (ps_in.get("trading_mode") if isinstance(ps_in, dict) else None)
            or (cfg_in.get("trading_mode") if isinstance(cfg_in, dict) else None)
        )
        tmode_id = normalize_trading_mode(raw_tmode, allow_auto=False)
        tmode_lbl = str(
            batch_result.get("trading_mode_label")
            or summary_in.get("trading_mode_label")
            or get_trading_mode(tmode_id).short_label
        )

        entry = {
            "batch_id": batch_result.get("batch_id") or f"rand-{datetime.now(UTC):%Y%m%d%H%M%S}",
            "created_at_utc": batch_result.get("created_at_utc") or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "generation_id": batch_result.get("generation_id", "gen_2"),
            "trading_mode": tmode_id,
            "trading_mode_label": tmode_lbl,
            "pool_mode": batch_result.get("pool_mode", "MAINSTREAM_PRIORITY"),
            "forward_hours": float(fwd_h) if fwd_h is not None else None,
            "risk_pct": float(risk_p) if risk_p is not None else None,
            "auto_randomized": bool(batch_result.get("auto_randomized", summary_in.get("auto_randomized", False))),
            "evolution_eligible": bool(elig),
            "quality_flag": q_flag,
            "quality_reason_cn": q_reason,
            "params_snapshot": batch_result.get("params_snapshot") or {},
            "seed": batch_result.get("seed", 0),
            "enable_smart_exit": bool(batch_result.get("enable_smart_exit", True)),
            "exit_mode": str(batch_result.get("exit_mode", "SMART_ADAPTIVE")),
            "leverage_mode": normalize_leverage_mode(batch_result.get("leverage_mode")),
            "max_leverage": int(batch_result.get("max_leverage") or 3),
            "summary": summary_in,
            "module_counts": batch_result.get("module_counts", {}),
            "strategy_breakdown": batch_result.get("strategy_breakdown", {}),
            "cases": compact_cases,
        }

        batches = [b for b in self.load_batches() if b.get("batch_id") != entry["batch_id"]]
        batches.insert(0, entry)
        self._write_json_list(self.batches_path, batches[:MAX_STORED_BATCHES])
        return str(entry["batch_id"])

    def delete_batch(self, batch_id: str) -> bool:
        """Delete a stored blind backtest batch (e.g., contaminated or experimental run)."""
        bid = str(batch_id or "").strip()
        if not bid:
            return False
        batches = self.load_batches()
        kept = [b for b in batches if str(b.get("batch_id") or "") != bid]
        if len(kept) == len(batches):
            return False
        self._write_json_list(self.batches_path, kept)
        ws = self.load_workspace_state()
        if bid in ws["cleared_batch_ids"]:
            ws["cleared_batch_ids"] = [x for x in ws["cleared_batch_ids"] if x != bid]
            self.save_workspace_state(ws)
        return True

    def set_batch_evolution_eligible(self, batch_id: str, eligible: bool, reason_cn: str = "") -> bool:
        """Toggle whether a batch is included in strategy evolution statistics."""
        bid = str(batch_id or "").strip()
        if not bid:
            return False
        batches = self.load_batches()
        changed = False
        for b in batches:
            if str(b.get("batch_id") or "") == bid:
                b["evolution_eligible"] = bool(eligible)
                b["quality_flag"] = "VALID" if eligible else "EXPERIMENTAL_MANUAL_EXCLUDED"
                b["quality_reason_cn"] = reason_cn or (
                    "已手动恢复为标准有效样本（计入升级）" if eligible else "已手动屏蔽出策略进化统计（仅留作对照）"
                )
                if isinstance(b.get("summary"), dict):
                    b["summary"]["evolution_eligible"] = bool(eligible)
                    b["summary"]["quality_flag"] = b["quality_flag"]
                    b["summary"]["quality_reason_cn"] = b["quality_reason_cn"]
                changed = True
                break
        if changed:
            self._write_json_list(self.batches_path, batches)
        return changed

    @staticmethod
    def _diagnose_okx_trade(
        trade: ManagedTrade,
        *,
        actual_pnl: float,
        exit_px: float,
        is_open_floating: bool = False,
    ) -> OkxLossRecord:
        entry = float(trade.entry_price or 0)
        stop = float(trade.stop_price or 0)
        peak = float(trade.peak_price or entry)
        risk_dist = abs(entry - stop) if (entry > 0 and stop > 0) else 0.0
        direction = 1.0 if trade.side.upper() == "LONG" else -1.0

        peak_r = 0.0
        if risk_dist > 0 and peak > 0:
            peak_r = max(0.0, direction * (peak - entry) / risk_dist)

        realized_r = 1.0 if actual_pnl > 0 else (-1.0 if actual_pnl < 0 else 0.0)
        if risk_dist > 0 and exit_px > 0 and entry > 0:
            realized_r = direction * (exit_px - entry) / risk_dist

        tier, weight = _infer_tier_weight(trade.inst_id)
        reason_u = (trade.exit_reason or "").upper()
        exit_mode = str(getattr(trade, "exit_mode", "") or "SMART_ADAPTIVE")
        be_armed = bool(getattr(trade, "breakeven_armed", False))
        is_loss = actual_pnl < 0 or "STOP_LOSS" in reason_u or (peak_r >= 0.8 and actual_pnl <= 0)

        if is_open_floating:
            se_verdict = "OPEN_FLOATING_LOSS" if actual_pnl < 0 else "OPEN_FLOATING"
            if peak_r >= 0.70:
                mod = "EXIT_AND_TRAIL"
                diag = f"持仓曾浮盈+{peak_r:.2f}R现转浮亏({actual_pnl:+.2f}U)，未及时保本锁利"
            else:
                mod = "STRATEGY_LOGIC"
                diag = f"当前持仓浮亏{actual_pnl:+.2f}U，入场后走势与策略预期不符"
        elif not is_loss:
            mod = "MATCHED"
            if exit_mode.startswith("MANUAL"):
                se_verdict = "MANUAL_EXIT"
                diag = f"手动止盈平仓({actual_pnl:+.2f}U, {realized_r:+.2f}R, {exit_mode})"
            elif "TRAILING_TP" in reason_u or "BREAKEVEN" in reason_u:
                se_verdict = "SMART_SAVED_PROFIT"
                diag = (
                    f"智能保本/追踪锁利生效({actual_pnl:+.2f}U, {realized_r:+.2f}R / Peak +{peak_r:.2f}R, {trade.exit_reason})"
                )
            elif "TAKE_PROFIT" in reason_u:
                se_verdict = "SMART_TP_HIT"
                diag = f"命中智能自适应止盈({actual_pnl:+.2f}U, {realized_r:+.2f}R)"
            else:
                se_verdict = "SMART_SAVED_PROFIT"
                diag = f"盈利/保本平仓({actual_pnl:+.2f}U, {realized_r:+.2f}R, {trade.exit_reason or 'WIN'})"
        else:
            if exit_mode.startswith("MANUAL"):
                se_verdict = "MANUAL_EXIT"
            elif "TRAILING_TP" in reason_u or "BREAKEVEN" in reason_u:
                se_verdict = "SMART_TOO_TIGHT" if realized_r < 0.1 else "SMART_DIRECT_SL"
            elif peak_r >= 0.75:
                se_verdict = "SMART_GIVEBACK_LATE"
            else:
                se_verdict = "SMART_DIRECT_SL"

            if peak_r >= 0.75:
                mod = "EXIT_AND_TRAIL"
                diag = f"曾达+{peak_r:.2f}R浮盈却回吐亏损({actual_pnl:+.2f}U, {trade.exit_reason})，需提前保本/收紧追踪"
            elif "FLIP" in reason_u or "STAGNATION" in reason_u or "TIMEOUT" in reason_u:
                mod = "DYNAMIC_SELECTOR"
                diag = f"持仓停滞/状态切换反转亏损({actual_pnl:+.2f}U, {trade.exit_reason})，动态择策切换偏慢"
            else:
                mod = "STRATEGY_LOGIC"
                diag = f"入场后直接触发止损({actual_pnl:+.2f}U, {trade.exit_reason or 'SL'})，需审核策略 {trade.strategy_id}"

        lev_mode = normalize_leverage_mode(getattr(trade, "leverage_mode", "dynamic"))
        used_lev = max(1, int(getattr(trade, "leverage", 3) or 3))
        max_lev = max(used_lev, int(getattr(trade, "max_leverage", used_lev) or used_lev))
        stop_pct = (risk_dist / entry * 100.0) if (entry > 0 and risk_dist > 0) else 0.0
        liq_flag = "LIQ" in reason_u
        est_mae_r = min(0.0, realized_r) if is_loss else -0.25
        lev_verdict = evaluate_leverage_verdict(
            leverage_mode=lev_mode,
            max_leverage=max_lev,
            used_leverage=used_lev,
            net_r=realized_r,
            trade_mae_r=est_mae_r,
            stop_pct=stop_pct,
            liq_triggered=liq_flag,
        )

        closed_ms = trade.closed_ms or trade.opened_ms
        ts_str = (
            datetime.fromtimestamp(closed_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
            if closed_ms
            else datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        )
        key = f"{trade.mode}:{'open' if is_open_floating else 'closed'}:{trade.id}"
        return OkxLossRecord(
            case_key=key,
            mode=trade.mode,
            trade_id=trade.id,
            inst_id=trade.inst_id,
            tier=tier,
            evolution_weight=weight,
            side=trade.side,
            strategy_id=trade.strategy_id,
            entry_price=entry,
            exit_price=exit_px,
            stop_price=stop,
            peak_price=peak,
            realized_pnl=round(actual_pnl, 4),
            fee=round(float(trade.fee or 0), 4),
            peak_r=round(peak_r, 3),
            realized_r=round(realized_r, 3),
            exit_reason=trade.exit_reason or ("OPEN_FLOATING_LOSS" if is_open_floating else ("LOSS" if is_loss else "WIN")),
            closed_at_utc=ts_str,
            upgrade_module=mod,
            diagnosis_cn=diag,
            is_open_floating=is_open_floating,
            exit_mode=exit_mode,
            breakeven_armed=be_armed,
            smart_exit_verdict=se_verdict,
            is_loss=is_loss,
            leverage_mode=lev_mode,
            max_leverage=max_lev,
            used_leverage=used_lev,
            leverage_verdict=lev_verdict,
        )

    def record_okx_trade_case(self, trade: ManagedTrade, *, is_open_floating: bool = False) -> OkxLossRecord | None:
        """Record a closed OKX trade (win or loss) or open floating loss into EvolutionHub."""
        if trade.strategy_id in {"PIPELINE_TEST", ""} or "PIPELINE_TEST" in (trade.exit_reason or ""):
            return None
        if trade.exit_reason in {"ENTRY_EXPIRED", "ENTRY_CANCELED"}:
            return None

        pnl = float(trade.realized_pnl or 0)
        exit_px = float(trade.exit_price or 0)
        rec = self._diagnose_okx_trade(trade, actual_pnl=pnl, exit_px=exit_px, is_open_floating=is_open_floating)
        if is_open_floating and not rec.is_loss:
            return None

        rec_dict = asdict(rec)
        all_trades = [x for x in self.load_okx_trades() if x.get("case_key") != rec.case_key]
        all_trades.insert(0, rec_dict)
        self._write_json_list(self.okx_trades_path, all_trades[:MAX_STORED_OKX_TRADES])

        if rec.is_loss:
            losses = [x for x in self.load_okx_losses() if x.get("case_key") != rec.case_key]
            losses.insert(0, rec_dict)
            self._write_json_list(self.okx_losses_path, losses[:MAX_STORED_OKX_LOSSES])
        return rec

    def collect_okx_losses_from_store(
        self,
        store: TraderStore | None = None,
        *,
        mode: str = "demo",
        live_positions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Scan TraderStore closed trades (wins & losses) + optional live losing positions into EvolutionHub."""
        st = store or TraderStore()
        closed = st.recent_closed_trades(mode, limit=500)
        collected_trades = 0
        scanned_closed = 0

        all_trades_map = {x.get("case_key"): x for x in self.load_okx_trades()}
        losses_map = {x.get("case_key"): x for x in self.load_okx_losses()}

        # Drop stale open floating snapshots for trades that are no longer open
        active = st.active_trades(mode)
        active_ids = {t.id for t in active}
        for m in (all_trades_map, losses_map):
            stale_keys = [
                k
                for k, v in m.items()
                if v.get("is_open_floating") and v.get("mode") == mode and v.get("trade_id") not in active_ids
            ]
            for k in stale_keys:
                del m[k]

        for trade in closed:
            if trade.strategy_id in {"PIPELINE_TEST", ""} or "PIPELINE_TEST" in (trade.exit_reason or ""):
                continue
            if trade.exit_reason in {"ENTRY_EXPIRED", "ENTRY_CANCELED"}:
                continue
            scanned_closed += 1
            rec = self._diagnose_okx_trade(
                trade,
                actual_pnl=float(trade.realized_pnl or 0),
                exit_px=float(trade.exit_price or 0),
                is_open_floating=False,
            )
            rec_dict = asdict(rec)
            all_trades_map[rec.case_key] = rec_dict
            collected_trades += 1
            if rec.is_loss:
                losses_map[rec.case_key] = rec_dict

        if live_positions:
            pos_lookup = {(p.get("instId"), p.get("side")): p for p in live_positions}
            for trade in active:
                if trade.status != "OPEN":
                    continue
                pos = pos_lookup.get((trade.inst_id, trade.side))
                if pos is None:
                    continue
                upl = float(pos.get("upl") or 0)
                if upl < 0:
                    rec = self._diagnose_okx_trade(
                        trade,
                        actual_pnl=upl,
                        exit_px=float(pos.get("markPx") or 0),
                        is_open_floating=True,
                    )
                    rec_dict = asdict(rec)
                    all_trades_map[rec.case_key] = rec_dict
                    losses_map[rec.case_key] = rec_dict
                    collected_trades += 1

        def _sort_key(x: dict[str, Any]) -> tuple[str, int]:
            return (str(x.get("closed_at_utc", "")), int(x.get("trade_id", 0)))

        merged_all = sorted(all_trades_map.values(), key=_sort_key, reverse=True)
        merged_losses = sorted(losses_map.values(), key=_sort_key, reverse=True)
        self._write_json_list(self.okx_trades_path, merged_all[:MAX_STORED_OKX_TRADES])
        self._write_json_list(self.okx_losses_path, merged_losses[:MAX_STORED_OKX_LOSSES])
        return {
            "mode": mode,
            "scanned_closed": scanned_closed,
            "collected_count": collected_trades,
            "total_okx_losses": len(merged_losses),
            "total_okx_trades": len([r for r in merged_all if not r.get("is_open_floating")]),
            "records": merged_losses,
            "all_records": merged_all,
        }

    @staticmethod
    def _analyze_smart_exit(
        batches: list[dict[str, Any]],
        okx_records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Source 3 analysis: evaluate Smart Exit vs Manual Exit across backtest & OKX."""
        bt_groups: dict[str, list[dict[str, Any]]] = {"smart": [], "manual": []}
        verdict_counts: dict[str, int] = defaultdict(int)
        notable_cases: list[dict[str, Any]] = []

        for b in batches:
            for c in b.get("cases", []):
                if c.get("final_decision") not in {"LONG", "SHORT"}:
                    continue
                is_smart = bool(c.get("enable_smart_exit", True))
                (bt_groups["smart"] if is_smart else bt_groups["manual"]).append(c)
                v = str(c.get("smart_exit_verdict") or ("NO_TRADE" if not is_smart else ""))
                if not v:
                    v = "MANUAL_EXIT" if not is_smart else ("SMART_TP_HIT" if c.get("exit_reason") == "TAKE_PROFIT" else "SMART_DIRECT_SL")
                verdict_counts[v] += 1
                if v in {"SMART_TOO_TIGHT", "SMART_GIVEBACK_LATE", "SMART_SAVED_PROFIT", "SMART_TP_HIT"} or not is_smart:
                    notable_cases.append(
                        {
                            "source": "回溯盲测",
                            "symbol": c.get("symbol"),
                            "exit_mode": c.get("exit_mode") or ("SMART_ADAPTIVE" if is_smart else "MANUAL"),
                            "exit_reason": c.get("exit_reason") or "",
                            "verdict": v,
                            "verdict_cn": SMART_EXIT_VERDICT_LABELS.get(v, v),
                            "net_r": round(float(c.get("net_r", 0.0) or 0.0), 3),
                            "mfe_r": round(float(c.get("trade_mfe_r", 0.0) or 0.0), 2),
                            "mfe_capture": round(float(c.get("mfe_capture_ratio", 0.0) or 0.0), 2),
                            "pnl_usdt": round(float(c.get("net_pnl_usdt", 0.0) or 0.0), 2),
                            "time": c.get("cut_time_utc") or "",
                        }
                    )

        def _summarize_bt(rows: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {
                    "trades": 0,
                    "win_rate": 0.0,
                    "avg_r": 0.0,
                    "avg_mfe_r": 0.0,
                    "avg_mfe_capture": 0.0,
                    "breakeven_triggers": 0,
                    "trailing_triggers": 0,
                    "pnl_usdt": 0.0,
                }
            wins = sum(1 for x in rows if float(x.get("net_r", 0.0) or 0.0) > 0)
            mfe_caps = [float(x.get("mfe_capture_ratio", 0.0) or 0.0) for x in rows if float(x.get("trade_mfe_r", 0.0) or 0.0) > 0.1]
            return {
                "trades": n,
                "win_rate": round(wins / n, 4),
                "avg_r": round(sum(float(x.get("net_r", 0.0) or 0.0) for x in rows) / n, 4),
                "avg_mfe_r": round(sum(float(x.get("trade_mfe_r", 0.0) or 0.0) for x in rows) / n, 3),
                "avg_mfe_capture": round(sum(mfe_caps) / len(mfe_caps), 3) if mfe_caps else 0.0,
                "breakeven_triggers": sum(1 for x in rows if x.get("breakeven_triggered")),
                "trailing_triggers": sum(1 for x in rows if x.get("trailing_triggered")),
                "pnl_usdt": round(sum(float(x.get("net_pnl_usdt", 0.0) or 0.0) for x in rows), 2),
            }

        okx_closed = [t for t in okx_records if not t.get("is_open_floating")]
        okx_groups: dict[str, list[dict[str, Any]]] = {"smart": [], "manual": []}
        for t in okx_closed:
            emode = str(t.get("exit_mode") or "SMART_ADAPTIVE")
            is_manual = emode.upper().startswith("MANUAL")
            (okx_groups["manual"] if is_manual else okx_groups["smart"]).append(t)
            v = str(t.get("smart_exit_verdict") or "")
            if v and v not in {"OPEN_FLOATING", "OPEN_FLOATING_LOSS"}:
                verdict_counts[v] += 1
            notable_cases.append(
                {
                    "source": f"欧易({t.get('mode', 'demo')})",
                    "symbol": t.get("inst_id"),
                    "exit_mode": emode,
                    "exit_reason": t.get("exit_reason") or "",
                    "verdict": v or "MANUAL_EXIT",
                    "verdict_cn": SMART_EXIT_VERDICT_LABELS.get(v, v or "-"),
                    "net_r": round(float(t.get("realized_r", 0.0) or 0.0), 3),
                    "mfe_r": round(float(t.get("peak_r", 0.0) or 0.0), 2),
                    "mfe_capture": round(
                        min(1.5, max(-1.0, float(t.get("realized_r", 0.0) or 0.0) / float(t.get("peak_r", 0.0) or 1.0))),
                        2,
                    )
                    if float(t.get("peak_r", 0.0) or 0.0) > 0.1
                    else 0.0,
                    "pnl_usdt": round(float(t.get("realized_pnl", 0.0) or 0.0), 2),
                    "time": t.get("closed_at_utc") or "",
                }
            )

        def _summarize_okx(rows: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {
                    "trades": 0,
                    "win_rate": 0.0,
                    "avg_r": 0.0,
                    "total_pnl_usdt": 0.0,
                    "breakeven_triggers": 0,
                    "trailing_exits": 0,
                    "tp_exits": 0,
                }
            wins = sum(1 for x in rows if float(x.get("realized_pnl", 0.0) or 0.0) >= 0)
            return {
                "trades": n,
                "win_rate": round(wins / n, 4),
                "avg_r": round(sum(float(x.get("realized_r", 0.0) or 0.0) for x in rows) / n, 4),
                "total_pnl_usdt": round(sum(float(x.get("realized_pnl", 0.0) or 0.0) for x in rows), 2),
                "breakeven_triggers": sum(1 for x in rows if x.get("breakeven_armed")),
                "trailing_exits": sum(1 for x in rows if "TRAILING_TP" in str(x.get("exit_reason", "")).upper()),
                "tp_exits": sum(1 for x in rows if "TAKE_PROFIT" in str(x.get("exit_reason", "")).upper()),
            }

        bt_smart = _summarize_bt(bt_groups["smart"])
        bt_manual = _summarize_bt(bt_groups["manual"])
        okx_smart = _summarize_okx(okx_groups["smart"])
        okx_manual = _summarize_okx(okx_groups["manual"])
        delta_r = (
            round(bt_smart["avg_r"] - bt_manual["avg_r"], 4)
            if bt_smart["trades"] > 0 and bt_manual["trades"] > 0
            else None
        )
        okx_delta_r = (
            round(okx_smart["avg_r"] - okx_manual["avg_r"], 4)
            if okx_smart["trades"] > 0 and okx_manual["trades"] > 0
            else None
        )

        # Prioritize actionable smart-exit verdicts & real/demo OKX records in table
        prio = {
            "SMART_GIVEBACK_LATE": 0,
            "SMART_TOO_TIGHT": 1,
            "SMART_SAVED_PROFIT": 2,
            "SMART_TP_HIT": 3,
            "MANUAL_EXIT": 4,
            "SMART_DIRECT_SL": 5,
        }
        notable_cases.sort(key=lambda x: (0 if "欧易" in str(x["source"]) else 1, prio.get(str(x["verdict"]), 9)))

        recs: list[str] = []
        tight_n = int(verdict_counts.get("SMART_TOO_TIGHT", 0))
        late_n = int(verdict_counts.get("SMART_GIVEBACK_LATE", 0))
        saved_n = int(verdict_counts.get("SMART_SAVED_PROFIT", 0))
        tp_n = int(verdict_counts.get("SMART_TP_HIT", 0))
        if saved_n + tp_n > 0:
            recs.append(f"智能止盈累计锁定/兑现收益 {saved_n + tp_n} 笔（保本追踪锁盈 {saved_n} 笔 / 自适应TP {tp_n} 笔）。")
        if late_n > 0:
            recs.append(f"出现 {late_n} 笔「锁盈偏迟导致浮盈回吐」案例，建议适度提前保本门槛或收紧 ATR 追踪距离。")
        if tight_n > 0:
            recs.append(f"出现 {tight_n} 笔「追踪/保本偏紧踏空后段」案例，建议在强趋势下适度放宽追踪 ATR 倍数或抬高触发 R。")
        if delta_r is not None:
            sign = "领先" if delta_r >= 0 else "落后"
            recs.append(
                f"回溯 A/B 对照：智能止盈 ({bt_smart['avg_r']:+.3f}R, {bt_smart['trades']}笔) "
                f"{sign} 手动止盈止损 ({bt_manual['avg_r']:+.3f}R, {bt_manual['trades']}笔) {abs(delta_r):.3f}R。"
            )
        if not recs:
            recs.append("暂无足够智能止盈对比样本，可在历史回测分别以「智能自适应」与「手动固定止盈止损」跑对照批次，或采集欧易实盘/模拟盘记录。")

        return {
            "backtest_smart": bt_smart,
            "backtest_manual": bt_manual,
            "backtest_delta_r": delta_r,
            "okx_smart": okx_smart,
            "okx_manual": okx_manual,
            "okx_delta_r": okx_delta_r,
            "verdict_counts": dict(verdict_counts),
            "smart_exit_cases": notable_cases[:30],
            "smart_exit_recommendations": recs,
        }

    @staticmethod
    def _analyze_smart_leverage(
        batches: list[dict[str, Any]],
        okx_records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Source 4 analysis: evaluate Smart Dynamic Leverage vs Fixed Leverage across backtest & OKX."""
        bt_groups: dict[str, list[dict[str, Any]]] = {"dynamic": [], "fixed": []}
        verdict_counts: dict[str, int] = defaultdict(int)
        notable_cases: list[dict[str, Any]] = []

        for b in batches:
            b_mode = normalize_leverage_mode(b.get("leverage_mode"))
            b_max = int(b.get("max_leverage") or 3)
            for c in b.get("cases", []):
                if c.get("final_decision") not in {"LONG", "SHORT"}:
                    continue
                lmode = normalize_leverage_mode(c.get("leverage_mode") or b_mode)
                max_l = max(1, int(c.get("max_leverage") or b_max))
                used_l = max(1, int(c.get("used_leverage") or max_l))
                liq_hit = bool(c.get("liq_triggered", False))
                v = str(c.get("leverage_verdict") or "")
                if not v or v == "NO_TRADE":
                    v = "LEV_FIXED_LIQ_RISK" if (lmode == "fixed" and liq_hit) else (
                        "LEV_FIXED_SAFE" if lmode == "fixed" else (
                            "LEV_OVER_LEVERAGED" if liq_hit else (
                                "LEV_EFFICIENT_WIN" if float(c.get("net_r", 0.0) or 0.0) > 0 else "LEV_CONTROLLED_LOSS"
                            )
                        )
                    )
                verdict_counts[v] += 1
                row_copy = dict(c)
                row_copy["_used_l"] = used_l
                row_copy["_max_l"] = max_l
                row_copy["_liq"] = liq_hit
                row_copy["_verdict"] = v
                bt_groups[lmode].append(row_copy)
                notable_cases.append(
                    {
                        "source": "回溯盲测",
                        "symbol": c.get("symbol"),
                        "leverage_mode": lmode,
                        "max_leverage": max_l,
                        "used_leverage": used_l,
                        "verdict": v,
                        "verdict_cn": SMART_LEVERAGE_VERDICT_LABELS.get(v, v),
                        "mae_r": round(float(c.get("trade_mae_r", 0.0) or 0.0), 2),
                        "net_r": round(float(c.get("net_r", 0.0) or 0.0), 3),
                        "pnl_usdt": round(float(c.get("net_pnl_usdt", 0.0) or 0.0), 2),
                        "reason": str(c.get("leverage_reason_cn") or c.get("cut_time_utc") or ""),
                    }
                )

        def _sum_bt_lev(rows: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {
                    "trades": 0,
                    "win_rate": 0.0,
                    "avg_r": 0.0,
                    "avg_used_leverage": 0.0,
                    "avg_max_leverage": 0.0,
                    "liq_count": 0,
                    "avoided_liq_count": 0,
                    "pnl_usdt": 0.0,
                }
            wins = sum(1 for x in rows if float(x.get("net_r", 0.0) or 0.0) > 0)
            return {
                "trades": n,
                "win_rate": round(wins / n, 4),
                "avg_r": round(sum(float(x.get("net_r", 0.0) or 0.0) for x in rows) / n, 4),
                "avg_used_leverage": round(sum(float(x["_used_l"]) for x in rows) / n, 2),
                "avg_max_leverage": round(sum(float(x["_max_l"]) for x in rows) / n, 2),
                "liq_count": sum(1 for x in rows if x["_liq"]),
                "avoided_liq_count": sum(1 for x in rows if x["_verdict"] == "LEV_AVOIDED_LIQ"),
                "pnl_usdt": round(sum(float(x.get("net_pnl_usdt", 0.0) or 0.0) for x in rows), 2),
            }

        okx_closed = [t for t in okx_records if not t.get("is_open_floating")]
        okx_groups: dict[str, list[dict[str, Any]]] = {"dynamic": [], "fixed": []}
        for t in okx_closed:
            lmode = normalize_leverage_mode(t.get("leverage_mode"))
            used_l = max(1, int(t.get("used_leverage") or 3))
            max_l = max(used_l, int(t.get("max_leverage") or used_l))
            v = str(t.get("leverage_verdict") or ("LEV_FIXED_SAFE" if lmode == "fixed" else "LEV_CONTROLLED_LOSS"))
            verdict_counts[v] += 1
            t_copy = dict(t)
            t_copy["_used_l"] = used_l
            t_copy["_max_l"] = max_l
            okx_groups[lmode].append(t_copy)
            notable_cases.append(
                {
                    "source": f"欧易({t.get('mode', 'demo')})",
                    "symbol": t.get("inst_id"),
                    "leverage_mode": lmode,
                    "max_leverage": max_l,
                    "used_leverage": used_l,
                    "verdict": v,
                    "verdict_cn": SMART_LEVERAGE_VERDICT_LABELS.get(v, v),
                    "mae_r": round(min(0.0, float(t.get("realized_r", 0.0) or 0.0)), 2),
                    "net_r": round(float(t.get("realized_r", 0.0) or 0.0), 3),
                    "pnl_usdt": round(float(t.get("realized_pnl", 0.0) or 0.0), 2),
                    "reason": str(t.get("closed_at_utc") or ""),
                }
            )

        def _sum_okx_lev(rows: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {
                    "trades": 0,
                    "win_rate": 0.0,
                    "avg_r": 0.0,
                    "avg_used_leverage": 0.0,
                    "total_pnl_usdt": 0.0,
                }
            wins = sum(1 for x in rows if float(x.get("realized_pnl", 0.0) or 0.0) >= 0)
            return {
                "trades": n,
                "win_rate": round(wins / n, 4),
                "avg_r": round(sum(float(x.get("realized_r", 0.0) or 0.0) for x in rows) / n, 4),
                "avg_used_leverage": round(sum(float(x["_used_l"]) for x in rows) / n, 2),
                "total_pnl_usdt": round(sum(float(x.get("realized_pnl", 0.0) or 0.0) for x in rows), 2),
            }

        bt_dyn = _sum_bt_lev(bt_groups["dynamic"])
        bt_fix = _sum_bt_lev(bt_groups["fixed"])
        okx_dyn = _sum_okx_lev(okx_groups["dynamic"])
        okx_fix = _sum_okx_lev(okx_groups["fixed"])

        prio = {
            "LEV_OVER_LEVERAGED": 0,
            "LEV_FIXED_LIQ_RISK": 1,
            "LEV_AVOIDED_LIQ": 2,
            "LEV_TOO_CONSERVATIVE": 3,
            "LEV_EFFICIENT_WIN": 4,
            "LEV_FIXED_SAFE": 5,
            "LEV_CONTROLLED_LOSS": 6,
        }
        notable_cases.sort(key=lambda x: (0 if "欧易" in str(x["source"]) else 1, prio.get(str(x["verdict"]), 9)))

        recs: list[str] = []
        avoid_n = int(verdict_counts.get("LEV_AVOIDED_LIQ", 0))
        over_n = int(verdict_counts.get("LEV_OVER_LEVERAGED", 0))
        cons_n = int(verdict_counts.get("LEV_TOO_CONSERVATIVE", 0))
        fix_liq_n = int(verdict_counts.get("LEV_FIXED_LIQ_RISK", 0))
        if avoid_n > 0:
            recs.append(f"智能动态杠杆累计在 {avoid_n} 笔交易中主动降杠杆成功避开强平风险。")
        if over_n > 0:
            recs.append(f"出现 {over_n} 笔动态杠杆偏高/濒临爆仓案例，升级新一代时将自动下调动态杠杆系数并加大强平安全缓冲。")
        if cons_n >= 2:
            recs.append(f"出现 {cons_n} 笔低回撤盈利单动态杠杆偏保守案例，升级新一代时可适度上调动态杠杆效率系数。")
        if fix_liq_n > 0:
            recs.append(f"固定杠杆对照样本中有 {fix_liq_n} 笔触发/濒临强平，高倍合约建议优先使用「智能动态杠杆」。")
        if not recs:
            recs.append("暂无足够杠杆对照样本，可在历史回测分别以「智能动态杠杆」和「固定杠杆」跑同一种子批次，或采集欧易交易记录。")

        return {
            "backtest_dynamic": bt_dyn,
            "backtest_fixed": bt_fix,
            "okx_dynamic": okx_dyn,
            "okx_fixed": okx_fix,
            "verdict_counts": dict(verdict_counts),
            "smart_leverage_cases": notable_cases[:30],
            "smart_leverage_recommendations": recs,
        }

    def get_converged_diagnosis(
        self,
        *,
        workspace_only: bool = False,
        eligible_only: bool = False,
        exclude_batch_ids: set[str] | None = None,
        exclude_okx_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Aggregate Source1(Backtest) + Source2(OKX trades) + Source3(Smart Exit) + Source4(Smart Leverage).

        When ``workspace_only=True``, filters out batches and OKX records already moved out of
        the active workspace via ``clear_upgraded_workspace()`` (retained permanently in archive history).
        When ``eligible_only=True``, excludes experimental/contaminated batches with ``evolution_eligible=False``.
        """
        raw_batches = self.load_batches()
        excluded_exp = sum(1 for b in raw_batches if not b.get("evolution_eligible", True))
        batches = [b for b in raw_batches if b.get("evolution_eligible", True)] if eligible_only else raw_batches

        okx_map = {x.get("case_key"): x for x in self.load_okx_losses()}
        for x in self.load_okx_trades():
            okx_map[x.get("case_key")] = x
        okx_records = list(okx_map.values())
        if workspace_only:
            ws_state = self.load_workspace_state()
            cleared_b = set(ws_state["cleared_batch_ids"])
            cleared_o = set(ws_state["cleared_okx_keys"])
            if cleared_b:
                batches = [b for b in batches if str(b.get("batch_id") or "") not in cleared_b]
            if cleared_o:
                okx_records = [r for r in okx_records if str(r.get("case_key") or "") not in cleared_o]
        if exclude_batch_ids:
            batches = [b for b in batches if str(b.get("batch_id") or "") not in exclude_batch_ids]
        if exclude_okx_keys:
            okx_records = [r for r in okx_records if str(r.get("case_key") or "") not in exclude_okx_keys]
        okx_losses = [r for r in okx_records if r.get("is_loss", True)]
        okx_closed = [r for r in okx_records if not r.get("is_open_floating")]

        module_counts: dict[str, int] = defaultdict(int)
        module_weighted: dict[str, float] = defaultdict(float)
        strat_acc: dict[str, dict[str, Any]] = {}

        def _ensure_strat(sid: str) -> dict[str, Any]:
            if sid not in strat_acc:
                strat_acc[sid] = {
                    "strategy_id": sid,
                    "trades": 0,
                    "wins": 0,
                    "weighted_trades": 0.0,
                    "weighted_r_sum": 0.0,
                    "raw_r_sum": 0.0,
                    "mainstream_trades": 0,
                    "mainstream_r_sum": 0.0,
                    "okx_loss_count": 0,
                }
            return strat_acc[sid]

        total_cases = 0
        traded_cases = 0
        wins = 0
        r_vals: list[float] = []
        mainstream_r_vals: list[float] = []
        worst_cases: list[dict[str, Any]] = []
        mode_acc: dict[str, dict[str, Any]] = {}

        for b in batches:
            bm_id = normalize_trading_mode(
                b.get("trading_mode") or (b.get("summary") or {}).get("trading_mode"),
                allow_auto=False,
            )
            bm_lbl = str(b.get("trading_mode_label") or get_trading_mode(bm_id).short_label)
            bm = mode_acc.setdefault(bm_id, {"label": bm_lbl, "batches": 0, "cases": 0, "traded": 0, "r_vals": []})
            bm["batches"] += 1
            for c in b.get("cases", []):
                total_cases += 1
                bm["cases"] += 1
                w = float(c.get("evolution_weight", 1.0) or 1.0)
                mod = str(c.get("upgrade_module") or "MATCHED")
                module_counts[mod] += 1
                module_weighted[mod] += w

                dec = c.get("final_decision", "NO_TRADE")
                if dec in {"LONG", "SHORT"}:
                    traded_cases += 1
                    bm["traded"] += 1
                    net_r = float(c.get("net_r", 0.0) or 0.0)
                    r_vals.append(net_r)
                    bm["r_vals"].append(net_r)
                    if net_r > 0:
                        wins += 1
                    if c.get("tier") == "TIER1_MAINSTREAM":
                        mainstream_r_vals.append(net_r)

                    sid = str(c.get("lead_strategy_id") or "")
                    if sid:
                        st = _ensure_strat(sid)
                        st["trades"] += 1
                        st["wins"] += 1 if net_r > 0 else 0
                        st["weighted_trades"] += w
                        st["weighted_r_sum"] += w * net_r
                        st["raw_r_sum"] += net_r
                        if c.get("tier") == "TIER1_MAINSTREAM":
                            st["mainstream_trades"] += 1
                            st["mainstream_r_sum"] += net_r

                if mod != "MATCHED":
                    worst_cases.append(
                        {
                            "source": "回溯盲测",
                            "symbol": c.get("symbol"),
                            "tier": c.get("tier"),
                            "time": c.get("cut_time_utc"),
                            "strategy": c.get("lead_strategy_id") or "-",
                            "exit_mode": c.get("exit_mode") or "SMART_ADAPTIVE",
                            "net_r": float(c.get("net_r", 0.0) or 0.0),
                            "mfe_r": float(c.get("trade_mfe_r", 0.0) or 0.0),
                            "module": mod,
                            "diagnosis_cn": c.get("diagnosis_cn", ""),
                        }
                    )

        # Incorporate OKX real/demo closed & floating records with 1.25x realism weight
        okx_win_count = 0
        okx_pnl_sum = 0.0
        for rec in okx_records:
            is_loss = bool(rec.get("is_loss", True))
            is_floating = bool(rec.get("is_open_floating", False))
            pnl = float(rec.get("realized_pnl", 0.0) or 0.0)
            if not is_floating:
                okx_pnl_sum += pnl
                if pnl >= 0:
                    okx_win_count += 1

            w = float(rec.get("evolution_weight", 1.0) or 1.0) * 1.25
            mod = str(rec.get("upgrade_module") or ("STRATEGY_LOGIC" if is_loss else "MATCHED"))
            module_counts[mod] += 1
            module_weighted[mod] += w

            sid = str(rec.get("strategy_id") or "")
            realized_r = float(rec.get("realized_r", -1.0 if is_loss else 1.0) or 0.0)
            if sid and sid not in {"PIPELINE_TEST", "ADAPTIVE_V2_5M", "MANUAL_SMART_EXIT"}:
                st = _ensure_strat(sid)
                st["trades"] += 1
                if pnl >= 0:
                    st["wins"] += 1
                st["weighted_trades"] += w
                st["weighted_r_sum"] += w * realized_r
                st["raw_r_sum"] += realized_r
                if is_loss:
                    st["okx_loss_count"] += 1
                if rec.get("tier") == "TIER1_MAINSTREAM":
                    st["mainstream_trades"] += 1
                    st["mainstream_r_sum"] += realized_r

            if is_loss:
                worst_cases.append(
                    {
                        "source": f"欧易({rec.get('mode', 'demo')})",
                        "symbol": rec.get("inst_id"),
                        "tier": rec.get("tier"),
                        "time": rec.get("closed_at_utc"),
                        "strategy": sid or "-",
                        "exit_mode": rec.get("exit_mode") or "SMART_ADAPTIVE",
                        "net_r": realized_r,
                        "mfe_r": float(rec.get("peak_r", 0.0) or 0.0),
                        "module": mod,
                        "diagnosis_cn": rec.get("diagnosis_cn", ""),
                    }
                )

        strategy_stats: dict[str, dict[str, Any]] = {}
        for sid, st in strat_acc.items():
            n = max(1, st["trades"])
            wn = max(1e-6, st["weighted_trades"])
            mn = st["mainstream_trades"]
            strategy_stats[sid] = {
                "strategy_id": sid,
                "trades": st["trades"],
                "win_rate": round(st["wins"] / n, 4),
                "avg_r": round(st["raw_r_sum"] / n, 4),
                "weighted_trades": round(st["weighted_trades"], 2),
                "weighted_avg_r": round(st["weighted_r_sum"] / wn, 4),
                "mainstream_trades": mn,
                "mainstream_avg_r": round(st["mainstream_r_sum"] / mn, 4) if mn > 0 else 0.0,
                "okx_loss_count": st["okx_loss_count"],
            }

        issue_keys = ("DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD")
        total_issue_w = max(1e-6, sum(module_weighted[k] for k in issue_keys))
        module_breakdown: dict[str, dict[str, Any]] = {}
        for k in ("MATCHED", *issue_keys):
            module_breakdown[k] = {
                "label": MODULE_LABELS_CN[k],
                "count": int(module_counts[k]),
                "weighted_score": round(module_weighted[k], 2),
                "issue_share_pct": round((module_weighted[k] / total_issue_w) * 100.0, 1) if k in issue_keys else 0.0,
            }

        smart_exit_analysis = self._analyze_smart_exit(batches, okx_records)
        smart_leverage_analysis = self._analyze_smart_leverage(batches, okx_records)
        forecast_analysis = self._analyze_forecast(batches)
        worst_cases.sort(key=lambda x: (0 if "欧易" in str(x["source"]) else 1, x["net_r"]))
        sorted_strats = sorted(strategy_stats.values(), key=lambda s: s["weighted_avg_r"], reverse=True)
        suggestions = self._build_suggestions(
            module_breakdown,
            sorted_strats,
            len(okx_losses),
            len(okx_closed),
            smart_exit_analysis,
            smart_leverage_analysis,
        )

        sample_fp, batch_ids = self._compute_sample_fingerprint(batches, okx_records)
        okx_case_keys = sorted(str(r.get("case_key") or "") for r in okx_closed if r.get("case_key"))
        mode_breakdown = {
            mid: {
                "label": bm["label"],
                "batches": int(bm["batches"]),
                "cases": int(bm["cases"]),
                "traded": int(bm["traded"]),
                "avg_r": round(sum(bm["r_vals"]) / len(bm["r_vals"]), 4) if bm["r_vals"] else 0.0,
            }
            for mid, bm in mode_acc.items()
        }
        return {
            "total_batches": len(batches),
            "excluded_experimental_batches": excluded_exp,
            "mode_breakdown": mode_breakdown,
            "batch_ids": batch_ids,
            "okx_case_keys": okx_case_keys,
            "sample_fingerprint": sample_fp,
            "total_backtest_cases": total_cases,
            "traded_backtest_cases": traded_cases,
            "backtest_win_rate": round(wins / traded_cases, 4) if traded_cases else 0.0,
            "backtest_avg_r": round(sum(r_vals) / len(r_vals), 4) if r_vals else 0.0,
            "mainstream_avg_r": round(sum(mainstream_r_vals) / len(mainstream_r_vals), 4) if mainstream_r_vals else 0.0,
            "total_okx_losses": len(okx_losses),
            "total_okx_trades": len(okx_closed),
            "okx_win_rate": round(okx_win_count / len(okx_closed), 4) if okx_closed else 0.0,
            "okx_total_pnl_usdt": round(okx_pnl_sum, 2),
            "module_breakdown": module_breakdown,
            "smart_exit_analysis": smart_exit_analysis,
            "smart_leverage_analysis": smart_leverage_analysis,
            "forecast_analysis": forecast_analysis,
            "strategy_stats": strategy_stats,
            "sorted_strategies": sorted_strats,
            "top_issue_cases": worst_cases[:25],
            "suggestions": suggestions,
        }

    @staticmethod
    def _compute_sample_fingerprint(
        batches: list[dict[str, Any]],
        okx_records: list[dict[str, Any]],
    ) -> tuple[str, list[str]]:
        """Deterministic digest over all stored backtest batches + OKX records to block duplicate upgrades."""
        batch_ids = sorted(str(b.get("batch_id") or "") for b in batches if b.get("batch_id"))
        batch_sig = [
            f"{b.get('batch_id')}:{len(b.get('cases', []))}"
            for b in sorted(batches, key=lambda x: str(x.get("batch_id") or ""))
        ]
        okx_sig = sorted(
            f"{r.get('case_key')}:{r.get('realized_pnl')}:{r.get('exit_reason')}:{r.get('exit_mode')}"
            for r in okx_records
            if not r.get("is_open_floating")
        )
        raw = "|".join(batch_sig) + "||" + "|".join(okx_sig)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return digest, batch_ids

    def check_upgrade_readiness(
        self,
        *,
        parent_gen_id: str | None = None,
        manager: GenerationManager | None = None,
        min_new_samples: int = 1,
    ) -> dict[str, Any]:
        """Check whether enough genuinely NEW samples exist since the parent generation was created."""
        mgr = manager or GenerationManager()
        parent = mgr.get_generation(parent_gen_id)
        diag = self.get_converged_diagnosis(eligible_only=True)
        excluded_exp = int(diag.get("excluded_experimental_batches", 0) or 0)
        cur_bt_cases = int(diag["total_backtest_cases"])
        cur_bt_batches = int(diag["total_batches"])
        cur_okx_trades = int(diag["total_okx_trades"])
        cur_okx_losses = int(diag["total_okx_losses"])
        cur_fp = str(diag["sample_fingerprint"])
        cur_batch_ids = set(diag.get("batch_ids") or [])

        if cur_bt_cases == 0 and cur_okx_trades == 0 and cur_okx_losses == 0:
            exp_note = (
                f"（另有 {excluded_exp} 批实验对照/短窗口批次已自动隔离，不计入升级）" if excluded_exp > 0 else ""
            )
            return {
                "can_evolve": False,
                "reason_code": "NO_DATA",
                "active_gen_id": parent.gen_id,
                "active_gen_number": parent.number,
                "next_gen_number": max(g.number for g in mgr.list_generations()) + 1,
                "new_backtest_batches": 0,
                "new_backtest_cases": 0,
                "new_okx_trades": 0,
                "new_okx_losses": 0,
                "excluded_experimental_batches": excluded_exp,
                "total_new_samples": 0,
                "sample_fingerprint": cur_fp,
                "message_cn": f"暂无可升级有效样本：请先运行至少 1 批标准短线随机盲测或积累欧易平仓记录。{exp_note}",
            }

        prev = parent.source_summary or {}
        is_evolved_parent = parent.number >= 3 or bool(prev.get("sample_fingerprint"))
        prev_fp = str(prev.get("sample_fingerprint") or "")
        prev_bt_cases = int(prev.get("backtest_cases", 0) or 0) if is_evolved_parent else 0
        prev_okx_losses = int(prev.get("okx_losses", 0) or 0) if is_evolved_parent else 0
        # Legacy Gen-3 records saved backtest_cases & okx_losses but not okx_trades
        prev_okx_trades = (
            int(prev.get("okx_trades"))
            if (is_evolved_parent and prev.get("okx_trades") is not None)
            else (cur_okx_trades if (is_evolved_parent and prev_okx_losses == cur_okx_losses) else 0)
        )
        prev_batch_ids = set(prev.get("batch_ids") or []) if is_evolved_parent else set()

        new_bt_batches = len(cur_batch_ids - prev_batch_ids) if prev_batch_ids else max(0, cur_bt_batches - int(prev.get("backtest_batches", 0) or 0))
        new_bt_cases = max(0, cur_bt_cases - prev_bt_cases)
        new_okx_trades = max(0, cur_okx_trades - prev_okx_trades)
        new_okx_losses = max(0, cur_okx_losses - prev_okx_losses)
        total_new = new_bt_cases + new_okx_trades
        next_num = max(g.number for g in mgr.list_generations()) + 1

        if is_evolved_parent:
            same_fp = bool(prev_fp) and cur_fp == prev_fp
            legacy_same = (not prev_fp) and (cur_bt_cases == prev_bt_cases and cur_okx_losses == prev_okx_losses and cur_okx_trades == prev_okx_trades)
            if same_fp or legacy_same or (new_bt_batches == 0 and total_new == 0 and new_okx_losses == 0):
                return {
                    "can_evolve": False,
                    "reason_code": "NO_NEW_DATA",
                    "active_gen_id": parent.gen_id,
                    "active_gen_number": parent.number,
                    "next_gen_number": next_num,
                    "new_backtest_batches": 0,
                    "new_backtest_cases": 0,
                    "new_okx_trades": 0,
                    "new_okx_losses": 0,
                    "total_new_samples": 0,
                    "sample_fingerprint": cur_fp,
                    "message_cn": (
                        f"防重复升级保护：当前数据与 {parent.display_title()} 升级时完全一致"
                        f"（新增 0 例盲测 / 0 笔欧易平仓）。请先运行新的随机盲测批次或积累新的欧易成交后再升级到 Gen-{next_num}！"
                    ),
                }

        if total_new < min_new_samples and new_bt_batches == 0 and new_okx_losses == 0:
            return {
                "can_evolve": False,
                "reason_code": "INSUFFICIENT_NEW_DATA",
                "active_gen_id": parent.gen_id,
                "active_gen_number": parent.number,
                "next_gen_number": next_num,
                "new_backtest_batches": new_bt_batches,
                "new_backtest_cases": new_bt_cases,
                "new_okx_trades": new_okx_trades,
                "new_okx_losses": new_okx_losses,
                "total_new_samples": total_new,
                "sample_fingerprint": cur_fp,
                "message_cn": f"新增有效样本不足（当前新增 {total_new} 条，至少需 {min_new_samples} 条新样本）。",
            }

        return {
            "can_evolve": True,
            "reason_code": "READY",
            "active_gen_id": parent.gen_id,
            "active_gen_number": parent.number,
            "next_gen_number": next_num,
            "new_backtest_batches": new_bt_batches,
            "new_backtest_cases": new_bt_cases,
            "new_okx_trades": new_okx_trades,
            "new_okx_losses": new_okx_losses,
            "total_new_samples": total_new,
            "sample_fingerprint": cur_fp,
            "message_cn": f"检测到新增样本（+{new_bt_cases} 例盲测 / +{new_okx_trades} 笔欧易平仓），可升级至 Gen-{next_num}。",
        }

    @staticmethod
    def _analyze_forecast(batches: list[dict[str, Any]]) -> dict[str, Any]:
        """Evaluate behavior forecast direction accuracy & amplitude bias from blind backtest cases."""
        total = 0
        total_ok = 0
        dir_n = 0
        dir_ok = 0
        pred_abs: list[float] = []
        act_abs: list[float] = []
        for b in batches:
            for c in b.get("cases", []):
                total += 1
                p_dir = str(c.get("predicted_direction") or "")
                p_chg = float(c.get("predicted_change_pct", 0.0) or 0.0)
                a_chg = float(c.get("actual_change_pct", 0.0) or 0.0)
                if "direction_correct" in c:
                    is_ok = bool(c.get("direction_correct"))
                else:
                    if "偏多" in p_dir:
                        is_ok = a_chg > 0
                    elif "偏空" in p_dir:
                        is_ok = a_chg < 0
                    else:
                        is_ok = abs(a_chg) <= 1.2
                if is_ok:
                    total_ok += 1
                if "偏多" in p_dir or "偏空" in p_dir:
                    dir_n += 1
                    if is_ok:
                        dir_ok += 1
                    if abs(p_chg) > 0.05:
                        pred_abs.append(abs(p_chg))
                        act_abs.append(abs(a_chg))
        avg_pred = sum(pred_abs) / len(pred_abs) if pred_abs else 0.0
        avg_act = sum(act_abs) / len(act_abs) if act_abs else 0.0
        amp_ratio = round(avg_act / avg_pred, 3) if avg_pred > 0.05 else 1.0
        return {
            "total_cases": total,
            "direction_accuracy": round(total_ok / total, 4) if total else 0.0,
            "directional_cases": dir_n,
            "directional_accuracy": round(dir_ok / dir_n, 4) if dir_n else 0.0,
            "avg_pred_abs_pct": round(avg_pred, 2),
            "avg_actual_abs_pct": round(avg_act, 2),
            "amplitude_ratio": amp_ratio,
        }

    @staticmethod
    def _build_suggestions(
        mods: dict[str, dict[str, Any]],
        sorted_strats: list[dict[str, Any]],
        okx_loss_n: int,
        okx_total_n: int = 0,
        smart_exit_analysis: dict[str, Any] | None = None,
        smart_leverage_analysis: dict[str, Any] | None = None,
    ) -> list[str]:
        tips: list[str] = []
        ranked_mods = sorted(
            [(k, mods[k]) for k in ("DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD")],
            key=lambda kv: kv[1]["weighted_score"],
            reverse=True,
        )
        top_mod_k, top_mod_v = ranked_mods[0]
        if top_mod_v["count"] > 0:
            tips.append(
                f"首要优化方向：{top_mod_v['label']}（占比 {top_mod_v['issue_share_pct']:.1f}%，累计 {top_mod_v['count']} 例）"
            )
        if mods["EXIT_AND_TRAIL"]["issue_share_pct"] >= 20.0:
            tips.append("多笔单子曾冲出可观浮盈后回吐亏损，建议下调移动保本触发门槛(+0.8R→+0.72R)并收紧ATR追踪止盈。")
        if mods["DYNAMIC_SELECTOR"]["issue_share_pct"] >= 22.0:
            tips.append("行情切换后旧策略滞后产生反向/停滞单，建议缩短重扫周期并提升近期滚动实证权重。")
        if mods["SELECTOR_THRESHOLD"]["issue_share_pct"] >= 25.0:
            tips.append("部分单边大行情被门槛过滤错过，建议适度下调择策综合分准入门槛(-2分)。")

        losers = [s for s in sorted_strats if s["trades"] >= 2 and s["weighted_avg_r"] < -0.15]
        winners = [s for s in sorted_strats if s["trades"] >= 2 and s["weighted_avg_r"] > 0.15]
        if winners:
            tips.append("高贡献策略(可提权): " + ", ".join(f"{s['strategy_id']}({s['weighted_avg_r']:+.2f}R)" for s in winners[:4]))
        if losers:
            tips.append("拖累策略(应降权/淘汰): " + ", ".join(f"{s['strategy_id']}({s['weighted_avg_r']:+.2f}R)" for s in losers[-4:]))
        if okx_total_n > 0 or okx_loss_n > 0:
            tips.append(
                f"已汇合 {okx_total_n} 笔欧易已平仓实盘/模拟盘结果（含 {okx_loss_n} 笔亏损案例，真实加权系数 1.25x，主力主流币优先）。"
            )
        if smart_exit_analysis:
            for rec in smart_exit_analysis.get("smart_exit_recommendations", [])[:2]:
                tips.append(f"[智能止盈] {rec}")
        if smart_leverage_analysis:
            for rec in smart_leverage_analysis.get("smart_leverage_recommendations", [])[:2]:
                tips.append(f"[智能杠杆] {rec}")
        if not tips:
            tips.append("暂未积累足够差异样本，请先运行一批随机盲测或采集欧易实盘/模拟盘交易记录。")
        return tips

    def _build_history_entry(
        self,
        spec: QuantGenerationSpec,
        diag: dict[str, Any],
        *,
        prev_entries: list[dict[str, Any]],
        archived_at_utc: str = "",
    ) -> dict[str, Any]:
        ts_utc = archived_at_utc.strip() or spec.created_at.strip() or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        ts_local = _utc_str_to_local(ts_utc)

        prev_batch_ids: set[str] = set()
        prev_okx_keys: set[str] = set()
        for prev in prev_entries:
            for bid in prev.get("new_batch_ids") or prev.get("batch_ids") or []:
                if bid:
                    prev_batch_ids.add(str(bid))
            for okx_k in prev.get("new_okx_case_keys") or prev.get("okx_case_keys") or []:
                if okx_k:
                    prev_okx_keys.add(str(okx_k))

        all_batches = self.load_batches()
        batch_case_counts = {str(b.get("batch_id") or ""): len(b.get("cases", [])) for b in all_batches if b.get("batch_id")}
        cur_batch_ids = [str(bid) for bid in (diag.get("batch_ids") or []) if bid]
        new_batch_ids = sorted(bid for bid in cur_batch_ids if bid not in prev_batch_ids)
        new_bt_cases = sum(batch_case_counts.get(bid, 0) for bid in new_batch_ids)

        okx_map = {str(x.get("case_key")): x for x in self.load_okx_losses() if x.get("case_key")}
        for x in self.load_okx_trades():
            if x.get("case_key"):
                okx_map[str(x.get("case_key"))] = x
        cur_okx_keys = [str(k) for k in (diag.get("okx_case_keys") or []) if k]
        new_okx_keys = sorted(k for k in cur_okx_keys if k not in prev_okx_keys)
        new_okx_losses = sum(1 for k in new_okx_keys if okx_map.get(k, {}).get("is_loss", True))

        se = diag.get("smart_exit_analysis") or {}
        vc = se.get("verdict_counts") or {}
        sl = diag.get("smart_leverage_analysis") or {}
        lv = sl.get("verdict_counts") or {}
        bt_ld = sl.get("backtest_dynamic") or {}
        okx_ld = sl.get("okx_dynamic") or {}
        ss = spec.source_summary or {}

        adj_summary = spec.notes
        if "调整:" in adj_summary:
            adj_summary = adj_summary.split("调整:", 1)[1].strip()
        elif "调整：" in adj_summary:
            adj_summary = adj_summary.split("调整：", 1)[1].strip()

        uid = f"hist_{spec.gen_id}_{datetime.now(UTC):%Y%m%d%H%M%S}_{len(prev_entries) + 1}"
        return {
            "history_id": uid,
            "archived_at_utc": ts_utc,
            "archived_at_local": ts_local,
            "parent_gen_id": spec.parent_gen_id,
            "new_gen_id": spec.gen_id,
            "new_gen_number": int(spec.number),
            "new_gen_label": spec.display_title(),
            "notes": spec.notes,
            "adjustment_summary": adj_summary,
            "sample_fingerprint": str(diag.get("sample_fingerprint") or ss.get("sample_fingerprint") or ""),
            "batch_ids": cur_batch_ids,
            "new_batch_ids": new_batch_ids,
            "okx_case_keys": cur_okx_keys,
            "new_okx_case_keys": new_okx_keys,
            "new_backtest_batches": len(new_batch_ids),
            "new_backtest_cases": int(new_bt_cases),
            "new_okx_trades": len(new_okx_keys),
            "new_okx_losses": int(new_okx_losses),
            "total_backtest_batches": int(diag.get("total_batches", 0)),
            "total_backtest_cases": int(diag.get("total_backtest_cases", 0)),
            "traded_backtest_cases": int(diag.get("traded_backtest_cases", 0)),
            "total_okx_trades": int(diag.get("total_okx_trades", 0)),
            "total_okx_losses": int(diag.get("total_okx_losses", 0)),
            "backtest_win_rate": float(diag.get("backtest_win_rate", 0.0)),
            "backtest_avg_r": float(diag.get("backtest_avg_r", 0.0)),
            "mainstream_avg_r": float(diag.get("mainstream_avg_r", 0.0)),
            "okx_win_rate": float(diag.get("okx_win_rate", 0.0)),
            "okx_total_pnl_usdt": float(diag.get("okx_total_pnl_usdt", 0.0)),
            "smart_exit_saved": int(vc.get("SMART_SAVED_PROFIT", 0) or 0) + int(vc.get("SMART_TP_HIT", 0) or 0),
            "smart_exit_tight": int(vc.get("SMART_TOO_TIGHT", 0) or 0),
            "smart_exit_late": int(vc.get("SMART_GIVEBACK_LATE", 0) or 0),
            "smart_lev_dynamic_trades": int(bt_ld.get("trades", 0) or 0) + int(okx_ld.get("trades", 0) or 0),
            "smart_lev_avoided_liq": int(lv.get("LEV_AVOIDED_LIQ", 0) or 0),
            "smart_lev_over_liq": int(lv.get("LEV_OVER_LEVERAGED", 0) or 0),
            "boosted": list(ss.get("boosted") or []),
            "attenuated": list(ss.get("attenuated") or []),
            "newly_disabled": list(ss.get("newly_disabled") or []),
            "module_breakdown": {
                k: {
                    "count": int(v.get("count", 0) or 0),
                    "issue_share_pct": float(v.get("issue_share_pct", 0.0) or 0.0),
                }
                for k, v in (diag.get("module_breakdown") or {}).items()
            },
            "strategy_board_snapshot": list(diag.get("sorted_strategies") or []),
        }

    def record_evolution_history(
        self,
        spec: QuantGenerationSpec,
        diag: dict[str, Any],
    ) -> dict[str, Any]:
        """Archive an evolution iteration snapshot with timestamps, delta/cumulative counts, and board snapshot."""
        existing = self.load_evolution_history()
        entry = self._build_history_entry(spec, diag, prev_entries=existing)
        updated = [entry, *existing][:MAX_STORED_HISTORY]
        self._write_json_list(self.history_path, updated)
        return entry

    def ensure_history_backfilled(self, manager: GenerationManager | None = None) -> list[dict[str, Any]]:
        """Backfill evolution_history.json once from pre-existing evolved generations matching this hub's data."""
        existing = self.load_evolution_history()
        if existing:
            return existing
        batches = self.load_batches()
        okx_all = self.load_okx_trades()
        if not batches and not okx_all:
            return []

        mgr = manager or GenerationManager()
        evolved = [g for g in mgr.list_generations() if g.number >= 3]
        if not evolved:
            return []

        all_diag = self.get_converged_diagnosis(workspace_only=False)
        hub_fp = str(all_diag.get("sample_fingerprint") or "")
        hub_bt_ids = set(all_diag.get("batch_ids") or [])
        hub_okx_keys = set(all_diag.get("okx_case_keys") or [])
        hub_bt_cases = int(all_diag.get("total_backtest_cases", 0) or 0)
        hub_okx_trades = int(all_diag.get("total_okx_trades", 0) or 0)

        synthesized_asc: list[dict[str, Any]] = []
        for g in evolved:
            ss = g.source_summary or {}
            g_fp = str(ss.get("sample_fingerprint") or "")
            g_bt_ids = set(ss.get("batch_ids") or [])
            g_okx_keys = set(ss.get("okx_case_keys") or [])
            g_bt_cases = int(ss.get("backtest_cases", 0) or 0)
            g_okx_trades = int(ss.get("okx_trades", 0) or 0)
            matches = (
                (bool(g_fp) and g_fp == hub_fp)
                or bool(g_bt_ids & hub_bt_ids)
                or bool(g_okx_keys & hub_okx_keys)
                or (g_bt_cases > 0 and g_bt_cases == hub_bt_cases and g_okx_trades == hub_okx_trades)
            )
            if not matches:
                continue
            entry = self._build_history_entry(g, all_diag, prev_entries=synthesized_asc, archived_at_utc=g.created_at)
            synthesized_asc.append(entry)

        if not synthesized_asc:
            return []
        newest_first = list(reversed(synthesized_asc))
        self._write_json_list(self.history_path, newest_first)
        return newest_first

    def get_item_upgrade_status(self, manager: GenerationManager | None = None) -> dict[str, Any]:
        """Return collection & generation-upgrade status sets for all batches and OKX closed trades."""
        mgr = manager or GenerationManager()
        history = self.ensure_history_backfilled(mgr)
        batches = self.load_batches()
        okx_all = self.load_okx_trades()
        ws_state = self.load_workspace_state()

        batch_upgraded: dict[str, dict[str, Any]] = {}
        okx_upgraded: dict[str, dict[str, Any]] = {}

        # Walk oldest -> newest so each item records the earliest generation that processed it
        for entry in sorted(history, key=lambda h: (int(h.get("new_gen_number", 0) or 0), str(h.get("archived_at_utc", "")))):
            gen_id = str(entry.get("new_gen_id") or "")
            gen_num = int(entry.get("new_gen_number", 0) or 0)
            archived_at = str(entry.get("archived_at_local") or entry.get("archived_at_utc") or "")
            meta = {"gen_id": gen_id, "gen_number": gen_num, "archived_at": archived_at}
            for bid in entry.get("new_batch_ids") or entry.get("batch_ids") or []:
                if bid and str(bid) not in batch_upgraded:
                    batch_upgraded[str(bid)] = meta
            for okx_k in entry.get("new_okx_case_keys") or entry.get("okx_case_keys") or []:
                if okx_k and str(okx_k) not in okx_upgraded:
                    okx_upgraded[str(okx_k)] = meta

        # Fallback: check generation source_summary directly if history entries lack okx_case_keys
        for g in sorted((x for x in mgr.list_generations() if x.number >= 3), key=lambda x: x.number):
            ss = g.source_summary or {}
            meta = {"gen_id": g.gen_id, "gen_number": g.number, "archived_at": _utc_str_to_local(g.created_at)}
            for bid in ss.get("batch_ids") or []:
                if bid and str(bid) not in batch_upgraded:
                    batch_upgraded[str(bid)] = meta
            for okx_k in ss.get("okx_case_keys") or []:
                if okx_k and str(okx_k) not in okx_upgraded:
                    okx_upgraded[str(okx_k)] = meta

        return {
            "batches": batch_upgraded,
            "okx": okx_upgraded,
            "collected_batches": {str(b.get("batch_id")) for b in batches if b.get("batch_id")},
            "experimental_batches": {
                str(b.get("batch_id"))
                for b in batches
                if b.get("batch_id") and not b.get("evolution_eligible", True)
            },
            "collected_okx": {str(r.get("case_key")) for r in okx_all if r.get("case_key")},
            "cleared_batches": set(ws_state["cleared_batch_ids"]),
            "cleared_okx": set(ws_state["cleared_okx_keys"]),
        }

    def batch_status(self, batch_id: str, status_map: dict[str, Any] | None = None) -> tuple[str, str]:
        """Return (state_code, cn_badge) for a blind backtest batch: UPGRADED / EXPERIMENTAL / COLLECTED / UNCOLLECTED."""
        sm = status_map or self.get_item_upgrade_status()
        bid = str(batch_id)
        if bid in sm.get("experimental_batches", set()):
            return "EXPERIMENTAL", "⚠ 仅实验对照(不升级)"
        meta = sm["batches"].get(bid)
        if meta:
            return "UPGRADED", f"✓ 已升级(Gen-{meta['gen_number']})"
        if bid in sm["collected_batches"]:
            return "COLLECTED", "✓ 已收集(待升级)"
        return "UNCOLLECTED", "未收集"

    def okx_status(self, case_key: str, status_map: dict[str, Any] | None = None) -> tuple[str, str]:
        """Return (state_code, cn_badge) for an OKX closed trade record."""
        sm = status_map or self.get_item_upgrade_status()
        meta = sm["okx"].get(str(case_key))
        if meta:
            return "UPGRADED", f"✓ 已升级(Gen-{meta['gen_number']})"
        if str(case_key) in sm["collected_okx"]:
            return "COLLECTED", "✓ 已收集(待升级)"
        return "UNCOLLECTED", "未收集"

    def clear_upgraded_workspace(self, manager: GenerationManager | None = None) -> dict[str, Any]:
        """Clear already-upgraded items from active workspace views while preserving pending items and archive history."""
        sm = self.get_item_upgrade_status(manager)
        ws = self.load_workspace_state()
        cleared_b = set(ws["cleared_batch_ids"])
        cleared_o = set(ws["cleared_okx_keys"])

        newly_cleared_bt = 0
        for bid in sm["collected_batches"]:
            if bid in sm["batches"] and bid not in cleared_b:
                cleared_b.add(bid)
                newly_cleared_bt += 1

        newly_cleared_okx = 0
        for okx_k in sm["collected_okx"]:
            if okx_k in sm["okx"] and okx_k not in cleared_o:
                cleared_o.add(okx_k)
                newly_cleared_okx += 1

        rem_bt = len(sm["collected_batches"] - cleared_b)
        rem_okx = len(sm["collected_okx"] - cleared_o)
        now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        ws["cleared_batch_ids"] = sorted(cleared_b)
        ws["cleared_okx_keys"] = sorted(cleared_o)
        if newly_cleared_bt > 0 or newly_cleared_okx > 0 or not ws.get("last_cleared_at_utc"):
            ws["last_cleared_at_utc"] = now_utc
            ws["last_cleared_at_local"] = _utc_str_to_local(now_utc)
            ws["clear_count"] = int(ws.get("clear_count", 0) or 0) + 1
        self.save_workspace_state(ws)

        return {
            "cleared_batches": newly_cleared_bt,
            "cleared_okx": newly_cleared_okx,
            "total_cleared_batches": len(cleared_b),
            "total_cleared_okx": len(cleared_o),
            "remaining_pending_batches": rem_bt,
            "remaining_pending_okx": rem_okx,
            "total_archived_rounds": len(self.load_evolution_history()),
            "cleared_at_local": ws["last_cleared_at_local"],
        }

    def evolve_to_next_generation(
        self,
        *,
        parent_gen_id: str | None = None,
        manager: GenerationManager | None = None,
        force: bool = False,
    ) -> QuantGenerationSpec:
        mgr = manager or GenerationManager()
        self.ensure_history_backfilled(mgr)
        if not force:
            readiness = self.check_upgrade_readiness(parent_gen_id=parent_gen_id, manager=mgr)
            if not readiness["can_evolve"]:
                raise NoNewSamplesError(readiness["message_cn"])
        parent = mgr.get_generation(parent_gen_id)
        full_diag = self.get_converged_diagnosis(workspace_only=False, eligible_only=True)
        delta_diag = full_diag
        prev_ss = parent.source_summary or {}
        if not force and (parent.number >= 3 or bool(prev_ss.get("sample_fingerprint"))):
            prev_bids = {str(x) for x in (prev_ss.get("batch_ids") or []) if x}
            prev_okx = {str(x) for x in (prev_ss.get("okx_case_keys") or []) if x}
            if prev_bids or prev_okx:
                cand = self.get_converged_diagnosis(
                    workspace_only=False,
                    eligible_only=True,
                    exclude_batch_ids=prev_bids,
                    exclude_okx_keys=prev_okx,
                )
                if cand["total_backtest_cases"] > 0 or cand["total_okx_trades"] > 0:
                    delta_diag = cand
        spec = mgr.create_evolved_generation(
            delta_diag,
            parent_gen_id=parent_gen_id,
            cumulative_meta=full_diag,
        )
        self.record_evolution_history(spec, full_diag)
        return spec

    def build_ai_summon_brief(self, manager: GenerationManager | None = None) -> tuple[Path, str]:
        """Write AI_EVOLUTION_BRIEF_LATEST.md covering all 3 sources and return (path, prompt)."""
        mgr = manager or GenerationManager()
        active = mgr.get_generation()
        diag = self.get_converged_diagnosis(eligible_only=True)
        mods = diag["module_breakdown"]
        se = diag["smart_exit_analysis"]
        sl = diag.get("smart_leverage_analysis", {})
        fc = diag.get("forecast_analysis", {})
        bt_s = se["backtest_smart"]
        bt_m = se["backtest_manual"]
        okx_s = se["okx_smart"]
        okx_m = se["okx_manual"]
        bt_ld = sl.get("backtest_dynamic", {"trades": 0, "avg_used_leverage": 0.0, "liq_count": 0, "win_rate": 0.0, "avg_r": 0.0})
        bt_lf = sl.get("backtest_fixed", {"trades": 0, "avg_used_leverage": 0.0, "liq_count": 0, "win_rate": 0.0, "avg_r": 0.0})
        okx_ld = sl.get("okx_dynamic", {"trades": 0, "avg_used_leverage": 0.0, "total_pnl_usdt": 0.0})
        okx_lf = sl.get("okx_fixed", {"trades": 0, "avg_used_leverage": 0.0, "total_pnl_usdt": 0.0})

        lines = [
            "# 加密货币量化系统 v2 · 多源汇合策略升级与智能止盈/动态杠杆诊断简报",
            f"- 生成时间：{datetime.now(UTC):%Y-%m-%d %H:%M:%S UTC}",
            f"- 当前量策代数：**{active.display_title()}** (`{active.gen_id}`)",
            f"- 来源 1（回溯盲测）：{diag['total_batches']} 批 / {diag['total_backtest_cases']} 例（成交 {diag['traded_backtest_cases']} 笔，胜率 {diag['backtest_win_rate']:.1%}，平均 {diag['backtest_avg_r']:+.3f}R，主力主流币平均 {diag['mainstream_avg_r']:+.3f}R）",
        ]
        mb = diag.get("mode_breakdown") or {}
        if mb:
            mb_txt = " | ".join(
                f"{m['label']}:{m['batches']}批/{m['traded']}笔({m['avg_r']:+.2f}R)" for m in mb.values()
            )
            lines.append(f"- 盲测模式分布：{mb_txt}")
        lines.extend(
            [
                f"- 行为预测表现（K线走势预测同步校准）：综合方向准确度 {fc.get('direction_accuracy', 0.0):.1%}，单边方向准确度 {fc.get('directional_accuracy', 0.0):.1%}（{fc.get('directional_cases', 0)} 例，幅度比实/预={fc.get('amplitude_ratio', 1.0):.2f}x）",
                f"- 来源 2（欧易实盘/模拟盘）：已汇合 {diag['total_okx_trades']} 笔已平仓（胜率 {diag['okx_win_rate']:.1%}，净盈亏 {diag['okx_total_pnl_usdt']:+.2f} USDT），其中亏损/回吐样本 {diag['total_okx_losses']} 例",
                f"- 来源 3（智能止盈选择系统）：回溯智能止盈 {bt_s['trades']} 笔 ({bt_s['avg_r']:+.3f}R) vs 手动 {bt_m['trades']} 笔 ({bt_m['avg_r']:+.3f}R)；实盘/模拟智能止盈 {okx_s['trades']} 笔 ({okx_s['total_pnl_usdt']:+.2f}U) vs 手动 {okx_m['trades']} 笔 ({okx_m['total_pnl_usdt']:+.2f}U)",
                f"- 来源 4（智能动态杠杆系统）：回溯动态 {bt_ld['trades']} 笔(均{bt_ld['avg_used_leverage']:.1f}x/强平{bt_ld['liq_count']}) vs 固定 {bt_lf['trades']} 笔(均{bt_lf['avg_used_leverage']:.1f}x/强平{bt_lf['liq_count']})；欧易动态 {okx_ld['trades']} 笔({okx_ld['total_pnl_usdt']:+.2f}U) vs 固定 {okx_lf['trades']} 笔({okx_lf['total_pnl_usdt']:+.2f}U)",
                "",
                "## 一、待改进模块权重占比（主力主流币优先加权）",
            ]
        )
        for k in ("DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD", "MATCHED"):
            m = mods[k]
            lines.append(f"- **{m['label']}**：{m['count']} 例（问题占比 {m['issue_share_pct']:.1f}%）")

        lines.extend(["", "## 二、系统诊断建议"])
        for tip in diag["suggestions"]:
            lines.append(f"- {tip}")

        lines.extend(["", "## 三、智能止盈选择系统专项分析（回溯 + 实盘/模拟盘对照）"])
        lines.append(
            f"- 回溯智能止盈 ({bt_s['trades']} 笔): 胜率 {bt_s['win_rate']:.1%} | 均R {bt_s['avg_r']:+.3f}R "
            f"| MFE 捕获率 {bt_s['avg_mfe_capture']:.1%} | 保本触发 {bt_s['breakeven_triggers']} 次 / 追踪退出 {bt_s['trailing_triggers']} 次"
        )
        if bt_m["trades"] > 0:
            lines.append(
                f"- 回溯手动对照 ({bt_m['trades']} 笔): 胜率 {bt_m['win_rate']:.1%} | 均R {bt_m['avg_r']:+.3f}R | A/B差值 {se['backtest_delta_r']:+.3f}R"
            )
        lines.append(
            f"- 欧易实盘/模拟盘智能止盈 ({okx_s['trades']} 笔): 胜率 {okx_s['win_rate']:.1%} | 净盈亏 {okx_s['total_pnl_usdt']:+.2f}U "
            f"| 追踪止盈平仓 {okx_s['trailing_exits']} 笔 / 自适应TP平仓 {okx_s['tp_exits']} 笔"
        )
        vc = se.get("verdict_counts", {})
        if vc:
            verdict_str = " | ".join(
                f"{SMART_EXIT_VERDICT_LABELS.get(k, k)}: {v}" for k, v in vc.items() if v > 0
            )
            lines.append(f"- 判例分布：{verdict_str}")
        for rec in se.get("smart_exit_recommendations", []):
            lines.append(f"- 调参依据：{rec}")

        lines.extend(["", "## 三之二、智能动态杠杆系统专项分析（回溯 + 实盘/模拟盘对照）"])
        lines.append(
            f"- 回溯智能动态杠杆 ({bt_ld['trades']} 笔): 均实际杠杆 {bt_ld['avg_used_leverage']:.1f}x | "
            f"胜率 {bt_ld['win_rate']:.1%} | 均R {bt_ld['avg_r']:+.3f}R | 强平 {bt_ld['liq_count']} 笔"
        )
        if bt_lf["trades"] > 0:
            lines.append(
                f"- 回溯固定杠杆对照 ({bt_lf['trades']} 笔): 均杠杆 {bt_lf['avg_used_leverage']:.1f}x | "
                f"胜率 {bt_lf['win_rate']:.1%} | 均R {bt_lf['avg_r']:+.3f}R | 强平 {bt_lf['liq_count']} 笔"
            )
        for rec in sl.get("smart_leverage_recommendations", []):
            lines.append(f"- 杠杆调参依据：{rec}")

        lines.extend(["", "## 四、子策略功过榜（加权平均 R）"])
        if diag["sorted_strategies"]:
            for s in diag["sorted_strategies"][:15]:
                lines.append(
                    f"- `{s['strategy_id']}`：交易 {s['trades']} 笔（主力 {s['mainstream_trades']} 笔 / 欧易亏损 {s['okx_loss_count']} 笔）"
                    f"| 胜率 {s['win_rate']:.0%} | 加权均R {s['weighted_avg_r']:+.3f}R"
                )
        else:
            lines.append("- 暂无子策略成交记录。")

        lines.extend(["", "## 五、典型差异与欧易亏损案例（Top 15）"])
        for idx, case in enumerate(diag["top_issue_cases"][:15], 1):
            lines.append(
                f"{idx}. [{case['source']}] `{case['symbol']}` ({case['tier']}) @ {case['time']} "
                f"| 策略 `{case['strategy']}` | 止盈 `{case.get('exit_mode', '-')}` | R={case['net_r']:+.2f} (MFE={case['mfe_r']:+.2f}R) "
                f"| 归因 `{case['module']}` -> {case['diagnosis_cn']}"
            )

        self.brief_path.parent.mkdir(parents=True, exist_ok=True)
        self.brief_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        prompt = (
            f"请阅读最新汇总好的「策略升级数据采集中心」四源汇合进化诊断简报：\n"
            f"`{self.brief_path}`\n\n"
            f"当前激活量策代数为 `{active.gen_id}`（{active.display_title()}），已累计汇合：\n"
            f"1) 回溯验证：{diag['total_backtest_cases']} 例盲测\n"
            f"2) 实盘/模拟盘：{diag['total_okx_trades']} 笔欧易平仓记录（含 {diag['total_okx_losses']} 笔亏损案例）\n"
            f"3) 智能止盈选择系统：{bt_s['trades'] + okx_s['trades']} 笔智能止盈记录与对比分析\n"
            f"4) 智能动态杠杆系统：{bt_ld['trades'] + okx_ld['trades']} 笔动态杠杆记录（均{bt_ld['avg_used_leverage']:.1f}x / 强平{bt_ld['liq_count']}）\n\n"
            f"请根据上述四源汇合归因（动态择策层 / 策略内容层 / 智能止盈保本追踪层 / 择策门槛层）和子策略功过榜，"
            f"对 `strategies_v2/`、`trader/adaptive_selector.py`、`trader/adaptive_exit.py`、`trader/adaptive_leverage.py` 进行代码级优化，"
            f"并在 `config/quant_generations.json` 生成升级后的新一代量策，然后重新跑随机盲测对比前后代数收益提升！"
        )
        return self.brief_path, prompt
