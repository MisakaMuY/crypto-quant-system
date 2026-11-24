"""Unified Strategy Analysis page merging Single-Coin Adaptive Selector + 29-Strategy Research Library."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.dialogs import show_notice
from app.expandable import attach_expand_button
from app.info import InfoButton, explained
from app.pages.research import ResearchPage
from app.pages.upgrade_hub import StrategyUpgradeHubWidget
from app.terms_cn import fmt_chan_term, fmt_regime, fmt_side
from app.theme import get_theme_tokens, is_light_theme
from strategies_v2.base import MarketContext
from trader.adaptive_selector import CoinSelectionReport, select_for_coin
from trader.generation_manager import GenerationManager
from trader.okx_client import DEFAULT_ENV_PATH, OkxClient
from trader.trading_modes import (
    DEFAULT_TRADING_MODE_ID,
    LIVE_MODE_OPTIONS,
    apply_mode_to_generation,
    get_trading_mode,
)


class _Sig(QObject):
    done = Signal(int, object)
    fail = Signal(int, str)
    stopped = Signal(int)


class _Job(QRunnable):
    def __init__(self, seq: int, fn, sig: _Sig) -> None:
        super().__init__()
        self.seq, self.fn, self.sig = seq, fn, sig

    def run(self) -> None:
        try:
            res = self.fn()
            if res is None:
                self.sig.stopped.emit(self.seq)
            else:
                self.sig.done.emit(self.seq, res)
        except Exception as exc:  # noqa: BLE001
            self.sig.fail.emit(self.seq, str(exc))


class SelectorLabPage(QWidget):
    """Unified 策略分析 workspace: live selector + strategy research + converged upgrade hub."""

    def __init__(
        self,
        env_path: Path = DEFAULT_ENV_PATH,
        *,
        hub_dir: Path | None = None,
        db_path: Path | None = None,
        settings_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self.env_path = env_path
        self._hub_dir = hub_dir
        self._db_path = db_path
        self._settings_path = settings_path
        self._analysis_seq = 0
        self._cancel_event: threading.Event | None = None
        self._active_client: OkxClient | None = None
        self._sig = _Sig()
        self._sig.done.connect(self._render_report)
        self._sig.fail.connect(self._on_fail)
        self._sig.stopped.connect(self._on_stopped)
        self._build_ui()

    def open_upgrade_hub_tab(self) -> None:
        self.mode_tabs.setCurrentWidget(self.upgrade_hub)
        self.upgrade_hub.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        self.mode_tabs = QTabWidget()

        # ---- Tab 1: Single-Coin Quant Profile & Chan Theory Adaptive Selection ----
        tab_sel = QWidget()
        sel_lay = QVBoxLayout(tab_sel)
        sel_lay.setContentsMargins(10, 10, 10, 10)
        sel_lay.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("TopBar")
        bar_outer = QVBoxLayout(bar)
        bar_outer.setContentsMargins(14, 10, 14, 10)
        bar_outer.setSpacing(6)
        bl = QHBoxLayout()
        bl.setSpacing(10)

        bl.addWidget(QLabel("目标合约"))
        self.cb_symbol = QComboBox()
        self.cb_symbol.setEditable(True)
        self.cb_symbol.addItems(
            [
                "BTC-USDT-SWAP",
                "ETH-USDT-SWAP",
                "SOL-USDT-SWAP",
                "AAVE-USDT-SWAP",
                "NEAR-USDT-SWAP",
                "DOGE-USDT-SWAP",
                "XRP-USDT-SWAP",
                "PEPE-USDT-SWAP",
                "SUI-USDT-SWAP",
            ]
        )
        bl.addWidget(
            explained(
                self.cb_symbol,
                "目标永续合约",
                "选择或手动输入要诊断的 OKX 永续合约，系统会拉取最新 5 分钟 K 线与资金费率。\n"
                "举例：输入 SOL-USDT-SWAP，即可评估当前 SOL 处于趋势还是震荡并给出最适合它的策略组合。",
            )
        )

        bl.addWidget(QLabel("交易模式"))
        self.cb_trading_mode = QComboBox()
        self.cb_trading_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_trading_mode.setMinimumContentsLength(8)
        for m_id, m_lbl in LIVE_MODE_OPTIONS:
            self.cb_trading_mode.addItem(m_lbl, m_id)
        def_idx = self.cb_trading_mode.findData(DEFAULT_TRADING_MODE_ID)
        if def_idx >= 0:
            self.cb_trading_mode.setCurrentIndex(def_idx)
        self.cb_trading_mode.currentIndexChanged.connect(self._on_trading_mode_changed)
        bl.addWidget(
            explained(
                self.cb_trading_mode,
                "分析交易节奏模式",
                "不同模式会自动同步对应的滚动实证窗口与止盈追踪敏感度：\n"
                "• 短线快周转：8h(96根)实证，偏重 20~60 分钟高胜率快出仓；\n"
                "• 标准日内：12h(144根)基准节奏；\n"
                "• 趋势波段：20h(240根)长线过滤，放宽主升浪持仓；\n"
                "• 主流稳健：16h(192根)抬高门槛与手续费过滤。",
            )
        )

        bl.addWidget(QLabel("策略数"))
        self.sp_topk = QSpinBox()
        self.sp_topk.setRange(0, 8)
        self.sp_topk.setSpecialValueText("自动动态")
        self.sp_topk.setValue(0)
        bl.addWidget(
            explained(
                self.sp_topk,
                "自动择策数量上限",
                "0 = 由算法按当前币种状态与滚动实证分动态挑选 0~8 个达标策略；1~8 = 强制固定选取排名前 K 个策略。\n"
                "举例：设为「自动动态」且当前行情杂乱无优势时，可能自动选出 0 个策略以提示空仓观望；设为 3 则必选前 3 名。",
            )
        )

        bl.addWidget(QLabel("滚动实证窗口"))
        self.sp_lookback = QSpinBox()
        self.sp_lookback.setRange(60, 480)
        self.sp_lookback.setSingleStep(48)
        self.sp_lookback.setSuffix(" 根(5m)")
        self.sp_lookback.setValue(144)
        bl.addWidget(
            explained(
                self.sp_lookback,
                "滚动实证回测窗口",
                "用最近多少根 5 分钟 K 线现场回测全部 29 个策略的近期胜率、期望 R 与净收益，作为综合评分的实证权重。\n"
                "举例：默认 144 根 5m K 线 = 最近 12 小时短线行情（更快适应当下节奏）；若想拉长参考可调到 240~360 根。",
            )
        )

        self.btn_run = QPushButton("🔍 分析该币并自动择策")
        self.btn_run.setObjectName("StartBtn")
        self.btn_run.clicked.connect(self._run_analysis)
        bl.addWidget(self.btn_run)

        self.btn_stop = QPushButton("⏹ 停止")
        self.btn_stop.setObjectName("SecondaryButton")
        self.btn_stop.setToolTip("立即中断正在拉取数据或计算中的单币分析任务")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_analysis)
        bl.addWidget(self.btn_stop)
        bl.addStretch(1)
        bar_outer.addLayout(bl)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.lbl_active_gen = QLabel("")
        self.lbl_active_gen.setObjectName("MetricVal")
        row2.addWidget(self.lbl_active_gen)
        self.lbl_mode_hint = QLabel(get_trading_mode(DEFAULT_TRADING_MODE_ID).summary_cn)
        self.lbl_mode_hint.setObjectName("CardBody")
        self.lbl_mode_hint.setWordWrap(True)
        row2.addWidget(self.lbl_mode_hint, 1)
        bar_outer.addLayout(row2)
        sel_lay.addWidget(bar)

        cards = QHBoxLayout()
        g_prof = QGroupBox("币种量化特征画像（ER / 方差比 VR / ADX / 波动 / 资金费率）")
        lp = QVBoxLayout(g_prof)
        prof_hdr = QHBoxLayout()
        prof_hdr.addWidget(
            InfoButton(
                "币种量化特征画像",
                "衡量该币当前更适合顺势、逆势还是震荡：ER (效率比)越接近 1 越单边；VR (方差比) > 1 偏向趋势延续，< 1 偏向均值回归；ADX > 25 表示趋势强。\n"
                "举例：ER=0.48, VR=1.18, ADX=31 → 判定为 TREND (趋势行情)，趋势追踪策略评分会大幅提高。",
                g_prof,
            )
        )
        prof_hdr.addStretch(1)
        lp.addLayout(prof_hdr)
        self.lbl_profile = QLabel("点击上方「分析该币并自动择策」，拉取实时数据计算多维量化特征与 29 策略滚动回测。")
        self.lbl_profile.setWordWrap(True)
        lp.addWidget(self.lbl_profile)
        attach_expand_button(g_prof, title="币种量化特征画像")
        cards.addWidget(g_prof, 1)

        g_chan = QGroupBox("缠论结构识别（包含合并 → 分型 → 严格成笔 → 中枢 → MACD背驰 → 三类买卖点）")
        lc = QVBoxLayout(g_chan)
        chan_hdr = QHBoxLayout()
        chan_hdr.addWidget(
            InfoButton(
                "缠论几何结构与三类买卖点",
                "严格先做 K 线包含合并，再识别顶底分型、严格 5 根成笔、至少三笔重叠中枢 [ZD, ZG] 与 MACD 面积背驰。\n"
                "举例：价格向上突破中枢上沿 ZG 后回踩不破 ZG，即触发 3B (三买) 强看多结构。",
                g_chan,
            )
        )
        chan_hdr.addStretch(1)
        lc.addLayout(chan_hdr)
        self.lbl_chan = QLabel("尚未分析")
        self.lbl_chan.setWordWrap(True)
        lc.addWidget(self.lbl_chan)
        attach_expand_button(g_chan, title="缠论结构识别")
        cards.addWidget(g_chan, 1)
        sel_lay.addLayout(cards)

        g_rec = QGroupBox("自动择策结论（Top-K 最优策略组合与实时加权共识）")
        lr = QVBoxLayout(g_rec)
        rec_hdr = QHBoxLayout()
        rec_hdr.addWidget(
            InfoButton(
                "加权实时共识结论",
                "将最终入选的 Top-K 策略各自的实时方向与置信度按综合分加权汇总。\n"
                "举例：入选的 3 个策略中有 2 个强烈看多、1 个观望，综合共识强度 > 0.45 时才会输出 LONG (做多)。",
                g_rec,
            )
        )
        rec_hdr.addStretch(1)
        lr.addLayout(rec_hdr)
        self.lbl_consensus = QLabel("—")
        self.lbl_consensus.setObjectName("MetricVal")
        self.lbl_consensus.setWordWrap(True)
        lr.addWidget(self.lbl_consensus)
        attach_expand_button(g_rec, title="自动择策结论")
        sel_lay.addWidget(g_rec)

        self.tbl = QTableWidget(0, 12)
        self.tbl.setHorizontalHeaderLabels(
            [
                "选中",
                "编号",
                "策略名称",
                "类别",
                "综合分",
                "画像契合",
                "实证分",
                "近期单数",
                "胜率",
                "期望R",
                "净收益%",
                "实时信号 / 原因",
            ]
        )
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.horizontalHeader().setResizeContentsPrecision(25)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        attach_expand_button(self.tbl, title="29 策略评分排行", corner_inset=(12, 4))
        sel_lay.addWidget(self.tbl, 1)

        self.mode_tabs.addTab(tab_sel, "单币智能择策与缠论诊断")

        # ---- Tab 2: Embedded Strategy Executable Library Reference ----
        if self._settings_path is not None:
            self.research_page = ResearchPage(
                settings_path=self._settings_path,
                on_open_upgrade_hub=self.open_upgrade_hub_tab,
            )
        else:
            self.research_page = ResearchPage(on_open_upgrade_hub=self.open_upgrade_hub_tab)
        self.mode_tabs.addTab(self.research_page, "策略研究（31 策略总库）")

        # ---- Tab 3: Four-Source Strategy Upgrade Data Collection Center ----
        self.upgrade_hub = StrategyUpgradeHubWidget(hub_dir=self._hub_dir, db_path=self._db_path)
        self.upgrade_hub.generation_evolved.connect(self.reload_generation_badge)
        self.mode_tabs.addTab(self.upgrade_hub, "策略升级数据采集中心")
        self.mode_tabs.currentChanged.connect(self._on_mode_tab_changed)
        root.addWidget(self.mode_tabs, 1)
        self.reload_generation_badge()

    def reload_generation_badge(self, gen_id: str | None = None) -> None:
        gen = GenerationManager().get_generation(gen_id or None)
        if hasattr(self, "lbl_active_gen"):
            self.lbl_active_gen.setText(f"当前量策：{gen.display_title()}")
            self.lbl_active_gen.setToolTip(gen.notes)

    def _on_mode_tab_changed(self, _idx: int) -> None:
        self.reload_generation_badge()
        if hasattr(self, "upgrade_hub") and self.mode_tabs.currentWidget() is self.upgrade_hub:
            self.upgrade_hub.refresh_all()

    def _on_trading_mode_changed(self) -> None:
        mode_id = str(self.cb_trading_mode.currentData() or DEFAULT_TRADING_MODE_ID)
        ms = get_trading_mode(mode_id)
        self.sp_lookback.setValue(ms.lookback_bars)
        if hasattr(self, "lbl_mode_hint"):
            self.lbl_mode_hint.setText(ms.summary_cn)

    def stop_analysis(self) -> None:
        """Abort the in-flight single-coin analysis immediately."""
        self._analysis_seq += 1
        if self._cancel_event is not None:
            self._cancel_event.set()
        client = self._active_client
        self._active_client = None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_consensus.setText("已手动停止单币分析。")

    def _run_analysis(self) -> None:
        sym = self.cb_symbol.currentText().strip().upper()
        top_k = self.sp_topk.value()
        lookback = self.sp_lookback.value()
        mode_id = str(self.cb_trading_mode.currentData() or DEFAULT_TRADING_MODE_ID)
        ms = get_trading_mode(mode_id)
        self._analysis_seq += 1
        seq = self._analysis_seq
        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lbl_consensus.setText(f"[{ms.short_label}] 正在拉取 {sym} 实时 K 线与资金费率，并对全部策略执行滚动实证回测…")

        def task() -> CoinSelectionReport | None:
            client = OkxClient(mode="demo", env_path=self.env_path)
            self._active_client = client
            try:
                if cancel_ev.is_set():
                    return None
                bars = client.fetch_closed_bars(sym, "5m", max(340, lookback + 100))
                if cancel_ev.is_set():
                    return None
                fr = float(client.fetch_funding_rate(sym))
                if cancel_ev.is_set():
                    return None
                btc_bars = (
                    client.fetch_closed_bars("BTC-USDT-SWAP", "5m", len(bars)) if sym != "BTC-USDT-SWAP" else bars
                )
                if cancel_ev.is_set():
                    return None
                import numpy as np

                btc_close = (
                    np.array([float(b.close) for b in btc_bars], dtype=np.float64)
                    if len(btc_bars) >= len(bars)
                    else None
                )
                ctx = MarketContext.from_bars(sym, bars, funding_rate=fr, btc_close=btc_close)
                active_gen = apply_mode_to_generation(GenerationManager().get_generation(), mode_id)
                if cancel_ev.is_set():
                    return None
                return select_for_coin(ctx, top_k=top_k, lookback_bars=lookback, generation=active_gen)
            finally:
                if self._active_client is client:
                    self._active_client = None
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass

        QThreadPool.globalInstance().start(_Job(seq, task, self._sig))

    def _on_stopped(self, seq: int) -> None:
        if seq != self._analysis_seq:
            return
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_consensus.setText("已手动停止单币分析。")

    def _render_report(self, seq: int, rep: CoinSelectionReport) -> None:
        if seq != self._analysis_seq or (self._cancel_event is not None and self._cancel_event.is_set()):
            return
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        p = rep.profile
        self.lbl_profile.setText(
            f"合约：{p.inst_id}   最新价：{p.last_price:.4f}\n"
            f"主状态：{fmt_regime(p.primary_regime)}   |   Kaufman效率比 ER：{p.kaufman_er:.2f}   |   方差比 VR(4)：{p.variance_ratio:.2f}\n"
            f"ADX(14)：{p.adx:.1f}   |   ATR%：{p.atr_pct:.2f}%   |   布林宽度分位：{p.bb_width_pct:.0f}%   |   资金费率：{p.funding_rate * 100:+.4f}%\n"
            f"诊断：{p.summary_cn}"
        )

        ch = p.chan
        zs_str = f"[{ch.latest_zhongshu.zd:.4f}, {ch.latest_zhongshu.zg:.4f}]" if ch.latest_zhongshu else "暂未形成"
        stroke_dir = "向上笔 ↑" if ch.latest_stroke_dir > 0 else "向下笔 ↓" if ch.latest_stroke_dir < 0 else "—"
        self.lbl_chan.setText(
            f"无包含K线：{ch.merged_count} 根   |   分型：{len(ch.fractals)}   |   严格成笔：{len(ch.strokes)}（最新：{stroke_dir}）\n"
            f"最新中枢 [ZD, ZG]：{zs_str}   |   价格相对中枢：{fmt_chan_term(ch.price_vs_zs)}\n"
            f"MACD面积背驰：{fmt_chan_term(ch.divergence)}   |   买卖点：{fmt_chan_term(ch.bs_point)}\n"
            f"说明：{ch.bs_detail}"
        )

        sel_names = " + ".join(f"{r.catalog_ref} {r.name} ({r.composite_score:.1f}分)" for r in rep.selected_strategies)
        self.lbl_consensus.setText(
            f"实时结论：{fmt_side(rep.consensus_side)}（共识强度 {rep.consensus_score:.2f}）\n"
            f"原因：{rep.consensus_reason}\n"
            f"本币精选 Top-{len(rep.selected_strategies)}：{sel_names}"
        )

        tokens = get_theme_tokens()
        light = is_light_theme()
        long_fg = "#059669" if light else "#3bd198"
        short_fg = "#DC2626" if light else "#f06565"
        self.tbl.setUpdatesEnabled(False)
        try:
            self.tbl.setRowCount(len(rep.all_scores))
            for i, r in enumerate(rep.all_scores):
                side_disp = fmt_side(r.live_signal.side)
                sig_txt = f"{side_disp} ({r.live_signal.reason})"
                vals = [
                    "★ 选中" if r.selected else "",
                    r.catalog_ref,
                    r.name,
                    r.family,
                    f"{r.composite_score:.1f}",
                    f"{r.regime_fit:.1f}",
                    f"{r.perf_score:.1f}",
                    str(r.trades),
                    f"{r.win_rate * 100:.0f}%" if r.trades else "—",
                    f"{r.expectancy_r:+.2f}" if r.trades else "—",
                    f"{r.net_return_pct:+.2f}%" if r.trades else "—",
                    sig_txt,
                ]
                for j, txt in enumerate(vals):
                    item = QTableWidgetItem(txt)
                    item.setToolTip(txt)
                    if r.selected:
                        item.setBackground(QColor(tokens["sel_bg"]))
                    if j == 0 and r.selected:
                        item.setForeground(QColor(tokens["accent_text"]))
                    elif j == 11 and r.live_signal.side in {"LONG", "SHORT"}:
                        item.setForeground(QColor(long_fg if r.live_signal.side == "LONG" else short_fg))
                    self.tbl.setItem(i, j, item)
            self.tbl.resizeColumnsToContents()
        finally:
            self.tbl.setUpdatesEnabled(True)

    def _on_fail(self, seq: int, err: str) -> None:
        if seq != self._analysis_seq or (self._cancel_event is not None and self._cancel_event.is_set()):
            return
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_consensus.setText(f"分析失败: {err}")
        show_notice(self, "分析失败", err, tone="danger")
