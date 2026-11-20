"""Per-coin quantitative profiler + 29-strategy rolling walk-forward Adaptive Selector UI."""

from __future__ import annotations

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
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.pages.auto_trader import DARK_STYLE
from strategies_v2.base import MarketContext
from trader.adaptive_selector import CoinSelectionReport, select_for_coin
from trader.okx_client import DEFAULT_ENV_PATH, OkxClient


class _Sig(QObject):
    done = Signal(object)
    fail = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn, sig: _Sig) -> None:
        super().__init__()
        self.fn, self.sig = fn, sig

    def run(self) -> None:
        try:
            self.sig.done.emit(self.fn())
        except Exception as exc:  # noqa: BLE001
            self.sig.fail.emit(str(exc))


class SelectorLabPage(QWidget):
    """Analyze any coin's quant profile + Chan Theory structure and auto-pick Top-K strategies."""

    def __init__(self, env_path: Path = DEFAULT_ENV_PATH) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self.setStyleSheet(DARK_STYLE)
        self.env_path = env_path
        self._sig = _Sig()
        self._sig.done.connect(self._render_report)
        self._sig.fail.connect(self._on_fail)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ---- Top Controls ----
        bar = QFrame()
        bar.setObjectName("TopBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(12)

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
        bl.addWidget(self.cb_symbol)

        bl.addWidget(QLabel("策略数"))
        self.sp_topk = QSpinBox()
        self.sp_topk.setRange(0, 8)
        self.sp_topk.setSpecialValueText("自动动态")
        self.sp_topk.setValue(0)
        self.sp_topk.setToolTip("0=按单币行情状态与回测质量自动动态决定选0~8个策略；1~8=固定选Top-K")
        bl.addWidget(self.sp_topk)

        bl.addWidget(QLabel("滚动实证窗口 (5m根数)"))
        self.sp_lookback = QSpinBox()
        self.sp_lookback.setRange(100, 600)
        self.sp_lookback.setSingleStep(60)
        self.sp_lookback.setValue(240)
        bl.addWidget(self.sp_lookback)

        self.btn_run = QPushButton("🔍 分析该币并自动择策")
        self.btn_run.setObjectName("StartBtn")
        self.btn_run.clicked.connect(self._run_analysis)
        bl.addWidget(self.btn_run)
        bl.addStretch(1)
        root.addWidget(bar)

        # ---- Quant Profile + Chan Theory Cards ----
        cards = QHBoxLayout()
        g_prof = QGroupBox("币种量化特征画像（ER / 方差比 VR / ADX / 波动 / 资金费率）")
        lp = QVBoxLayout(g_prof)
        self.lbl_profile = QLabel("点击上方「分析该币并自动择策」，拉取实时数据计算多维量化特征与 29 策略滚动回测。")
        self.lbl_profile.setWordWrap(True)
        lp.addWidget(self.lbl_profile)
        cards.addWidget(g_prof, 1)

        g_chan = QGroupBox("缠论结构识别（包含合并 → 分型 → 严格成笔 → 中枢 → MACD背驰 → 三类买卖点）")
        lc = QVBoxLayout(g_chan)
        self.lbl_chan = QLabel("尚未分析")
        self.lbl_chan.setWordWrap(True)
        lc.addWidget(self.lbl_chan)
        cards.addWidget(g_chan, 1)
        root.addLayout(cards)

        # ---- Consensus Recommendation Banner ----
        g_rec = QGroupBox("自动择策结论（Top-K 最优策略组合与实时加权共识）")
        lr = QVBoxLayout(g_rec)
        self.lbl_consensus = QLabel("—")
        self.lbl_consensus.setObjectName("MetricVal")
        self.lbl_consensus.setWordWrap(True)
        lr.addWidget(self.lbl_consensus)
        root.addWidget(g_rec)

        # ---- All Strategies Ranking Table ----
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
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.tbl, 1)

    def _run_analysis(self) -> None:
        sym = self.cb_symbol.currentText().strip().upper()
        top_k = self.sp_topk.value()
        lookback = self.sp_lookback.value()
        self.btn_run.setEnabled(False)
        self.lbl_consensus.setText(f"正在拉取 {sym} 实时 K 线与资金费率，并对全部策略执行滚动实证回测…")

        def task() -> CoinSelectionReport:
            client = OkxClient(mode="demo", env_path=self.env_path)
            try:
                bars = client.fetch_closed_bars(sym, "5m", max(340, lookback + 100))
                fr = float(client.fetch_funding_rate(sym))
                btc_bars = (
                    client.fetch_closed_bars("BTC-USDT-SWAP", "5m", len(bars)) if sym != "BTC-USDT-SWAP" else bars
                )
                import numpy as np

                btc_close = (
                    np.array([float(b.close) for b in btc_bars], dtype=np.float64)
                    if len(btc_bars) >= len(bars)
                    else None
                )
                ctx = MarketContext.from_bars(sym, bars, funding_rate=fr, btc_close=btc_close)
                return select_for_coin(ctx, top_k=top_k, lookback_bars=lookback)
            finally:
                client.close()

        QThreadPool.globalInstance().start(_Job(task, self._sig))

    def _render_report(self, rep: CoinSelectionReport) -> None:
        self.btn_run.setEnabled(True)
        p = rep.profile
        self.lbl_profile.setText(
            f"合约：{p.inst_id}   最新价：{p.last_price:.4f}\n"
            f"主状态：{p.primary_regime}   |   Kaufman效率比 ER：{p.kaufman_er:.2f}   |   方差比 VR(4)：{p.variance_ratio:.2f}\n"
            f"ADX(14)：{p.adx:.1f}   |   ATR%：{p.atr_pct:.2f}%   |   布林宽度分位：{p.bb_width_pct:.0f}%   |   资金费率：{p.funding_rate * 100:+.4f}%\n"
            f"诊断：{p.summary_cn}"
        )

        ch = p.chan
        zs_str = f"[{ch.latest_zhongshu.zd:.4f}, {ch.latest_zhongshu.zg:.4f}]" if ch.latest_zhongshu else "暂未形成"
        stroke_dir = "向上笔 ↑" if ch.latest_stroke_dir > 0 else "向下笔 ↓" if ch.latest_stroke_dir < 0 else "—"
        self.lbl_chan.setText(
            f"无包含K线：{ch.merged_count} 根   |   分型：{len(ch.fractals)}   |   严格成笔：{len(ch.strokes)}（最新：{stroke_dir}）\n"
            f"最新中枢 [ZD, ZG]：{zs_str}   |   价格相对中枢：{ch.price_vs_zs}\n"
            f"MACD面积背驰：{ch.divergence}   |   买卖点：{ch.bs_point}\n"
            f"说明：{ch.bs_detail}"
        )

        sel_names = " + ".join(f"{r.catalog_ref} {r.name} ({r.composite_score:.1f}分)" for r in rep.selected_strategies)
        self.lbl_consensus.setText(
            f"实时结论：{rep.consensus_side}（共识强度 {rep.consensus_score:.2f}）\n"
            f"原因：{rep.consensus_reason}\n"
            f"本币精选 Top-{len(rep.selected_strategies)}：{sel_names}"
        )

        self.tbl.setRowCount(len(rep.all_scores))
        for i, r in enumerate(rep.all_scores):
            sig_txt = (
                f"{r.live_signal.side} ({r.live_signal.reason})"
                if r.live_signal.side != "NO_TRADE"
                else f"NO_TRADE ({r.live_signal.reason})"
            )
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
                if r.selected:
                    item.setBackground(QColor("#233a31"))
                if j == 0 and r.selected:
                    item.setForeground(QColor("#7ee2b8"))
                elif j == 11 and r.live_signal.side in {"LONG", "SHORT"}:
                    item.setForeground(QColor("#3bd198" if r.live_signal.side == "LONG" else "#f06565"))
                self.tbl.setItem(i, j, item)

    def _on_fail(self, err: str) -> None:
        self.btn_run.setEnabled(True)
        self.lbl_consensus.setText(f"分析失败: {err}")
        QMessageBox.warning(self, "分析失败", err)
