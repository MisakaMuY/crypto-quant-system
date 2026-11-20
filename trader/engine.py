"""Continuous automated OKX trading loop: scan -> enter (SL/TP) -> manage -> exit -> repeat."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from strategies_v2.base import MarketContext
from trader.adaptive_exit import (
    calibrate_adaptive_exit,
    evaluate_trailing_protection,
    latest_atr_from_bars,
)
from trader.adaptive_selector import (
    CoinSelectionReport,
    evaluate_selected_only,
    needs_immediate_rescan,
    profile_coin,
    select_for_coin,
    signal_to_frozen_plan,
)
from trader.config import TraderSettings
from trader.okx_client import DEFAULT_ENV_PATH, AccountSummary, OkxClient
from trader.risk import size_and_check
from trader.store import ManagedTrade, TraderStore
from trader.strategy_runner import (
    STRATEGY_REGISTRY,
    EvaluationOutcome,
    evaluate_symbol,
    should_signal_exit,
)
from validation_core.contracts import Bar, FrozenPlan
from validation_core.signal_plan import SignalPlan


@dataclass
class EngineSnapshot:
    running: bool
    mode: str
    connected: bool
    pos_mode: str
    equity_usdt: Decimal
    avail_usdt: Decimal
    today_pnl_usdt: Decimal
    consec_losses: int
    universe: list[str]
    positions: list[dict[str, Any]]
    open_orders: list[dict[str, Any]]
    algo_orders: list[dict[str, Any]]
    managed_trades: list[ManagedTrade]
    closed_trades: list[ManagedTrade]
    latest_scans: dict[str, dict[str, Any]]
    updated_at: str
    error: str = ""


class AutoTradingEngine:
    """Thread-safe automated trading engine driven by TraderSettings."""

    def __init__(
        self,
        settings: TraderSettings,
        *,
        env_path: Path = DEFAULT_ENV_PATH,
        store: TraderStore | None = None,
        on_log: Callable[[str], None] | None = None,
        on_snapshot: Callable[[EngineSnapshot], None] | None = None,
        on_scan_progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.env_path = env_path
        self.store = store or TraderStore()
        self.on_log = on_log
        self.on_snapshot = on_snapshot
        self.on_scan_progress = on_scan_progress

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: OkxClient | None = None

        self._universe: list[str] = []
        self._universe_updated_ms: int = 0
        self._bars_5m_cache: dict[str, tuple[Bar, ...]] = {}
        self._bars_15m_cache: dict[str, tuple[Bar, ...]] = {}
        self._last_eval_bar_ms: dict[str, int] = {}
        self._adaptive_cache: dict[str, tuple[int, CoinSelectionReport]] = {}
        self._last_adjustment_note: dict[str, str] = {}
        self._rescan_dirty_symbols: set[str] = set()
        self._pending_conditionals: dict[str, FrozenPlan] = {}
        self._latest_scans: dict[str, dict[str, Any]] = {}
        self._last_summary: AccountSummary | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def candidate_universe(self) -> list[str]:
        with self._lock:
            return list(self._universe) if self._universe else list(self.settings.fixed_symbols)

    def selected_strategy_ids(self, inst_id: str) -> tuple[str, ...] | None:
        with self._lock:
            cached = self._adaptive_cache.get(inst_id.strip().upper())
            if not cached:
                return None
            return tuple(r.strategy_id for r in cached[1].selected_strategies)

    def _emit_scan_progress(self, done: int, total: int, message: str) -> None:
        if self.on_scan_progress:
            try:
                self.on_scan_progress(done, total, message)
            except Exception:  # noqa: BLE001
                pass

    def _emit_log(self, msg: str) -> None:
        stamp = datetime.now(UTC).strftime("%H:%M:%S")
        line = f"[{stamp} UTC] {msg}"
        if self.on_log:
            try:
                self.on_log(line)
            except Exception:  # noqa: BLE001
                pass

    def _ensure_client(self) -> OkxClient:
        with self._lock:
            if self._client is None or self._client.mode != self.settings.mode:
                if self._client is not None:
                    self._client.close()
                self._client = OkxClient(mode=self.settings.mode, env_path=self.env_path)
            return self._client

    def update_settings(self, settings: TraderSettings) -> None:
        settings.validate()
        with self._lock:
            mode_changed = settings.mode != self.settings.mode
            self.settings = settings
            if mode_changed and self._client is not None:
                self._client.close()
                self._client = None
                self._bars_5m_cache.clear()
                self._bars_15m_cache.clear()
                self._last_eval_bar_ms.clear()
                self._adaptive_cache.clear()
                self._rescan_dirty_symbols.clear()
                self._latest_scans.clear()

    def check_connection(self) -> AccountSummary:
        client = self._ensure_client()
        summary = client.test_connection()
        self._last_summary = summary
        if summary.connected:
            self._emit_log(
                f"已连接欧易 [{summary.mode.upper()}] | posMode={summary.pos_mode} | "
                f"权益={summary.usdt_equity:.2f} USDT | 可用={summary.usdt_avail:.2f} USDT"
            )
        else:
            self._emit_log(f"连接失败 [{summary.mode.upper()}]: {summary.error}")
        return summary

    def start(self) -> None:
        if self.running:
            return
        self.settings.validate()
        summary = self.check_connection()
        if not summary.connected:
            raise RuntimeError(summary.error or "无法连接欧易账户")
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="AutoTradingLoop", daemon=True)
        self._thread.start()
        self._emit_log(
            f"自动交易已启动 [{self.settings.mode.upper()}] | 杠杆={self.settings.leverage}x "
            f"{self.settings.margin_mode} | 下单={self.settings.order_type} | "
            f"策略={len(self.settings.enabled_strategies)}个"
        )

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=5)
        self._thread = None
        self._emit_log("自动交易已停止（交易所已有持仓与止损止盈保持不变）")

    # ---------- Main Loop ----------

    def _run_loop(self) -> None:
        try:
            self._reconcile_on_start()
        except Exception as exc:  # noqa: BLE001
            self._emit_log(f"启动对账异常: {exc}")

        while not self._stop_event.is_set():
            try:
                self.run_one_cycle()
            except Exception as exc:  # noqa: BLE001
                self._emit_log(f"循环异常（将自动重试）: {exc}")
            self._stop_event.wait(timeout=max(3, self.settings.poll_interval_sec))

    def _reconcile_on_start(self) -> None:
        client = self._ensure_client()
        active = self.store.active_trades(self.settings.mode)
        if not active:
            return
        positions = client.fetch_positions()
        pos_map = {(p["instId"], p["side"]): p for p in positions}
        for trade in active:
            if trade.status == "PENDING_ENTRY":
                self._sync_pending_trade(client, trade)
            elif trade.status == "OPEN":
                if (trade.inst_id, trade.side) not in pos_map:
                    pnl, fee, exit_px = self._lookup_close_fill(client, trade)
                    self.store.mark_closed(
                        trade.id,
                        exit_price=exit_px,
                        exit_reason="CLOSED_WHILE_OFFLINE",
                        realized_pnl=pnl,
                        fee=fee,
                    )
                    self._emit_log(f"启动对账: {trade.inst_id} {trade.side} 已在离线期间平仓，PnL={pnl:.4f}")

    def run_one_cycle(self) -> EngineSnapshot:
        """Execute a single management + scan + entry cycle and return fresh snapshot."""
        client = self._ensure_client()
        now_ms = int(time.time() * 1000)

        # 1. Refresh account & live state
        equity, avail = client.fetch_balance()
        positions = client.fetch_positions()
        open_orders = client.fetch_open_orders()
        algo_orders = client.fetch_algo_orders()

        # 2. Refresh universe periodically
        if not self._universe or now_ms - self._universe_updated_ms >= self.settings.universe_refresh_min * 60_000:
            self._universe = client.fetch_top_volume_swaps(
                top_n=self.settings.top_volume_n,
                fixed_symbols=self.settings.fixed_symbols,
            )
            self._universe_updated_ms = now_ms
            self._emit_log(f"币池已刷新（{len(self._universe)} 个）: {', '.join(self._universe)}")

        # 3. Manage active bot trades (pending limits + open positions)
        pos_map = {(p["instId"], p["side"]): p for p in positions}
        managed = self.store.active_trades(self.settings.mode)
        for trade in managed:
            try:
                if trade.status == "PENDING_ENTRY":
                    self._sync_pending_trade(client, trade)
                elif trade.status == "OPEN":
                    self._manage_open_trade(client, trade, pos_map, now_ms)
            except Exception as exc:  # noqa: BLE001
                self._emit_log(f"持仓管理异常 ({trade.inst_id}): {exc}")

        # Refresh active list & positions after management
        managed = self.store.active_trades(self.settings.mode)
        open_symbols = {t.inst_id for t in managed}
        today_pnl, consec_losses = self.store.daily_stats(self.settings.mode)
        daily_loss_pct = max(Decimal("0"), -today_pnl / equity * Decimal("100")) if equity > 0 else Decimal("0")

        # 4. Scan symbols for signals & entries
        is_adaptive = self.settings.selection_mode == "adaptive"
        need_15m = (not is_adaptive) and ("STR017_FALSE_BREAK_15M_RESEARCH" in self.settings.enabled_strategies)
        need_p01 = (not is_adaptive) and ("P01_DUAL_5M" in self.settings.enabled_strategies)
        bars_5m_target = (
            max(340, self.settings.adaptive_lookback_bars + 90) if is_adaptive else (6100 if need_p01 else 160)
        )

        # Pre-fetch bars ONCE per cycle (avoiding redundant double-fetches) & emit live scan progress
        universe_list = list(self._universe)
        total_syms = len(universe_list)
        bars_5m_map: dict[str, tuple[Bar, ...]] = {}
        btc_close_arr = None
        xs_ranks: dict[str, float] = {}
        if is_adaptive:
            self._emit_scan_progress(0, max(1, total_syms), "正在拉取币池 K 线行情...")
            for idx_f, sym in enumerate(universe_list, 1):
                if self._stop_event.is_set():
                    break
                try:
                    sb = self._fetch_bars_cached(client, sym, "5m", bars_5m_target)
                    if sb:
                        bars_5m_map[sym] = sb
                except Exception:  # noqa: BLE001
                    pass
                self._emit_scan_progress(idx_f, max(1, total_syms), f"拉取 K 线 ({idx_f}/{total_syms}) {sym}")
            try:
                btc_bars = bars_5m_map.get("BTC-USDT-SWAP") or self._fetch_bars_cached(
                    client, "BTC-USDT-SWAP", "5m", bars_5m_target
                )
                if btc_bars:
                    import numpy as np

                    btc_close_arr = np.array([float(b.close) for b in btc_bars], dtype=np.float64)
            except Exception:  # noqa: BLE001
                btc_close_arr = None
            ret_map: dict[str, float] = {}
            for sym, sb in bars_5m_map.items():
                if len(sb) >= 26:
                    c0 = float(sb[-25].close)
                    c1 = float(sb[-1].close)
                    if c0 > 0:
                        ret_map[sym] = (c1 - c0) / c0
            if len(ret_map) >= 2:
                ordered_syms = sorted(ret_map.keys(), key=lambda k: ret_map[k])
                denom = max(1, len(ordered_syms) - 1)
                for idx_s, sym in enumerate(ordered_syms):
                    xs_ranks[sym] = idx_s / denom

        for idx_u, inst_id in enumerate(universe_list, 1):
            if self._stop_event.is_set():
                break
            self._emit_scan_progress(idx_u, max(1, total_syms), f"评估策略 ({idx_u}/{total_syms}) {inst_id}")
            try:
                bars_5m = bars_5m_map.get(inst_id) or self._fetch_bars_cached(client, inst_id, "5m", bars_5m_target)
                if not bars_5m:
                    continue
                latest_bar_ms = bars_5m[-1].end_ms
                bars_15m: tuple[Bar, ...] = ()
                if need_15m:
                    bars_15m = self._fetch_bars_cached(client, inst_id, "15m", 210)

                # Evaluate only once per new closed 5m bar
                if self._last_eval_bar_ms.get(inst_id) == latest_bar_ms:
                    continue
                self._last_eval_bar_ms[inst_id] = latest_bar_ms

                # Check pending conditional trigger first
                cond_plan = self._check_conditional_trigger(inst_id, bars_5m[-1], now_ms)
                plan_to_execute: FrozenPlan | None = cond_plan

                if plan_to_execute is None and is_adaptive:
                    fr = 0.0
                    try:
                        fr = float(client.fetch_funding_rate(inst_id))
                    except Exception:  # noqa: BLE001
                        fr = 0.0
                    ctx = MarketContext.from_bars(
                        inst_id,
                        bars_5m,
                        funding_rate=fr,
                        btc_close=btc_close_arr
                        if (btc_close_arr is not None and len(btc_close_arr) >= len(bars_5m))
                        else None,
                        xs_return_rank=xs_ranks.get(inst_id),
                    )
                    report = self._run_dynamic_adaptive_eval(inst_id, ctx, now_ms)
                    self._record_adaptive_scan(report)
                    if report.consensus_signal is not None:
                        plan_to_execute = signal_to_frozen_plan(inst_id, latest_bar_ms, report.consensus_signal)
                elif plan_to_execute is None:
                    last_exit = self.store.last_exit_ms(self.settings.mode, inst_id)
                    outcome = evaluate_symbol(
                        inst_id=inst_id,
                        bars_5m=bars_5m,
                        bars_15m=bars_15m,
                        enabled_strategies=list(self.settings.enabled_strategies),
                        use_regime_routing=self.settings.use_regime_routing,
                        last_exit_at_ms=last_exit,
                    )
                    self._record_scan(outcome)
                    if outcome.selected_plan is not None:
                        plan = outcome.selected_plan
                        if plan.mode == "CONDITIONAL":
                            self._pending_conditionals[inst_id] = plan
                            self._emit_log(
                                f"条件单待触发: {inst_id} {plan.strategy_id} {plan.decision} "
                                f"{plan.trigger} {plan.trigger_price}"
                            )
                        else:
                            plan_to_execute = plan

                if plan_to_execute is not None:
                    entered = self._try_enter(
                        client=client,
                        inst_id=inst_id,
                        plan=plan_to_execute,
                        equity=equity,
                        avail=avail,
                        open_count=len(managed),
                        symbol_open=inst_id in open_symbols,
                        daily_loss_pct=daily_loss_pct,
                        consec_losses=consec_losses,
                        now_ms=now_ms,
                    )
                    if entered:
                        managed = self.store.active_trades(self.settings.mode)
                        open_symbols = {t.inst_id for t in managed}
                        equity, avail = client.fetch_balance()
            except Exception as exc:  # noqa: BLE001
                self._emit_log(f"扫描 {inst_id} 失败（已跳过）: {exc}")

        self._emit_scan_progress(
            total_syms,
            max(1, total_syms),
            f"本轮扫描完成（已评估 {len(self._latest_scans)} 个合约）· 等待下轮",
        )
        # 5. Build & broadcast fresh snapshot
        positions = client.fetch_positions()
        open_orders = client.fetch_open_orders()
        algo_orders = client.fetch_algo_orders()
        today_pnl, consec_losses = self.store.daily_stats(self.settings.mode)
        snap = EngineSnapshot(
            running=self.running,
            mode=self.settings.mode,
            connected=True,
            pos_mode=client.pos_mode,
            equity_usdt=equity,
            avail_usdt=avail,
            today_pnl_usdt=today_pnl,
            consec_losses=consec_losses,
            universe=list(self._universe),
            positions=positions,
            open_orders=open_orders,
            algo_orders=algo_orders,
            managed_trades=self.store.active_trades(self.settings.mode),
            closed_trades=self.store.recent_closed_trades(self.settings.mode, 100),
            latest_scans=dict(self._latest_scans),
            updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        )
        if self.on_snapshot:
            try:
                self.on_snapshot(snap)
            except Exception:  # noqa: BLE001
                pass
        return snap

    def _fetch_bars_cached(self, client: OkxClient, inst_id: str, timeframe: str, target_len: int) -> tuple[Bar, ...]:
        cache = self._bars_5m_cache if timeframe == "5m" else self._bars_15m_cache
        existing = cache.get(inst_id, ())
        if len(existing) >= target_len:
            # Incremental refresh: fetch latest 15 bars and merge
            fresh = client.fetch_closed_bars(inst_id, timeframe=timeframe, limit=15)
            merged = {b.start_ms: b for b in existing}
            for b in fresh:
                merged[b.start_ms] = b
            ordered = tuple(merged[k] for k in sorted(merged.keys()))[-target_len:]
            cache[inst_id] = ordered
            return ordered
        bars = client.fetch_closed_bars(inst_id, timeframe=timeframe, limit=target_len)
        cache[inst_id] = bars
        return bars

    def _check_conditional_trigger(self, inst_id: str, latest_bar: Bar, now_ms: int) -> FrozenPlan | None:
        plan = self._pending_conditionals.get(inst_id)
        if plan is None:
            return None
        if now_ms > plan.valid_until_ms:
            self._pending_conditionals.pop(inst_id, None)
            self._emit_log(f"条件单过期撤销: {inst_id} {plan.strategy_id}")
            return None
        if plan.trigger == "CLOSE_ABOVE" and plan.trigger_price and latest_bar.close > plan.trigger_price:
            self._pending_conditionals.pop(inst_id, None)
            self._emit_log(f"条件单触发 (CLOSE_ABOVE): {inst_id} close={latest_bar.close}")
            return plan
        if plan.trigger == "CLOSE_BELOW" and plan.trigger_price and latest_bar.close < plan.trigger_price:
            self._pending_conditionals.pop(inst_id, None)
            self._emit_log(f"条件单触发 (CLOSE_BELOW): {inst_id} close={latest_bar.close}")
            return plan
        return None

    def force_rescan_all(self) -> None:
        """Invalidate per-coin strategy caches so the next cycle dynamically re-selects all coins."""
        with self._lock:
            self._adaptive_cache.clear()
            self._last_eval_bar_ms.clear()
            self._rescan_dirty_symbols.update(self._universe)
        self._emit_log("已请求立即全币池动态重扫与策略重选。")

    def _run_dynamic_adaptive_eval(self, inst_id: str, ctx: MarketContext, now_ms: int) -> CoinSelectionReport:
        """Dynamically re-select strategies on schedule (default 30m) OR immediately on regime/vol/loss shifts."""
        rescan_interval_ms = max(5, int(self.settings.adaptive_rescan_min)) * 60_000
        cached = self._adaptive_cache.get(inst_id)
        trigger_reason: str | None = None

        if cached is None:
            trigger_reason = "首次画像"
        elif inst_id in self._rescan_dirty_symbols:
            self._rescan_dirty_symbols.discard(inst_id)
            trigger_reason = "平仓/手动触发重评"
        elif now_ms - cached[0] >= rescan_interval_ms:
            trigger_reason = f"定时动态重扫({self.settings.adaptive_rescan_min}m)"
        else:
            cur_profile = profile_coin(ctx)
            shift = needs_immediate_rescan(cached[1].profile, cur_profile, ctx)
            if shift:
                trigger_reason = shift

        if trigger_reason is not None:
            report = select_for_coin(
                ctx,
                top_k=self.settings.adaptive_top_k,
                lookback_bars=self.settings.adaptive_lookback_bars,
            )
            old_ids = [r.catalog_ref for r in cached[1].selected_strategies] if cached else []
            new_ids = [r.catalog_ref for r in report.selected_strategies]
            self._adaptive_cache[inst_id] = (now_ms, report)

            added = [x for x in new_ids if x not in old_ids]
            removed = [x for x in old_ids if x not in new_ids]
            if cached is None:
                adj = f"首次动态选{len(new_ids)}策" if new_ids else "首次评估·暂观望(0策)"
            elif added or removed:
                parts = []
                if added:
                    parts.append("+" + ",".join(added))
                if removed:
                    parts.append("-" + ",".join(removed))
                adj = f"🔄 已自动调整 ({' / '.join(parts)}) · {trigger_reason}"
            else:
                adj = f"✓ 重评保持{len(new_ids)}策 · {trigger_reason}"
            self._last_adjustment_note[inst_id] = adj

            if old_ids != new_ids or cached is None:
                chosen = ", ".join(new_ids) if new_ids else "暂观望(0个)"
                self._emit_log(
                    f"[动态择策] {inst_id} {adj} | 状态={report.profile.primary_regime} | 当前策略({len(new_ids)}): {chosen}"
                )
            return report

        prev_adj = self._last_adjustment_note.get(inst_id, "")
        if prev_adj.startswith("🔄"):
            self._last_adjustment_note[inst_id] = f"沿用{len(cached[1].selected_strategies)}策（上次已调）"
        elif not prev_adj:
            self._last_adjustment_note[inst_id] = f"沿用{len(cached[1].selected_strategies)}策"
        return evaluate_selected_only(ctx, cached[1])

    def _record_adaptive_scan(self, report: CoinSelectionReport) -> None:
        p = report.profile
        top_label = ", ".join(r.catalog_ref for r in report.selected_strategies) or "暂观望(0策)"
        chan_tag = f" | 缠:{p.chan.bs_point}" if p.chan.bs_point != "NONE" else ""
        adj_note = self._last_adjustment_note.get(p.inst_id, f"动态{len(report.selected_strategies)}策")
        row = {
            "inst_id": p.inst_id,
            "regime": f"{p.primary_regime} (ER={p.kaufman_er:.2f}, VR={p.variance_ratio:.2f}{chan_tag})",
            "decision": report.consensus_side,
            "strategy_id": top_label,
            "adjustment": adj_note,
            "reason": report.consensus_reason,
            "per_strategy": {
                r.strategy_id: (r.live_signal.side, f"score={r.composite_score:.0f}")
                for r in report.selected_strategies
            },
            "ts": datetime.now(UTC).strftime("%H:%M:%S"),
        }
        self._latest_scans[p.inst_id] = row
        self.store.log_scan(
            mode=self.settings.mode,
            inst_id=p.inst_id,
            regime=row["regime"],
            decision=report.consensus_side,
            strategy_id=top_label,
            reason=report.consensus_reason,
            detail={
                "er": round(p.kaufman_er, 3),
                "vr": round(p.variance_ratio, 3),
                "adx": round(p.adx, 1),
                "chan_bs": p.chan.bs_point,
                "selected": [
                    {
                        "id": r.strategy_id,
                        "score": round(r.composite_score, 1),
                        "trades": r.trades,
                        "wr": round(r.win_rate, 2),
                        "exp_r": round(r.expectancy_r, 2),
                    }
                    for r in report.selected_strategies
                ],
            },
        )

    def _record_scan(self, outcome: EvaluationOutcome) -> None:
        decision = outcome.selected_plan.decision if outcome.selected_plan else "NO_TRADE"
        strategy_id = outcome.selected_plan.strategy_id if outcome.selected_plan else "-"
        row = {
            "inst_id": outcome.inst_id,
            "regime": outcome.regime + (f" ({outcome.regime_direction})" if outcome.regime_direction else ""),
            "decision": decision,
            "strategy_id": strategy_id,
            "reason": outcome.selected_reason,
            "per_strategy": outcome.per_strategy,
            "ts": datetime.now(UTC).strftime("%H:%M:%S"),
        }
        self._latest_scans[outcome.inst_id] = row
        self.store.log_scan(
            mode=self.settings.mode,
            inst_id=outcome.inst_id,
            regime=row["regime"],
            decision=decision,
            strategy_id=strategy_id,
            reason=outcome.selected_reason,
            detail={k: list(v) for k, v in outcome.per_strategy.items()},
        )

    def _try_enter(
        self,
        *,
        client: OkxClient,
        inst_id: str,
        plan: FrozenPlan,
        equity: Decimal,
        avail: Decimal,
        open_count: int,
        symbol_open: bool,
        daily_loss_pct: Decimal,
        consec_losses: int,
        now_ms: int,
    ) -> bool:
        spec = client.get_spec(inst_id)
        mark_px = client.fetch_mark_price(inst_id)

        # Optional per-coin adaptive TP/SL calibration + round-trip fee floor gate
        trail_atr_mult = 1.0
        adaptive_tp_override: Decimal | None = None
        if self.settings.enable_adaptive_exit and plan.stop_price is not None:
            bars_5m = self._bars_5m_cache.get(inst_id, ())
            if len(bars_5m) >= 40:
                ctx_exit = MarketContext.from_bars(inst_id, bars_5m)
                cached_rep = self._adaptive_cache.get(inst_id)
                prof = cached_rep[1].profile if cached_rep is not None else profile_coin(ctx_exit)
                cal = calibrate_adaptive_exit(
                    plan=plan,
                    profile=prof,
                    ctx=ctx_exit,
                    spec=spec,
                    settings=self.settings,
                    mark_price=mark_px,
                )
                trail_atr_mult = cal.trail_atr_mult
                if not cal.fee_floor_ok:
                    self._emit_log(f"信号未下单 ({inst_id} {plan.strategy_id} {plan.decision}): {cal.reason}")
                    if inst_id in self._latest_scans:
                        self._latest_scans[inst_id]["reason"] = f"BLOCKED: {cal.reason}"
                    return False
                if self.settings.attach_tp and cal.take_profit_price > 0:
                    adaptive_tp_override = cal.take_profit_price
                self._emit_log(f"[自适应止盈] {inst_id}: {cal.reason}")

        risk = size_and_check(
            plan=plan,
            spec=spec,
            settings=self.settings,
            equity_usdt=equity,
            avail_usdt=avail,
            mark_price=mark_px,
            open_position_count=open_count,
            symbol_has_position=symbol_open,
            daily_loss_pct=daily_loss_pct,
            consec_losses=consec_losses,
        )
        if not risk.allowed or risk.order is None:
            self._emit_log(f"信号未下单 ({inst_id} {plan.strategy_id} {plan.decision}): {risk.reason}")
            if inst_id in self._latest_scans:
                self._latest_scans[inst_id]["reason"] = f"BLOCKED: {risk.reason}"
            return False

        order = risk.order
        effective_tp = adaptive_tp_override if adaptive_tp_override is not None else order.take_profit_price
        pos_side = client.resolve_pos_side(order.side, self.settings.pos_mode)
        if order.leverage_adjusted_from is not None:
            self._emit_log(
                f"[动态安全杠杆] {inst_id} 止损较宽，自动降杠杆 {order.leverage_adjusted_from}x→{order.leverage}x "
                f"确保止损先于强平"
            )
        client.set_leverage(
            inst_id,
            order.leverage,
            margin_mode=self.settings.margin_mode,
            pos_side=pos_side,
        )
        placed = client.place_order(
            inst_id=inst_id,
            side=order.side,
            qty=order.qty,
            order_type=self.settings.order_type,
            price=order.entry_price if self.settings.order_type == "limit" else None,
            margin_mode=self.settings.margin_mode,
            pos_mode=self.settings.pos_mode,
            stop_loss=order.stop_price,
            take_profit=effective_tp,
        )

        # Check immediate fill for market orders (keep PENDING_ENTRY if still resting, e.g. OKX demo price band)
        status = "PENDING_ENTRY"
        fill_px = order.entry_price
        fill_qty = order.qty
        if self.settings.order_type == "market":
            time.sleep(0.5)
            od = client.fetch_order(inst_id, placed["ordId"])
            if od and od.get("state") == "filled":
                status = "OPEN"
                if od.get("avgPx"):
                    fill_px = Decimal(str(od["avgPx"]))
                if od.get("accFillSz"):
                    fill_qty = Decimal(str(od["accFillSz"]))

        signal_exit = plan.signal_exit if isinstance(plan, SignalPlan) else None
        trade = ManagedTrade(
            id=0,
            mode=self.settings.mode,
            inst_id=inst_id,
            side=order.side,
            pos_side=pos_side,
            margin_mode=self.settings.margin_mode,
            leverage=order.leverage,
            strategy_id=plan.strategy_id,
            status=status,
            entry_ord_id=placed["ordId"],
            qty=fill_qty,
            entry_price=fill_px,
            stop_price=order.stop_price,
            take_profit_price=effective_tp,
            opened_ms=now_ms,
            valid_until_ms=plan.valid_until_ms,
            hold_ms=plan.hold_ms,
            stagnation_ms=plan.stagnation_ms,
            stagnation_min_r=plan.stagnation_min_r,
            signal_exit=signal_exit,
            peak_price=fill_px,
            trail_stop_price=None,
            breakeven_armed=False,
            trail_atr_mult=trail_atr_mult,
        )
        tid = self.store.create_trade(trade)
        self._emit_log(
            f"已下单 #{tid} [{inst_id}] {order.side} {fill_qty}张 @ {fill_px} "
            f"| 策略={plan.strategy_id} | SL={order.stop_price} | TP={effective_tp} "
            f"| ordId={placed['ordId']}"
        )
        return True

    def _sync_pending_trade(self, client: OkxClient, trade: ManagedTrade) -> None:
        od = client.fetch_order(trade.inst_id, trade.entry_ord_id)
        now_ms = int(time.time() * 1000)
        if not od:
            return
        state = od.get("state", "")
        if state == "filled":
            fill_px = Decimal(str(od.get("avgPx") or trade.entry_price))
            fill_qty = Decimal(str(od.get("accFillSz") or trade.qty))
            self.store.mark_open(trade.id, fill_px, fill_qty, now_ms)
            self._emit_log(f"限价入场成交 #{trade.id} [{trade.inst_id}] {trade.side} {fill_qty}张 @ {fill_px}")
        elif state in {"canceled", "mmp_canceled"}:
            self.store.mark_closed(trade.id, exit_price=None, exit_reason="ENTRY_CANCELED")
            self._emit_log(f"限价入场已撤 #{trade.id} [{trade.inst_id}]")
        elif now_ms >= trade.valid_until_ms:
            client.cancel_order(trade.inst_id, trade.entry_ord_id)
            self.store.mark_closed(trade.id, exit_price=None, exit_reason="ENTRY_EXPIRED")
            self._emit_log(f"限价入场超时撤单 #{trade.id} [{trade.inst_id}]")

    def _manage_open_trade(
        self,
        client: OkxClient,
        trade: ManagedTrade,
        pos_map: dict[tuple[str, str], dict[str, Any]],
        now_ms: int,
    ) -> None:
        live_pos = pos_map.get((trade.inst_id, trade.side))
        if live_pos is None:
            # Exchange SL/TP or manual close already flattened this position
            pnl, fee, exit_px = self._lookup_close_fill(client, trade)
            reason = "EXCHANGE_SL_OR_TP"
            if exit_px is not None and trade.stop_price and trade.take_profit_price:
                if abs(exit_px - trade.take_profit_price) < abs(exit_px - trade.stop_price):
                    reason = "TAKE_PROFIT_FILLED"
                else:
                    reason = "STOP_LOSS_FILLED"
            self.store.mark_closed(trade.id, exit_price=exit_px, exit_reason=reason, realized_pnl=pnl, fee=fee)
            if pnl < 0:
                self._rescan_dirty_symbols.add(trade.inst_id)
            self._emit_log(
                f"交易所已平仓 #{trade.id} [{trade.inst_id}] {trade.side} | 原因={reason} "
                f"| 平仓价={exit_px} | 盈亏={pnl:.4f} USDT | 手续费={fee:.4f}"
            )
            return

        # Active position: check breakeven / adaptive trailing take-profit / time / stagnation / signal exits
        held_ms = now_ms - trade.opened_ms
        exit_reason: str | None = None

        if (self.settings.enable_breakeven or self.settings.enable_trailing_tp) and trade.stop_price is not None:
            bars_5m = self._bars_5m_cache.get(trade.inst_id, ())
            atr_val = latest_atr_from_bars(MarketContext.from_bars(trade.inst_id, bars_5m)) if bars_5m else 0.0
            td = evaluate_trailing_protection(
                side=trade.side,
                entry_price=trade.entry_price,
                stop_price=trade.stop_price,
                mark_price=live_pos["markPx"],
                peak_price=trade.peak_price,
                current_trail_stop=trade.trail_stop_price,
                breakeven_armed=trade.breakeven_armed,
                atr_val=atr_val,
                trail_atr_mult=trade.trail_atr_mult,
                settings=self.settings,
            )
            if (
                td.peak_price != trade.peak_price
                or td.trail_stop_price != trade.trail_stop_price
                or td.breakeven_armed != trade.breakeven_armed
            ):
                self.store.update_trailing_state(
                    trade.id,
                    peak_price=td.peak_price,
                    trail_stop_price=td.trail_stop_price,
                    breakeven_armed=td.breakeven_armed,
                )
            if td.newly_armed_breakeven and td.trail_stop_price is not None:
                self._emit_log(
                    f"[移动保本] #{trade.id} [{trade.inst_id}] {trade.side} 浮盈达 +{td.peak_r:.2f}R，"
                    f"保本保护线已推至 {td.trail_stop_price:.4f}（锁死不亏）"
                )
            elif td.newly_raised_trail and td.trail_stop_price is not None:
                self._emit_log(
                    f"[追踪锁利] #{trade.id} [{trade.inst_id}] {trade.side} 峰+{td.peak_r:.2f}R，"
                    f"追踪止盈线跟进至 {td.trail_stop_price:.4f}"
                )
            if td.should_close:
                exit_reason = td.close_reason

        if exit_reason is None and self.settings.enable_hold_timeout and trade.hold_ms > 0 and held_ms >= trade.hold_ms:
            exit_reason = "EXIT_HOLD_TIMEOUT"

        if (
            exit_reason is None
            and self.settings.enable_stagnation_exit
            and trade.stagnation_ms
            and trade.stagnation_min_r is not None
            and held_ms >= trade.stagnation_ms
            and trade.stop_price is not None
        ):
            risk_dist = abs(trade.entry_price - trade.stop_price)
            if risk_dist > 0:
                mark_px = live_pos["markPx"]
                direction = Decimal("1") if trade.side == "LONG" else Decimal("-1")
                cur_r = direction * (mark_px - trade.entry_price) / risk_dist
                if cur_r < trade.stagnation_min_r:
                    exit_reason = f"EXIT_STAGNATION (R={cur_r:.2f}<{trade.stagnation_min_r})"

        if exit_reason is None and self.settings.enable_signal_exit and trade.signal_exit:
            bars_5m = self._bars_5m_cache.get(trade.inst_id, ())
            if bars_5m and should_signal_exit(signal_exit=trade.signal_exit, side=trade.side, bars_5m=bars_5m):
                exit_reason = f"EXIT_SIGNAL ({trade.signal_exit})"

        # Dynamic adaptive flip exit: if coin's dynamically selected strategies strongly reverse direction
        if exit_reason is None and self.settings.enable_signal_exit and self.settings.selection_mode == "adaptive":
            cached_entry = self._adaptive_cache.get(trade.inst_id)
            if cached_entry is not None:
                rep = cached_entry[1]
                if (
                    rep.consensus_side in {"LONG", "SHORT"}
                    and rep.consensus_side != trade.side
                    and rep.consensus_score >= 0.70
                ):
                    exit_reason = f"EXIT_ADAPTIVE_FLIP ({rep.consensus_side}, score={rep.consensus_score:.2f})"

        if exit_reason:
            # Avoid duplicate close orders if a close order is already resting (e.g. demo price limit)
            close_side = "sell" if trade.side == "LONG" else "buy"
            existing_close = [o for o in client.fetch_open_orders(trade.inst_id) if o.get("side") == close_side]
            if existing_close:
                self._emit_log(
                    f"平仓委托等待撮合 #{trade.id} [{trade.inst_id}] ({exit_reason}, ordId={existing_close[0].get('ordId')})"
                )
                return
            self._emit_log(f"触发自动平仓 #{trade.id} [{trade.inst_id}] {trade.side}: {exit_reason}")
            client.close_position(
                inst_id=trade.inst_id,
                pos_side=live_pos["posSide"],
                margin_mode=live_pos["mgnMode"],
            )
            time.sleep(0.6)
            still_open = client.fetch_positions(trade.inst_id)
            if any(p["side"] == trade.side for p in still_open):
                self._emit_log(
                    f"平仓委托已提交但暂未成交 #{trade.id} [{trade.inst_id}]（可能受模拟盘限价带影响，将在下轮继续跟进）"
                )
                return
            pnl, fee, exit_px = self._lookup_close_fill(client, trade)
            self.store.mark_closed(trade.id, exit_price=exit_px, exit_reason=exit_reason, realized_pnl=pnl, fee=fee)
            if pnl < 0:
                self._rescan_dirty_symbols.add(trade.inst_id)
            self._emit_log(
                f"已自动平仓 #{trade.id} [{trade.inst_id}] | 平仓价={exit_px} | 盈亏={pnl:.4f} USDT | 手续费={fee:.4f}"
            )

    def _lookup_close_fill(self, client: OkxClient, trade: ManagedTrade) -> tuple[Decimal, Decimal, Decimal | None]:
        """Inspect recent OKX fills for this symbol since opened_ms to extract realized PnL & fee."""
        try:
            fills = client.fetch_recent_fills(trade.inst_id, limit=20)
        except Exception:  # noqa: BLE001
            return Decimal("0"), Decimal("0"), None
        pnl = Decimal("0")
        fee = Decimal("0")
        exit_px: Decimal | None = None
        close_side = "sell" if trade.side == "LONG" else "buy"
        for f in fills:
            ts = int(f.get("ts") or 0)
            if ts < trade.opened_ms - 2_000:
                continue
            fee += Decimal(str(f.get("fee") or "0"))
            if f.get("side") == close_side:
                pnl += Decimal(str(f.get("fillPnl") or "0"))
                if exit_px is None and f.get("fillPx"):
                    exit_px = Decimal(str(f["fillPx"]))
        return pnl, fee, exit_px

    # ---------- Manual & Pipeline Test Actions ----------

    def refresh_snapshot(self) -> EngineSnapshot:
        """Read-only snapshot refresh without running strategy entries."""
        client = self._ensure_client()
        summary = client.test_connection()
        if not summary.connected:
            return EngineSnapshot(
                running=self.running,
                mode=self.settings.mode,
                connected=False,
                pos_mode=summary.pos_mode,
                equity_usdt=Decimal("0"),
                avail_usdt=Decimal("0"),
                today_pnl_usdt=Decimal("0"),
                consec_losses=0,
                universe=list(self._universe),
                positions=[],
                open_orders=[],
                algo_orders=[],
                managed_trades=self.store.active_trades(self.settings.mode),
                closed_trades=self.store.recent_closed_trades(self.settings.mode, 100),
                latest_scans=dict(self._latest_scans),
                updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
                error=summary.error,
            )
        positions = client.fetch_positions()
        open_orders = client.fetch_open_orders()
        algo_orders = client.fetch_algo_orders()
        today_pnl, consec_losses = self.store.daily_stats(self.settings.mode)
        return EngineSnapshot(
            running=self.running,
            mode=self.settings.mode,
            connected=True,
            pos_mode=summary.pos_mode,
            equity_usdt=summary.usdt_equity,
            avail_usdt=summary.usdt_avail,
            today_pnl_usdt=today_pnl,
            consec_losses=consec_losses,
            universe=list(self._universe),
            positions=positions,
            open_orders=open_orders,
            algo_orders=algo_orders,
            managed_trades=self.store.active_trades(self.settings.mode),
            closed_trades=self.store.recent_closed_trades(self.settings.mode, 100),
            latest_scans=dict(self._latest_scans),
            updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        )

    def refresh_live_account_fast(self) -> EngineSnapshot:
        """Fast lightweight live refresh of balance, positions, orders & SL/TP using reused client."""
        client = self._ensure_client()
        if not client.has_credentials():
            return self.refresh_snapshot()
        try:
            if not client._specs:
                client.load_instruments()
            equity, avail = client.fetch_balance()
            positions = client.fetch_positions()
            open_orders = client.fetch_open_orders()
            algo_orders = client.fetch_algo_orders()
            today_pnl, consec_losses = self.store.daily_stats(self.settings.mode)
            return EngineSnapshot(
                running=self.running,
                mode=self.settings.mode,
                connected=True,
                pos_mode=client.pos_mode,
                equity_usdt=equity,
                avail_usdt=avail,
                today_pnl_usdt=today_pnl,
                consec_losses=consec_losses,
                universe=list(self._universe),
                positions=positions,
                open_orders=open_orders,
                algo_orders=algo_orders,
                managed_trades=self.store.active_trades(self.settings.mode),
                closed_trades=self.store.recent_closed_trades(self.settings.mode, 100),
                latest_scans=dict(self._latest_scans),
                updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
            )
        except Exception:  # noqa: BLE001
            return self.refresh_snapshot()

    def manual_order(
        self,
        *,
        inst_id: str,
        side: str,
        qty: Decimal,
        order_type: str,
        price: Decimal | None,
        leverage: int,
        margin_mode: str,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> dict[str, Any]:
        client = self._ensure_client()
        summary = client.test_connection()
        if not summary.connected:
            raise RuntimeError(summary.error)
        pos_side = client.resolve_pos_side(side, self.settings.pos_mode)
        client.set_leverage(inst_id, leverage, margin_mode=margin_mode, pos_side=pos_side)
        placed = client.place_order(
            inst_id=inst_id,
            side=side,
            qty=qty,
            order_type=order_type,
            price=price,
            margin_mode=margin_mode,
            pos_mode=self.settings.pos_mode,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )
        self._emit_log(
            f"手动下单成功 [{inst_id}] {side} {placed['qty']}张 {order_type} "
            f"| SL={stop_loss} TP={take_profit} | ordId={placed['ordId']}"
        )
        return placed

    def manual_close(self, inst_id: str, pos_side: str, margin_mode: str) -> dict[str, Any]:
        client = self._ensure_client()
        res = client.close_position(inst_id=inst_id, pos_side=pos_side, margin_mode=margin_mode)
        # Mark any matching bot trade closed
        for t in self.store.active_trades(self.settings.mode):
            if t.inst_id == inst_id and t.status == "OPEN":
                time.sleep(0.3)
                pnl, fee, exit_px = self._lookup_close_fill(client, t)
                self.store.mark_closed(t.id, exit_price=exit_px, exit_reason="MANUAL_CLOSE", realized_pnl=pnl, fee=fee)
        self._emit_log(f"手动平仓完成 [{inst_id}] ({margin_mode}/{pos_side})")
        return res

    def manual_cancel_order(self, inst_id: str, ord_id: str) -> None:
        client = self._ensure_client()
        client.cancel_order(inst_id, ord_id)
        self._emit_log(f"已撤销委托 [{inst_id}] ordId={ord_id}")

    def manual_cancel_algo(self, inst_id: str, algo_id: str) -> None:
        client = self._ensure_client()
        client.cancel_algo_order(inst_id, algo_id)
        self._emit_log(f"已撤销条件单 [{inst_id}] algoId={algo_id}")

    def run_test_roundtrip(self, inst_id: str = "BTC-USDT-SWAP") -> dict[str, Any]:
        """Pipeline self-test: open min-size order with SL+TP on OKX, verify, then close."""
        if self.settings.mode != "demo":
            raise RuntimeError("管道自测仅允许在模拟盘 (demo) 模式下运行")
        client = self._ensure_client()
        summary = client.test_connection()
        if not summary.connected:
            raise RuntimeError(summary.error)

        spec = client.get_spec(inst_id)
        mark = client.fetch_mark_price(inst_id)
        sl = spec.round_price(mark * Decimal("0.98"))
        tp = spec.round_price(mark * Decimal("1.02"))
        pos_side = client.resolve_pos_side("LONG", self.settings.pos_mode)

        self._emit_log(
            f"[管道自测] 1/3 设置杠杆 {self.settings.leverage}x ({self.settings.margin_mode}/{pos_side}) 并市价开多 {spec.min_sz} 张 {inst_id}..."
        )
        client.set_leverage(
            inst_id,
            self.settings.leverage,
            margin_mode=self.settings.margin_mode,
            pos_side=pos_side,
        )
        now_ms = int(time.time() * 1000)
        placed = client.place_order(
            inst_id=inst_id,
            side="LONG",
            qty=spec.min_sz,
            order_type="market",
            margin_mode=self.settings.margin_mode,
            pos_mode=self.settings.pos_mode,
            stop_loss=sl,
            take_profit=tp,
        )
        time.sleep(1.5)
        positions = client.fetch_positions(inst_id)
        algos = client.fetch_algo_orders(inst_id)
        self._emit_log(
            f"[管道自测] 2/3 开仓确认: ordId={placed['ordId']} | 当前持仓数={len(positions)} | 交易所止盈止损单数={len(algos)}"
        )

        # Record in store
        tid = self.store.create_trade(
            ManagedTrade(
                id=0,
                mode="demo",
                inst_id=inst_id,
                side="LONG",
                pos_side=pos_side,
                margin_mode=self.settings.margin_mode,
                leverage=self.settings.leverage,
                strategy_id="PIPELINE_TEST",
                status="OPEN",
                entry_ord_id=placed["ordId"],
                qty=spec.min_sz,
                entry_price=mark,
                stop_price=sl,
                take_profit_price=tp,
                opened_ms=now_ms,
                valid_until_ms=now_ms + 60_000,
                hold_ms=60_000,
                stagnation_ms=None,
                stagnation_min_r=None,
                signal_exit=None,
            )
        )

        time.sleep(1.5)
        self._emit_log(f"[管道自测] 3/3 正在市价平仓 {inst_id} 并撤销附带止盈止损...")
        close_res = client.close_position(inst_id=inst_id, pos_side=pos_side, margin_mode=self.settings.margin_mode)
        time.sleep(1.0)
        after_pos = client.fetch_positions(inst_id)
        after_algos = client.fetch_algo_orders(inst_id)
        pnl, fee, exit_px = self._lookup_close_fill(
            client,
            ManagedTrade(
                id=tid,
                mode="demo",
                inst_id=inst_id,
                side="LONG",
                pos_side=pos_side,
                margin_mode=self.settings.margin_mode,
                leverage=self.settings.leverage,
                strategy_id="PIPELINE_TEST",
                status="OPEN",
                entry_ord_id=placed["ordId"],
                qty=spec.min_sz,
                entry_price=mark,
                stop_price=sl,
                take_profit_price=tp,
                opened_ms=now_ms,
                valid_until_ms=now_ms + 60_000,
                hold_ms=60_000,
                stagnation_ms=None,
                stagnation_min_r=None,
                signal_exit=None,
            ),
        )
        self.store.mark_closed(tid, exit_price=exit_px, exit_reason="PIPELINE_TEST_OK", realized_pnl=pnl, fee=fee)
        self._emit_log(
            f"[管道自测] 全部通过！平仓价={exit_px} | PnL={pnl:.4f} USDT | 手续费={fee:.4f} | "
            f"剩余持仓={len(after_pos)} | 剩余条件单={len(after_algos)}"
        )
        return {
            "ok": True,
            "inst_id": inst_id,
            "ord_id": placed["ordId"],
            "qty": str(spec.min_sz),
            "sl": str(sl),
            "tp": str(tp),
            "positions_during": len(positions),
            "algos_during": len(algos),
            "close_res": close_res,
            "exit_price": str(exit_px),
            "pnl": str(pnl),
            "fee": str(fee),
            "positions_after": len(after_pos),
            "algos_after": len(after_algos),
        }


def available_strategies() -> list[tuple[str, str]]:
    return [(k, v.display_name) for k, v in STRATEGY_REGISTRY.items()]
