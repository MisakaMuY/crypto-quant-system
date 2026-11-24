"""Obsidian Quant unified Settings Center (hot-swappable themes, hardware profile, trading & window behavior)."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSizeGrip,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, perf_engine
from app.branding import ASSETS, app_icon
from app.info import explained
from app.theme import THEMES, apply_theme, get_theme_tokens, is_light_theme, tinted_svg_icon
from app.ui_settings import (
    UiSettings,
    load_ui_settings,
    logs_dir,
    runtime_dir,
    save_ui_settings,
    settings_dir,
)
from app.user_guide import UserGuideWidget


def _apply_win11_round(widget: QWidget) -> None:
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwmapi = ctypes.windll.dwmapi
        dark = ctypes.c_int(0 if is_light_theme() else 1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


class SettingsDialog(QDialog):
    """Frameless themed settings modal with live theme hot-swapping."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        version_text: str = "v2.0.20",
        initial_tab: int = 0,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setModal(True)
        self.setMinimumSize(780, 560)
        self.resize(880, 620)
        self._drag_pos: QPoint | None = None
        self._version_text = version_text
        self._initial_tab = initial_tab
        self._ui_cfg: UiSettings = load_ui_settings()
        self._loading = False
        self._dwm_applied = False

        self._build_ui()
        self._load_into_ui()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._dwm_applied = True
        _apply_win11_round(self)

    def refresh_theme_assets(self) -> None:
        gear_path = ASSETS / "icon-settings.svg"
        if hasattr(self, "_header_ico") and gear_path.is_file():
            self._header_ico.setPixmap(tinted_svg_icon(gear_path, size=17).pixmap(17, 17))
        if self._dwm_applied:
            _apply_win11_round(self)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header ----
        header = QFrame(self)
        header.setObjectName("SettingsHeader")
        header.setFixedHeight(44)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(14, 0, 8, 0)
        hl.setSpacing(8)

        gear_path = ASSETS / "icon-settings.svg"
        self._header_ico = QLabel(header)
        if gear_path.is_file():
            self._header_ico.setPixmap(tinted_svg_icon(gear_path, size=17).pixmap(17, 17))
        else:
            self._header_ico.setPixmap(app_icon().pixmap(17, 17))
        hl.addWidget(self._header_ico)

        lbl_title = QLabel(f"{APP_NAME} · 设置中心", header)
        lbl_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        hl.addWidget(lbl_title)
        hl.addStretch(1)

        self.btn_max = QToolButton(header)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setText("□")
        self.btn_max.setToolTip("最大化")
        self.btn_max.setFixedSize(32, 32)
        self.btn_max.clicked.connect(self.toggle_maximize)
        hl.addWidget(self.btn_max)

        btn_x = QToolButton(header)
        btn_x.setObjectName("WinCloseBtn")
        btn_x.setText("✕")
        btn_x.setToolTip("关闭")
        btn_x.setFixedSize(32, 32)
        btn_x.clicked.connect(self.accept)
        hl.addWidget(btn_x)
        root.addWidget(header)

        # ---- Body: Left Category Nav + Right Stack ----
        body = QWidget(self)
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)

        self.cat_nav = QListWidget(body)
        self.cat_nav.setObjectName("SettingsNav")
        self.cat_nav.setFixedWidth(166)
        self.cat_nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cat_nav.addItems(["外观与主题", "硬件与加速", "行情与交易", "窗口与维护", "使用说明"])
        bl.addWidget(self.cat_nav)

        right_col = QWidget(body)
        rl = QVBoxLayout(right_col)
        rl.setContentsMargins(20, 16, 20, 14)
        rl.setSpacing(12)

        self.stack = QStackedWidget(right_col)
        self.stack.addWidget(self._build_appearance_page())
        self.stack.addWidget(self._build_hardware_page())
        self.stack.addWidget(self._build_trading_page())
        self.stack.addWidget(self._build_window_page())
        self.stack.addWidget(self._build_guide_page())
        rl.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.lbl_saved = QLabel("● 所有修改已自动保存", right_col)
        self.lbl_saved.setObjectName("CardBody")
        self.lbl_saved.setStyleSheet("font-size: 11.5px;")
        footer.addWidget(self.lbl_saved)
        footer.addStretch(1)
        btn_done = QPushButton("完成", right_col)
        btn_done.setObjectName("PrimaryButton")
        btn_done.clicked.connect(self.accept)
        footer.addWidget(btn_done)
        footer.addWidget(QSizeGrip(self), 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        rl.addLayout(footer)

        bl.addWidget(right_col, 1)
        root.addWidget(body, 1)

        self.cat_nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        target_row = self._initial_tab if 0 <= self._initial_tab < self.cat_nav.count() else 0
        self.cat_nav.setCurrentRow(target_row)

    def _section_card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("SettingsCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        lbl = QLabel(title, card)
        lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        lay.addWidget(lbl)
        return card, lay

    def _build_appearance_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        c_theme, l_theme = self._section_card("深邃极黑 & 极简纯白主题配色（实时热切换，无需重启）")
        swatch_grid = QGridLayout()
        swatch_grid.setSpacing(10)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_buttons: dict[str, QPushButton] = {}

        for idx, tid in enumerate(("obsidian_pure", "obsidian_emerald", "obsidian_indigo", "alabaster_light")):
            info = THEMES[tid]
            btn = QPushButton(c_theme)
            btn.setObjectName("ThemeSwatchBtn")
            btn.setCheckable(True)
            btn.setMinimumHeight(74)
            bl = QVBoxLayout(btn)
            bl.setContentsMargins(12, 8, 12, 8)
            bl.setSpacing(4)
            top = QHBoxLayout()
            top.setSpacing(7)
            dot = QFrame(btn)
            dot.setFixedSize(14, 14)
            dot.setStyleSheet(
                f"background: {info['bg']}; border-radius: 7px; border: 2px solid {info['accent']};"
            )
            lbl_n = QLabel(info["name"], btn)
            lbl_n.setStyleSheet("font-weight: 700; font-size: 12.5px;")
            top.addWidget(dot)
            top.addWidget(lbl_n, 1)
            bl.addLayout(top)
            lbl_s = QLabel(info["subtitle"], btn)
            lbl_s.setObjectName("ThemeSwatchSub")
            lbl_s.setWordWrap(True)
            bl.addWidget(lbl_s)
            btn.clicked.connect(lambda _chk=False, k=tid: self._on_theme_picked(k))
            self.theme_group.addButton(btn)
            self.theme_buttons[tid] = btn
            swatch_grid.addWidget(btn, idx // 2, idx % 2)

        l_theme.addLayout(swatch_grid)
        lay.addWidget(c_theme)

        c_disp, l_disp = self._section_card("显示比例与启动页")
        form = QFormLayout()
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.cb_scale = QComboBox()
        for val, text in ((90, "90%（紧凑视野）"), (100, "100%（标准推荐）"), (110, "110%（舒适大字）"), (120, "120%（超高清晰）")):
            self.cb_scale.addItem(text, val)
        self.cb_scale.currentIndexChanged.connect(self._on_appearance_changed)
        form.addRow(
            "界面缩放",
            explained(
                self.cb_scale,
                "全局字体与控件缩放比例",
                "整体放大或缩小应用文字与按钮尺寸，即时生效。\n"
                "举例：2K/4K 高分屏可选 110% 或 120% 提高阅读舒适度；小屏笔记本想一屏看更多表格列可选 90%。",
            ),
        )

        self.cb_start_page = QComboBox()
        for key, title in (
            ("auto_trader", "自动交易（策略托管主工作台）"),
            ("selector_lab", "策略分析（智能择策 · 策略研究 · 策略升级中心）"),
            ("okx_trade", "K线行情与下单（实时动态 K 线与预测）"),
            ("batch", "历史回测（随机盲测 · 历史数据仓库）"),
        ):
            self.cb_start_page.addItem(title, key)
        self.cb_start_page.currentIndexChanged.connect(self._on_appearance_changed)
        form.addRow(
            "默认启动页",
            explained(
                self.cb_start_page,
                "软件启动时默认打开的页面",
                "决定每次启动量化交易系统后最先展示的工作区。\n"
                "举例：每天开盘主要盯盘看K线和预测曲线可设为「K线行情与下单」，平时自动跑机器人则选「自动交易」。",
            ),
        )

        self.chk_startup_anim = QCheckBox("启动时播放动态开场动画（四角聚拢 → 玻璃态 CryptoQuant → 左上角径向展开）")
        self.chk_startup_anim.toggled.connect(self._on_appearance_changed)
        form.addRow("启动动画", self.chk_startup_anim)

        l_disp.addLayout(form)
        lay.addWidget(c_disp)
        lay.addStretch(1)
        return page

    def _build_hardware_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        c_hw, l_hw = self._section_card("本机硬件配置与实时负载（动态预留余量）")
        hw = perf_engine.detect_hardware()
        load = perf_engine.sample_system_load(force=True)
        self.lbl_hw_info = QLabel(
            f"图形显卡：{hw.gpu_name}（{'OpenGL GPU 硬件加速已就绪' if hw.gpu_opengl_ready else '标准绘制模式'}）\n"
            f"处理器：{hw.logical_cores} 逻辑线程  |  物理内存：{hw.total_ram_gb:.1f} GB\n"
            f"当前整机负载：CPU {load.cpu_pct:.0f}%  ·  内存 {load.ram_pct:.0f}%（可用 {load.avail_ram_gb:.1f} GB）",
            c_hw,
        )
        self.lbl_hw_info.setObjectName("CardBody")
        self.lbl_hw_info.setWordWrap(True)
        l_hw.addWidget(self.lbl_hw_info)
        lay.addWidget(c_hw)

        c_perf, l_perf = self._section_card("动态加速策略")
        form = QFormLayout()
        form.setSpacing(10)
        self.cb_perf_profile = QComboBox()
        self.cb_perf_profile.addItem("节能低占用（25fps + 2 并发核心）", "eco")
        self.cb_perf_profile.addItem("智能动态（推荐 · 自动避让系统负载）", "auto")
        self.cb_perf_profile.addItem("高性能加速（60fps GPU + 最高 50% 核心）", "boost")
        self.cb_perf_profile.addItem("极速模式（90fps GPU + 最高 75% 核心）", "turbo")
        self.cb_perf_profile.addItem("满载狂暴（120fps GPU + 全力核心并发）", "max")
        self.cb_perf_profile.currentIndexChanged.connect(self._on_hardware_changed)
        form.addRow(
            "运算与帧率档位",
            explained(
                self.cb_perf_profile,
                "CPU 并发与 GPU 渲染帧率档位",
                "根据电脑性能调整K线动画刷新率与回测/扫币并发线程数，同时保留系统负载自动避让。\n"
                "举例：笔记本外出办公选「节能低占用」省电安静；台式多核主机盯1秒K线选「极速模式」或「满载狂暴」。",
            ),
        )

        self.chk_gpu_chart = QCheckBox("启用 GPU OpenGL K 线图表硬件加速（4x MSAA）")
        self.chk_gpu_chart.toggled.connect(self._on_hardware_changed)
        form.addRow(
            "",
            explained(
                self.chk_gpu_chart,
                "GPU OpenGL K 线硬件加速",
                "使用显卡 OpenGL + 4 倍抗锯齿渲染 K 线和预测渐变云带，拖动和缩放更丝滑。\n"
                "举例：若在远程桌面或老旧集显环境下画面闪烁，可取消勾选并重启退回纯 CPU 绘制。",
            ),
        )

        gpu_note = QLabel("修改该开关后需重启应用生效；关闭后自动回退为标准绘制模式。", c_perf)
        gpu_note.setObjectName("CardBody")
        gpu_note.setWordWrap(True)
        gpu_note.setStyleSheet("font-size: 11.5px;")
        l_perf.addLayout(form)
        l_perf.addWidget(gpu_note)
        lay.addWidget(c_perf)
        lay.addStretch(1)
        return page

    def _build_trading_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        c_tr, l_tr = self._section_card("行情图表与模拟盘操盘偏好")
        form = QFormLayout()
        form.setSpacing(10)
        self.cb_def_tf = QComboBox()
        for key, label in (("1s", "1 秒（超高频实时）"), ("1m", "1 分钟"), ("5m", "5 分钟（默认）"), ("15m", "15 分钟"), ("1h", "1 小时")):
            self.cb_def_tf.addItem(label, key)
        self.cb_def_tf.currentIndexChanged.connect(self._on_trading_changed)
        form.addRow("行情页默认周期", self.cb_def_tf)

        self.chk_skip_demo = QCheckBox("模拟盘 (Demo) 点击「市价平仓」时跳过二次确认弹窗")
        self.chk_skip_demo.toggled.connect(self._on_trading_changed)
        form.addRow("", self.chk_skip_demo)

        note = QLabel("安全锁定：切换到实盘真实账户 (Live) 后，所有下单与平仓操作永远强制二次弹窗确认。", c_tr)
        note.setObjectName("CardBody")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11.5px;")
        l_tr.addLayout(form)
        l_tr.addWidget(note)
        lay.addWidget(c_tr)
        lay.addStretch(1)
        return page

    def _build_window_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        c_win, l_win = self._section_card("窗口关闭与后台托盘")
        form = QFormLayout()
        form.setSpacing(10)
        self.cb_close_act = QComboBox()
        self.cb_close_act.addItem("每次弹出深色询问框（默认）", "ask")
        self.cb_close_act.addItem("直接最小化到系统托盘（保持后台自动交易）", "tray")
        self.cb_close_act.addItem("直接退出程序", "quit")
        self.cb_close_act.currentIndexChanged.connect(self._on_window_changed)
        form.addRow("点击右上角 ✕ 时", self.cb_close_act)

        self.ed_agy_window = QLineEdit()
        self.ed_agy_window.setPlaceholderText("例如：量策技术升级")
        self.ed_agy_window.editingFinished.connect(self._on_window_changed)
        form.addRow(
            "Antigravity 升级专窗",
            explained(
                self.ed_agy_window,
                "专属策略升级 Antigravity 对话窗口名",
                "点击「🚀 一键采集升级 · 启动 Antigravity」后，系统会自动生成简报、复制指令并置顶唤起桌面版 Antigravity，"
                "提醒你发往此处设定的专属升级窗口（避免干扰日常开发对话）。\n"
                "举例：填「量策技术升级」。",
            ),
        )
        l_win.addLayout(form)
        lay.addWidget(c_win)

        c_dir, l_dir = self._section_card("本机数据维护与版本")
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        b_cfg = QPushButton("配置目录 (Settings)")
        b_cfg.setMinimumWidth(148)
        b_cfg.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(settings_dir()))))
        b_rt = QPushButton("运行记录 (Runtime)")
        b_rt.setMinimumWidth(148)
        b_rt.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(runtime_dir()))))
        b_log = QPushButton("错误日志 (Logs)")
        b_log.setMinimumWidth(148)
        b_log.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs_dir()))))
        btn_row.addWidget(b_cfg)
        btn_row.addWidget(b_rt)
        btn_row.addWidget(b_log)
        l_dir.addLayout(btn_row)

        app_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        lbl_ver = QLabel(f"当前版本：{self._version_text}   |   程序路径：{app_dir}", c_dir)
        lbl_ver.setObjectName("CardBody")
        lbl_ver.setWordWrap(True)
        l_dir.addWidget(lbl_ver)
        lay.addWidget(c_dir)
        lay.addStretch(1)
        return page

    def _build_guide_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        c_guide, l_guide = self._section_card("系统全流程使用说明 · 四大模块详解 · 量化名词解释大全")
        self.user_guide = UserGuideWidget(c_guide)
        l_guide.addWidget(self.user_guide, 1)
        lay.addWidget(c_guide, 1)
        return page

    def _load_into_ui(self) -> None:
        self._loading = True
        try:
            s = self._ui_cfg
            if s.theme_id in self.theme_buttons:
                self.theme_buttons[s.theme_id].setChecked(True)
            idx_sc = self.cb_scale.findData(s.ui_scale)
            if idx_sc >= 0:
                self.cb_scale.setCurrentIndex(idx_sc)
            mapped_start = {"research": "selector_lab", "data": "batch"}.get(s.start_page, s.start_page)
            idx_pg = self.cb_start_page.findData(mapped_start)
            if idx_pg >= 0:
                self.cb_start_page.setCurrentIndex(idx_pg)
            self.chk_startup_anim.setChecked(s.startup_animation_enabled)

            prof = perf_engine.get_profile()
            idx_pf = self.cb_perf_profile.findData(prof)
            if idx_pf >= 0:
                self.cb_perf_profile.setCurrentIndex(idx_pf)
            self.chk_gpu_chart.setChecked(s.gpu_chart_enabled)

            idx_tf = self.cb_def_tf.findData(s.default_timeframe)
            if idx_tf >= 0:
                self.cb_def_tf.setCurrentIndex(idx_tf)
            self.chk_skip_demo.setChecked(s.skip_demo_confirm)

            idx_cl = self.cb_close_act.findData(s.close_action)
            if idx_cl >= 0:
                self.cb_close_act.setCurrentIndex(idx_cl)
            self.ed_agy_window.setText(s.upgrade_antigravity_window)
        finally:
            self._loading = False

    def _mark_saved(self, msg: str = "● 已自动保存并生效") -> None:
        self.lbl_saved.setText(msg)

    def _on_theme_picked(self, theme_id: str) -> None:
        if self._loading:
            return
        self._ui_cfg.theme_id = theme_id
        save_ui_settings(self._ui_cfg)
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, theme_id=theme_id, scale=self._ui_cfg.ui_scale)
        t = get_theme_tokens(theme_id)
        self._mark_saved(f"● 已切换为「{t['name']}」主题")

    def _on_appearance_changed(self, *_args) -> None:
        if self._loading:
            return
        scale = int(self.cb_scale.currentData() or 100)
        start_pg = str(self.cb_start_page.currentData() or "auto_trader")
        scale_changed = scale != self._ui_cfg.ui_scale
        self._ui_cfg.ui_scale = scale
        self._ui_cfg.start_page = start_pg
        self._ui_cfg.startup_animation_enabled = self.chk_startup_anim.isChecked()
        save_ui_settings(self._ui_cfg)
        if scale_changed:
            app = QApplication.instance()
            if app is not None:
                apply_theme(app, theme_id=self._ui_cfg.theme_id, scale=scale)
        self._mark_saved("● 外观与启动设置已保存")

    def _on_hardware_changed(self, *_args) -> None:
        if self._loading:
            return
        prof = str(self.cb_perf_profile.currentData() or "auto")
        self._ui_cfg.gpu_chart_enabled = self.chk_gpu_chart.isChecked()
        save_ui_settings(self._ui_cfg)
        parent = self.parent()
        if parent is not None and hasattr(parent, "set_perf_profile"):
            parent.set_perf_profile(prof)
        else:
            perf_engine.set_profile(prof)
            perf_engine.sync_thread_pool(prof)
        self._mark_saved("● 硬件加速档位已更新")

    def _on_trading_changed(self, *_args) -> None:
        if self._loading:
            return
        self._ui_cfg.default_timeframe = str(self.cb_def_tf.currentData() or "5m")
        self._ui_cfg.skip_demo_confirm = self.chk_skip_demo.isChecked()
        save_ui_settings(self._ui_cfg)
        self._mark_saved("● 行情与交易偏好已保存")

    def _on_window_changed(self, *_args) -> None:
        if self._loading:
            return
        self._ui_cfg.close_action = str(self.cb_close_act.currentData() or "ask")
        self._ui_cfg.upgrade_antigravity_window = self.ed_agy_window.text().strip() or "量策技术升级"
        save_ui_settings(self._ui_cfg)
        self._mark_saved("● 窗口与 Antigravity 升级专窗设置已保存")

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "btn_max"):
            is_max = self.isMaximized()
            self.btn_max.setText("❐" if is_max else "□")
            self.btn_max.setToolTip("还原" if is_max else "最大化")
        super().changeEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and pos.y() <= 46
            and not isinstance(self.childAt(pos), QToolButton)
        ):
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if self.isMaximized():
                self.showNormal()
                self._drag_pos = QPoint(max(80, self.width() // 2), 20)
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and pos.y() <= 46
            and not isinstance(self.childAt(pos), QToolButton)
        ):
            self.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)
