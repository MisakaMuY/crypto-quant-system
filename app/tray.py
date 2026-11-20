"""Window lifetime is separate from the detached strategy worker."""

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from app.branding import app_icon


class WindowTray(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.exiting = False
        self.notified = False
        self.icon = QSystemTrayIcon(app_icon(), self)
        self.icon.setToolTip("量化系统 · 双击打开；关闭窗口后后台继续")
        self.menu = QMenu(window)
        self.menu.addAction("打开量化系统", self.restore)
        self.menu.addSeparator()
        note = self.menu.addAction("停止交易请到交易页操作")
        note.setEnabled(False)
        self.menu.addAction("退出界面（交易后台继续）", self.request_exit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activated)

    def available(self):
        return QSystemTrayIcon.isSystemTrayAvailable()

    def hide_window(self):
        if not self.available():
            return False  # Never hide an inaccessible window without a working tray.
        self.icon.show()
        self.window.hide()
        if not self.notified:
            self.icon.showMessage(
                "量化系统已收起", "双击图标打开。交易后台继续运行；关机或睡眠会中断本机运行。"
            )
            self.notified = True
        return True

    def activated(self, reason):
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.restore()

    def restore(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def request_exit(self):
        answer = QMessageBox.question(
            self.window,
            "退出量化系统界面",
            "只退出界面，独立交易后台不会停止。\n"
            "如需停止交易，请先在欧易交易页点击“停止运行”，等待已有仓位结束。\n\n"
            "现在退出界面？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.exiting = True
        self.icon.hide()
        self.window.close()
        QApplication.instance().quit()
