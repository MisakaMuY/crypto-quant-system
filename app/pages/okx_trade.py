"""OKX-App-style manual trading, live K-line chart, and official OKX toolkit status."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.toolkit_service import OFFICIAL_URL, local_status
from trader.okx_client import DEFAULT_ENV_PATH, OkxClient


class CandleChartWidget(QWidget):
    """Lightweight candlestick chart matching dark OKX theme."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(300)
        self.bars: list[tuple[float, float, float, float]] = []

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#181a1d"))
        p.setPen(QColor("#32363d"))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        if not self.bars:
            p.setPen(QColor("#8e949d"))
            p.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "点击「刷新行情」加载欧易实时 K 线"
            )
            return
        low = min(b[2] for b in self.bars)
        high = max(b[1] for b in self.bars)
        span = (high - low) or 1.0
        pad_x, pad_y = 14, 18
        w = max(1, self.width() - pad_x * 2)
        h = max(1, self.height() - pad_y * 2)
        step = w / max(1, len(self.bars))

        def y_of(price: float) -> int:
            return int(pad_y + (high - price) / span * h)

        # Horizontal price guide lines
        p.setPen(QPen(QColor("#262930"), 1))
        for i in range(5):
            yy = int(pad_y + i * h / 4)
            p.drawLine(pad_x, yy, self.width() - pad_x, yy)

        for i, (o, hi, lo, c) in enumerate(self.bars):
            up = c >= o
            col = QColor("#26a17b" if up else "#e05252")
            cx = int(pad_x + (i + 0.5) * step)
            p.setPen(QPen(col, 1))
            p.drawLine(cx, y_of(hi), cx, y_of(lo))
            bw = max(2, int(step * 0.62))
            top = min(y_of(o), y_of(c))
            bh = max(2, abs(y_of(c) - y_of(o)))
            p.fillRect(cx - bw // 2, top, bw, bh, col)


class _Sig(QObject):
    done = Signal(str, object)
    fail = Signal(str, str)


class _Job(QRunnable):
    def __init__(self, tag: str, fn, sig: _Sig) -> None:
        super().__init__()
        self.tag, self.fn, self.sig = tag, fn, sig

    def run(self) -> None:
        try:
            self.sig.done.emit(self.tag, self.fn())
        except Exception as exc:  # noqa: BLE001
            self.sig.fail.emit(self.tag, str(exc))


class OkxTradePage(QWidget):
    """Live market chart + real OKX manual order ticket + official toolkit info."""

    def __init__(self, env_path: Path = DEFAULT_ENV_PATH) -> None:
        super().__init__()
        self.env_path = env_path
        self.setObjectName("AutoTrader")
        self._sig = _Sig()
        self._sig.done.connect(self._on_done)
        self._sig.fail.connect(self._on_fail)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Top market controls
        bar = QFrame()
        bar.setObjectName("TopBar")
        bl = QHBoxLayout(bar)
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("模拟盘 (Demo)", "demo")
        self.cb_mode.addItem("实盘 (Live)", "live")
        bl.addWidget(self.cb_mode)

        self.cb_symbol = QComboBox()
        self.cb_symbol.setEditable(True)
        self.cb_symbol.addItems(
            [
                "BTC-USDT-SWAP",
                "ETH-USDT-SWAP",
                "SOL-USDT-SWAP",
                "DOGE-USDT-SWAP",
                "XRP-USDT-SWAP",
                "PEPE-USDT-SWAP",
                "AAVE-USDT-SWAP",
                "NEAR-USDT-SWAP",
            ]
        )
        bl.addWidget(self.cb_symbol)

        self.cb_tf = QComboBox()
        self.cb_tf.addItems(["5m", "15m", "1h", "4h"])
        bl.addWidget(self.cb_tf)

        self.btn_refresh = QPushButton("刷新行情")
        self.btn_refresh.clicked.connect(self._load_market)
        bl.addWidget(self.btn_refresh)

        self.lbl_ticker = QLabel("最新价 —   24h涨跌 —   资金费率 —")
        self.lbl_ticker.setObjectName("MetricVal")
        bl.addWidget(self.lbl_ticker, 1)
        root.addWidget(bar)

        # Split: Chart + Official Toolkit | Manual Order Ticket
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        self.chart = CandleChartWidget()
        ll.addWidget(self.chart, 1)

        g_kit = QGroupBox("OKX 官方 Agent Trade Kit 状态")
        lk = QHBoxLayout(g_kit)
        self.lbl_kit = QLabel("点击右侧检查本机 OKX CLI 与官方 Skills 状态")
        self.lbl_kit.setWordWrap(True)
        lk.addWidget(self.lbl_kit, 1)
        btn_kit = QPushButton("检查官方 CLI")
        btn_kit.clicked.connect(self._check_kit)
        lk.addWidget(btn_kit)
        btn_repo = QPushButton("官方仓库")
        btn_repo.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(OFFICIAL_URL)))
        lk.addWidget(btn_repo)
        ll.addWidget(g_kit)
        split.addWidget(left)

        # Right: Manual Order Ticket
        g_order = QGroupBox("手动下单（与欧易 App 对齐）")
        fo = QFormLayout(g_order)
        self.cb_side = QComboBox()
        self.cb_side.addItem("买入开多 (LONG)", "LONG")
        self.cb_side.addItem("卖出开空 (SHORT)", "SHORT")
        fo.addRow("方向", self.cb_side)

        self.cb_mgn = QComboBox()
        self.cb_mgn.addItem("逐仓 (Isolated)", "isolated")
        self.cb_mgn.addItem("全仓 (Cross)", "cross")
        fo.addRow("保证金模式", self.cb_mgn)

        self.sp_lev = QSpinBox()
        self.sp_lev.setRange(1, 100)
        self.sp_lev.setValue(3)
        self.sp_lev.setSuffix(" x")
        fo.addRow("杠杆", self.sp_lev)

        self.cb_otype = QComboBox()
        self.cb_otype.addItem("市价委托 (Market)", "market")
        self.cb_otype.addItem("限价委托 (Limit)", "limit")
        fo.addRow("委托类型", self.cb_otype)

        self.ed_price = QLineEdit()
        self.ed_price.setPlaceholderText("限价单填写委托价（市价留空）")
        fo.addRow("委托价格", self.ed_price)

        self.sp_qty = QDoubleSpinBox()
        self.sp_qty.setDecimals(4)
        self.sp_qty.setRange(0.0001, 1_000_000.0)
        self.sp_qty.setValue(0.01)
        fo.addRow("委托张数 (sz)", self.sp_qty)

        self.ed_sl = QLineEdit()
        self.ed_sl.setPlaceholderText("可选：交易所端止损触发价")
        fo.addRow("止损价 (SL)", self.ed_sl)

        self.ed_tp = QLineEdit()
        self.ed_tp.setPlaceholderText("可选：交易所端止盈触发价")
        fo.addRow("止盈价 (TP)", self.ed_tp)

        self.btn_submit = QPushButton("提交订单到欧易")
        self.btn_submit.setObjectName("StartBtn")
        self.btn_submit.clicked.connect(self._submit_order)
        fo.addRow(self.btn_submit)

        self.lbl_order_status = QLabel("就绪 · 下单后可在「自动交易」页实时查看持仓和委托")
        self.lbl_order_status.setWordWrap(True)
        fo.addRow(self.lbl_order_status)

        split.addWidget(g_order)
        split.setSizes([760, 420])
        root.addWidget(split, 1)

    def _run_bg(self, tag: str, fn) -> None:
        QThreadPool.globalInstance().start(_Job(tag, fn, self._sig))

    def _load_market(self) -> None:
        inst_id = self.cb_symbol.currentText().strip().upper()
        tf = self.cb_tf.currentText()
        mode = self.cb_mode.currentData()
        self.btn_refresh.setEnabled(False)

        def task():
            c = OkxClient(mode=mode, env_path=self.env_path)
            try:
                tk = c.fetch_ticker(inst_id)
                fr = c.fetch_funding_rate(inst_id)
                bars = c.fetch_closed_bars(inst_id, tf, limit=80)
                return {"ticker": tk, "funding": fr, "bars": bars}
            finally:
                c.close()

        self._run_bg("market", task)

    def _check_kit(self) -> None:
        self._run_bg("kit", local_status)

    def _submit_order(self) -> None:
        mode = self.cb_mode.currentData()
        inst_id = self.cb_symbol.currentText().strip().upper()
        side = self.cb_side.currentData()
        mgn = self.cb_mgn.currentData()
        lev = self.sp_lev.value()
        otype = self.cb_otype.currentData()
        qty = Decimal(str(self.sp_qty.value()))
        px = Decimal(self.ed_price.text().strip()) if self.ed_price.text().strip() else None
        sl = Decimal(self.ed_sl.text().strip()) if self.ed_sl.text().strip() else None
        tp = Decimal(self.ed_tp.text().strip()) if self.ed_tp.text().strip() else None

        if mode == "live":
            reply = QMessageBox.warning(
                self,
                "实盘下单确认",
                f"确认在【实盘真实账户】提交订单？\n{inst_id} {side} {qty}张 {lev}x {mgn}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.btn_submit.setEnabled(False)
        self.lbl_order_status.setText("正在提交订单...")

        def task():
            c = OkxClient(mode=mode, env_path=self.env_path)
            try:
                summary = c.test_connection()
                if not summary.connected:
                    raise RuntimeError(summary.error)
                pos_side = c.resolve_pos_side(side, "auto")
                c.set_leverage(inst_id, lev, margin_mode=mgn, pos_side=pos_side)
                return c.place_order(
                    inst_id=inst_id,
                    side=side,
                    qty=qty,
                    order_type=otype,
                    price=px,
                    margin_mode=mgn,
                    pos_mode="auto",
                    stop_loss=sl,
                    take_profit=tp,
                )
            finally:
                c.close()

        self._run_bg("order", task)

    def _on_done(self, tag: str, res: object) -> None:
        if tag == "market" and isinstance(res, dict):
            self.btn_refresh.setEnabled(True)
            tk = res["ticker"]
            fr = res["funding"] * Decimal("100")
            self.lbl_ticker.setText(
                f"{tk['instId']}   最新 {tk['last']}   24h {tk['change_pct']:+.2f}%   资金费率 {fr:+.4f}%"
            )
            self.chart.bars = [
                (float(b.open), float(b.high), float(b.low), float(b.close)) for b in res["bars"]
            ]
            self.chart.update()
        elif tag == "kit" and isinstance(res, dict):
            self.lbl_kit.setText(
                f"CLI: {res.get('version')} | 已安装 Skills: {len(res.get('skills', {}))} 个"
            )
        elif tag == "order" and isinstance(res, dict):
            self.btn_submit.setEnabled(True)
            self.lbl_order_status.setText(
                f"下单成功！ordId={res['ordId']} | {res['instId']} {res['side']} {res['qty']}张"
            )

    def _on_fail(self, tag: str, err: str) -> None:
        self.btn_refresh.setEnabled(True)
        self.btn_submit.setEnabled(True)
        if tag == "order":
            self.lbl_order_status.setText(f"下单失败: {err}")
            QMessageBox.warning(self, "下单失败", err)
        else:
            self.lbl_ticker.setText(f"读取失败: {err[:60]}")
