import os

# 测试不弹窗口，CI 和无显示器环境也能跑
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QProcess, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from shiboken6 import isValid  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    app = app if isinstance(app, QApplication) else QApplication([])
    yield app
    # Dispose test windows and their callbacks before Python module teardown.
    # Leaving Qt timers/cycles for interpreter exit can fast-fail on Windows.
    windows = list(app.topLevelWidgets())
    for window in windows:
        if not isValid(window):
            continue
        for timer in window.findChildren(QTimer):
            timer.stop()
        for process in window.findChildren(QProcess):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(3000)
        window.close()
        window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
