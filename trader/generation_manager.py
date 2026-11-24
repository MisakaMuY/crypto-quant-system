"""Quant strategy generation registry and evolutionary parameter manager (Gen-1, Gen-2, ...).

Stores versioned strategy-selection and adaptive-exit parameters in ``config/quant_generations.json``
(overridden by ``CRYPTOQUANT_SETTINGS_DIR`` during isolated tests) so both backtesting and OKX
automated trading can switch generations immediately and apply newly evolved generations.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trader.config import REPO_ROOT


def default_generations_path() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_SETTINGS_DIR"):
        return Path(env_dir) / "quant_generations.json"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Settings" / "quant_generations.json"
    return REPO_ROOT / "config" / "quant_generations.json"


@dataclass(frozen=True)
class QuantGenerationSpec:
    gen_id: str
    number: int
    label: str
    parent_gen_id: str = ""
    created_at: str = ""
    notes: str = ""
    strategy_weights: dict[str, float] = field(default_factory=dict)
    disabled_strategies: list[str] = field(default_factory=list)
    regime_fit_weight: float = 0.40
    walk_forward_weight: float = 0.60
    quality_floor: float = 58.0
    min_shrunk_r: float = -0.05
    consensus_threshold: float = 0.25
    min_fee_multiple: float = 4.0
    tp_scale_trend: float = 1.00
    tp_scale_range: float = 1.00
    breakeven_trigger_r: float = 0.80
    breakeven_lock_r: float = 0.15
    trailing_trigger_r: float = 1.10
    trail_atr_scale: float = 1.00
    rescan_interval_bars: int = 6
    volatility_spike_atr_mult: float = 2.20
    forecast_signal_weight: float = 0.62
    forecast_drift_scale: float = 1.00
    forecast_band_scale: float = 1.00
    forecast_bias_threshold: float = 0.16
    dynamic_lev_scale: float = 1.00
    dynamic_lev_liq_buffer: float = 0.78
    source_summary: dict[str, Any] = field(default_factory=dict)

    def display_title(self) -> str:
        return f"Gen-{self.number} ({self.label})"

    def strategy_weight(self, strategy_id: str) -> float:
        if strategy_id in self.disabled_strategies:
            return 0.0
        return float(self.strategy_weights.get(strategy_id, 1.0))


def _builtin_generations() -> list[QuantGenerationSpec]:
    now = "2026-11-21 00:00:00 UTC"
    return [
        QuantGenerationSpec(
            gen_id="gen_1",
            number=1,
            label="v2.1 原始基线 (等权·宽松止盈)",
            parent_gen_id="",
            created_at=now,
            notes="29策略等权基线：无严格手续费门槛强化，保本线较晚(+1.0R)，用于对照组回测。",
            strategy_weights={},
            disabled_strategies=[],
            regime_fit_weight=0.45,
            walk_forward_weight=0.55,
            quality_floor=54.0,
            min_shrunk_r=-0.10,
            consensus_threshold=0.20,
            min_fee_multiple=2.0,
            tp_scale_trend=1.00,
            tp_scale_range=1.00,
            breakeven_trigger_r=1.00,
            breakeven_lock_r=0.10,
            trailing_trigger_r=1.40,
            trail_atr_scale=1.15,
            rescan_interval_bars=6,
            volatility_spike_atr_mult=2.50,
            source_summary={"origin": "builtin_baseline"},
        ),
        QuantGenerationSpec(
            gen_id="gen_2",
            number=2,
            label="v2.2 动态保本锁利代 (当前默认)",
            parent_gen_id="gen_1",
            created_at=now,
            notes="强化手续费安全门槛(4x)、+0.8R保本与+1.1R自适应ATR追踪锁利，30分钟+异动重选策略。",
            strategy_weights={},
            disabled_strategies=[],
            regime_fit_weight=0.40,
            walk_forward_weight=0.60,
            quality_floor=58.0,
            min_shrunk_r=-0.05,
            consensus_threshold=0.25,
            min_fee_multiple=4.0,
            tp_scale_trend=1.00,
            tp_scale_range=1.00,
            breakeven_trigger_r=0.80,
            breakeven_lock_r=0.15,
            trailing_trigger_r=1.10,
            trail_atr_scale=1.00,
            rescan_interval_bars=6,
            volatility_spike_atr_mult=2.20,
            source_summary={"origin": "builtin_v2_2"},
        ),
    ]


class GenerationManager:
    """Thread-safe JSON-backed manager for quant strategy generations."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_generations_path()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self.path.is_file():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # In frozen fresh installs (without CRYPTOQUANT_SETTINGS_DIR override), seed from bundled config if available
        bundled = REPO_ROOT / "config" / "quant_generations.json"
        if getattr(sys, "frozen", False) and not os.environ.get("CRYPTOQUANT_SETTINGS_DIR") and bundled.is_file():
            try:
                raw = json.loads(bundled.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("generations"):
                    self._write_payload(raw)
                    return
            except Exception:  # noqa: BLE001
                pass
        builtins = _builtin_generations()
        payload = {
            "active_gen_id": "gen_2",
            "generations": [asdict(g) for g in builtins],
        }
        self._write_payload(payload)

    def _read_payload(self) -> dict[str, Any]:
        self._ensure_initialized()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not raw.get("generations"):
            builtins = _builtin_generations()
            raw = {"active_gen_id": "gen_2", "generations": [asdict(g) for g in builtins]}
            self._write_payload(raw)
        return raw

    def _write_payload(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _from_dict(raw: dict[str, Any]) -> QuantGenerationSpec:
        fields = QuantGenerationSpec.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in fields}
        return QuantGenerationSpec(**filtered)

    def list_generations(self) -> list[QuantGenerationSpec]:
        payload = self._read_payload()
        gens = [self._from_dict(item) for item in payload.get("generations", [])]
        gens.sort(key=lambda g: g.number)
        return gens

    def get_active_generation_id(self) -> str:
        payload = self._read_payload()
        active = str(payload.get("active_gen_id") or "")
        gens = self.list_generations()
        if any(g.gen_id == active for g in gens):
            return active
        return gens[-1].gen_id if gens else "gen_2"

    def set_active_generation_id(self, gen_id: str) -> QuantGenerationSpec:
        payload = self._read_payload()
        gens = [self._from_dict(item) for item in payload.get("generations", [])]
        match = next((g for g in gens if g.gen_id == gen_id), None)
        if match is None:
            raise ValueError(f"Unknown quant generation: {gen_id}")
        payload["active_gen_id"] = gen_id
        self._write_payload(payload)
        return match

    def get_generation(self, gen_id: str | None = None) -> QuantGenerationSpec:
        gens = self.list_generations()
        target = gen_id or self.get_active_generation_id()
        for g in gens:
            if g.gen_id == target:
                return g
        return gens[-1]

    def create_evolved_generation(
        self,
        diagnosis: dict[str, Any],
        *,
        parent_gen_id: str | None = None,
        custom_label: str = "",
        notes: str = "",
        cumulative_meta: dict[str, Any] | None = None,
    ) -> QuantGenerationSpec:
        """Synthesize Gen-(N+1) from incremental delta diagnostics without double-counting prior batches."""
        gens = self.list_generations()
        parent = self.get_generation(parent_gen_id)
        next_num = max(g.number for g in gens) + 1
        new_id = f"gen_{next_num}"

        weights = dict(parent.strategy_weights)
        disabled = list(parent.disabled_strategies)

        # 1. Update strategy weights & retire persistent losers (mainstream-weighted stats)
        strat_stats: dict[str, dict[str, Any]] = diagnosis.get("strategy_stats", {}) or {}
        boosted: list[str] = []
        attenuated: list[str] = []
        newly_disabled: list[str] = []

        for sid, st in strat_stats.items():
            eff_n = float(st.get("weighted_trades", st.get("trades", 0)) or 0.0)
            w_avg_r = float(st.get("weighted_avg_r", st.get("avg_r", 0.0)) or 0.0)
            wr = float(st.get("win_rate", 0.5) or 0.5)
            cur_w = float(weights.get(sid, 1.0))

            if eff_n >= 4.5 and w_avg_r <= -0.45 and wr < 0.28 and len(disabled) < 12:
                if sid not in disabled:
                    disabled.append(sid)
                    newly_disabled.append(sid)
                continue

            if eff_n >= 2.0:
                if w_avg_r < -0.18 or wr < 0.34:
                    new_w = round(max(0.25, cur_w * 0.72), 3)
                    if new_w < cur_w:
                        weights[sid] = new_w
                        attenuated.append(f"{sid}({cur_w:.2f}->{new_w:.2f})")
                elif w_avg_r > 0.14 and wr >= 0.45:
                    new_w = round(min(1.85, cur_w * 1.18), 3)
                    if new_w > cur_w:
                        weights[sid] = new_w
                        boosted.append(f"{sid}({cur_w:.2f}->{new_w:.2f})")

        # 2. Tune dynamic selector, quality floor, and exit/trailing rules from module breakdown
        mods: dict[str, dict[str, Any]] = diagnosis.get("module_breakdown", {}) or {}
        total_issues = max(
            1,
            sum(
                int(mods.get(k, {}).get("count", 0))
                for k in ("DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD")
            ),
        )
        dyn_share = int(mods.get("DYNAMIC_SELECTOR", {}).get("count", 0)) / total_issues
        strat_share = int(mods.get("STRATEGY_LOGIC", {}).get("count", 0)) / total_issues
        exit_share = int(mods.get("EXIT_AND_TRAIL", {}).get("count", 0)) / total_issues
        thresh_share = int(mods.get("SELECTOR_THRESHOLD", {}).get("count", 0)) / total_issues

        rescan_bars = parent.rescan_interval_bars
        vol_spike = parent.volatility_spike_atr_mult
        wf_weight = parent.walk_forward_weight
        fit_weight = parent.regime_fit_weight
        quality_floor = parent.quality_floor
        min_shrunk_r = parent.min_shrunk_r
        consensus_thresh = parent.consensus_threshold
        be_trig = parent.breakeven_trigger_r
        be_lock = parent.breakeven_lock_r
        trail_trig = parent.trailing_trigger_r
        trail_scale = parent.trail_atr_scale
        tp_trend = parent.tp_scale_trend
        tp_range = parent.tp_scale_range
        min_fee_mult = parent.min_fee_multiple

        changes_desc: list[str] = []
        if dyn_share >= 0.22:
            rescan_bars = max(3, parent.rescan_interval_bars - 1)
            vol_spike = round(max(1.65, parent.volatility_spike_atr_mult - 0.15), 2)
            wf_weight = round(min(0.75, parent.walk_forward_weight + 0.05), 2)
            fit_weight = round(1.0 - wf_weight, 2)
            changes_desc.append(f"加速动态切策({parent.rescan_interval_bars}->{rescan_bars}根/突变{vol_spike}ATR)")

        se_info: dict[str, Any] = diagnosis.get("smart_exit_analysis", {}) or {}
        verdicts: dict[str, int] = se_info.get("verdict_counts", {}) or {}
        tight_n = int(verdicts.get("SMART_TOO_TIGHT", 0) or 0)
        late_n = int(verdicts.get("SMART_GIVEBACK_LATE", 0) or 0)
        saved_n = int(verdicts.get("SMART_SAVED_PROFIT", 0) or 0)

        if tight_n >= 2 and tight_n > late_n:
            trail_trig = round(min(1.60, parent.trailing_trigger_r + 0.08), 2)
            trail_scale = round(min(1.30, parent.trail_atr_scale + 0.08), 2)
            changes_desc.append(f"放宽偏紧追踪止盈(Trail={trail_trig}R/ATR{trail_scale}x)")
        elif late_n >= 2 or (exit_share >= 0.20 and tight_n <= late_n):
            be_trig = round(max(0.55, parent.breakeven_trigger_r - 0.08), 2)
            be_lock = round(min(0.30, parent.breakeven_lock_r + 0.04), 2)
            trail_trig = round(max(0.85, parent.trailing_trigger_r - 0.10), 2)
            trail_scale = round(max(0.75, parent.trail_atr_scale - 0.08), 2)
            tp_range = round(max(0.85, parent.tp_scale_range - 0.05), 2)
            changes_desc.append(f"收紧智能保本锁利(BE={be_trig}R/Trail={trail_trig}R/ATR{trail_scale}x)")

        if strat_share >= 0.30:
            quality_floor = round(min(68.0, parent.quality_floor + 2.0), 1)
            min_shrunk_r = round(min(0.05, parent.min_shrunk_r + 0.02), 2)
            min_fee_mult = round(min(5.5, parent.min_fee_multiple + 0.3), 1)
            changes_desc.append(f"提高准入门槛({quality_floor:.0f}分/费率{min_fee_mult}x)")
        elif thresh_share >= 0.25:
            quality_floor = round(max(50.0, parent.quality_floor - 2.0), 1)
            consensus_thresh = round(max(0.18, parent.consensus_threshold - 0.03), 2)
            changes_desc.append(f"放宽优质单边门槛({quality_floor:.0f}分)")

        if boosted:
            changes_desc.append(f"提权{len(boosted)}策")
        if attenuated:
            changes_desc.append(f"降权{len(attenuated)}策")
        if newly_disabled:
            changes_desc.append(f"本代暂停{len(newly_disabled)}策")

        # 3. Calibrate behavior forecasting parameters from blind-backtest forecast accuracy & amplitude
        fc_info: dict[str, Any] = diagnosis.get("forecast_analysis", {}) or {}
        fc_sig_w = parent.forecast_signal_weight
        fc_drift = parent.forecast_drift_scale
        fc_band = parent.forecast_band_scale
        fc_bias_th = parent.forecast_bias_threshold
        dir_cases = int(fc_info.get("directional_cases", 0) or 0)
        dir_acc = float(fc_info.get("directional_accuracy", 0.5) or 0.5)
        amp_ratio = float(fc_info.get("amplitude_ratio", 1.0) or 1.0)
        if dir_cases >= 3:
            if dir_acc < 0.46:
                fc_bias_th = round(min(0.24, parent.forecast_bias_threshold + 0.02), 3)
                fc_sig_w = round(max(0.45, parent.forecast_signal_weight - 0.05), 2)
                fc_band = round(min(1.30, parent.forecast_band_scale + 0.08), 2)
                changes_desc.append(f"校准行为预测(门槛{fc_bias_th:.2f}/云带{fc_band:.2f}x)")
            elif dir_acc >= 0.62:
                fc_sig_w = round(min(0.76, parent.forecast_signal_weight + 0.04), 2)
                fc_band = round(max(0.80, parent.forecast_band_scale - 0.05), 2)
                changes_desc.append(f"强化行为预测(共识权{fc_sig_w:.2f}/云带{fc_band:.2f}x)")
            if amp_ratio > 1.35:
                fc_drift = round(min(1.35, parent.forecast_drift_scale + 0.08), 2)
                changes_desc.append(f"预测幅度上修({fc_drift:.2f}x)")
            elif 0.0 < amp_ratio < 0.70:
                fc_drift = round(max(0.70, parent.forecast_drift_scale - 0.08), 2)
                changes_desc.append(f"预测幅度收敛({fc_drift:.2f}x)")

        # 4. Calibrate smart dynamic leverage parameters from smart_leverage_analysis
        lev_info: dict[str, Any] = diagnosis.get("smart_leverage_analysis", {}) or {}
        lev_verdicts: dict[str, int] = lev_info.get("verdict_counts", {}) or {}
        dyn_lev_scale = parent.dynamic_lev_scale
        dyn_lev_buf = parent.dynamic_lev_liq_buffer
        over_lev_n = int(lev_verdicts.get("LEV_OVER_LEVERAGED", 0) or 0)
        cons_lev_n = int(lev_verdicts.get("LEV_TOO_CONSERVATIVE", 0) or 0)
        avoid_liq_n = int(lev_verdicts.get("LEV_AVOIDED_LIQ", 0) or 0)
        if over_lev_n >= 2:
            dyn_lev_scale = round(max(0.55, parent.dynamic_lev_scale - 0.08), 2)
            dyn_lev_buf = round(max(0.60, parent.dynamic_lev_liq_buffer - 0.04), 2)
            changes_desc.append(f"收紧动态杠杆安全系数({dyn_lev_scale:.2f}x/缓冲{dyn_lev_buf:.2f})")
        elif cons_lev_n >= 3 and over_lev_n == 0:
            dyn_lev_scale = round(min(1.30, parent.dynamic_lev_scale + 0.06), 2)
            changes_desc.append(f"适度提升动态杠杆效率({dyn_lev_scale:.2f}x)")

        if not changes_desc:
            changes_desc.append("基于最新样本完成稳健校准")

        label = custom_label.strip() or f"汇合进化 ({' · '.join(changes_desc[:3])})"
        if len(label) > 48:
            label = label[:45] + "..."

        auto_notes = notes.strip() or (
            f"继承自 {parent.gen_id} | "
            f"样本: 回溯{diagnosis.get('total_backtest_cases', 0)}例 / 欧易平仓{diagnosis.get('total_okx_trades', diagnosis.get('total_okx_losses', 0))}笔(亏损{diagnosis.get('total_okx_losses', 0)}) / 智能止盈(锁盈{saved_n}/过紧{tight_n}/回吐{late_n}) / 智能杠杆(避强平{avoid_liq_n}/过高{over_lev_n}/保守{cons_lev_n}) | "
            f"调整: {'；'.join(changes_desc)}"
        )

        meta = cumulative_meta or diagnosis
        spec = QuantGenerationSpec(
            gen_id=new_id,
            number=next_num,
            label=label,
            parent_gen_id=parent.gen_id,
            created_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
            notes=auto_notes,
            strategy_weights=weights,
            disabled_strategies=disabled,
            regime_fit_weight=fit_weight,
            walk_forward_weight=wf_weight,
            quality_floor=quality_floor,
            min_shrunk_r=min_shrunk_r,
            consensus_threshold=consensus_thresh,
            min_fee_multiple=min_fee_mult,
            tp_scale_trend=tp_trend,
            tp_scale_range=tp_range,
            breakeven_trigger_r=be_trig,
            breakeven_lock_r=be_lock,
            trailing_trigger_r=trail_trig,
            trail_atr_scale=trail_scale,
            rescan_interval_bars=rescan_bars,
            volatility_spike_atr_mult=vol_spike,
            forecast_signal_weight=fc_sig_w,
            forecast_drift_scale=fc_drift,
            forecast_band_scale=fc_band,
            forecast_bias_threshold=fc_bias_th,
            dynamic_lev_scale=dyn_lev_scale,
            dynamic_lev_liq_buffer=dyn_lev_buf,
            source_summary={
                "sample_fingerprint": str(meta.get("sample_fingerprint") or diagnosis.get("sample_fingerprint") or ""),
                "backtest_batches": int(meta.get("total_batches", diagnosis.get("total_batches", 0))),
                "batch_ids": list(meta.get("batch_ids") or diagnosis.get("batch_ids") or [])[:50],
                "okx_case_keys": list(meta.get("okx_case_keys") or diagnosis.get("okx_case_keys") or [])[:500],
                "backtest_cases": int(meta.get("total_backtest_cases", diagnosis.get("total_backtest_cases", 0))),
                "okx_trades": int(meta.get("total_okx_trades", diagnosis.get("total_okx_trades", 0))),
                "okx_losses": int(meta.get("total_okx_losses", diagnosis.get("total_okx_losses", 0))),
                "delta_backtest_cases": int(diagnosis.get("total_backtest_cases", 0)),
                "delta_okx_trades": int(diagnosis.get("total_okx_trades", 0)),
                "boosted": boosted[:8],
                "attenuated": attenuated[:8],
                "newly_disabled": newly_disabled,
                "forecast_directional_accuracy": round(dir_acc, 4) if dir_cases else None,
                "forecast_amplitude_ratio": round(amp_ratio, 3) if dir_cases else None,
                "dynamic_lev_scale": dyn_lev_scale,
                "dynamic_lev_liq_buffer": dyn_lev_buf,
            },
        )

        payload = self._read_payload()
        payload.setdefault("generations", []).append(asdict(spec))
        payload["active_gen_id"] = spec.gen_id
        self._write_payload(payload)
        return spec

    def prune_duplicate_generations(self) -> list[str]:
        """Remove redundant evolved generations minted repeatedly from identical sample snapshots."""
        payload = self._read_payload()
        gens = [self._from_dict(item) for item in payload.get("generations", [])]
        gens.sort(key=lambda g: g.number)
        kept: list[QuantGenerationSpec] = []
        removed: list[str] = []
        seen_sigs: set[tuple[Any, ...]] = set()
        for g in gens:
            if g.number <= 2:
                kept.append(g)
                continue
            ss = g.source_summary or {}
            fp = str(ss.get("sample_fingerprint") or "")
            sig = (
                ("fp", fp)
                if fp
                else ("counts", int(ss.get("backtest_cases", 0) or 0), int(ss.get("okx_losses", 0) or 0), int(ss.get("okx_trades", 0) or 0))
            )
            if sig in seen_sigs:
                removed.append(g.gen_id)
                continue
            seen_sigs.add(sig)
            kept.append(g)

        if removed:
            payload["generations"] = [asdict(g) for g in kept]
            if payload.get("active_gen_id") not in {g.gen_id for g in kept}:
                payload["active_gen_id"] = kept[-1].gen_id if kept else "gen_2"
            self._write_payload(payload)
        return removed
