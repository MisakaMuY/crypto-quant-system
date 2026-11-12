import sys
import time

import pytest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from app.resume_check import decode_result, start_resume_check
from execution.resume_diagnostics import resume_message


@pytest.fixture(autouse=True)
def isolate_child_process_tests(qapp):
    # Prior UI tests leave polling forms alive until the session teardown.
    # Their filesystem/network timers must not run during this process test.
    from PySide6.QtCore import QTimer

    for window in qapp.topLevelWidgets():
        for timer in window.findChildren(QTimer):
            timer.stop()


@pytest.mark.parametrize(
    "raw",
    [b"[]", b"null", b'{"ok":1}', b'{"ok":false,"reason":[]}', b"SECRET=do_not_echo", b"\xff"],
)
def test_invalid_child_results_are_explicit_and_never_echo_raw_output(raw):
    result = decode_result(raw, 0)
    assert result["reason"] == "RESUME_REPORT_INVALID"
    assert "do_not_echo" not in resume_message(result)


def test_exit_and_unclassified_failures_are_distinct_from_account_blockers():
    assert decode_result(b"", 1)["reason"] == "RESUME_PROCESS_EXITED"
    assert decode_result(b'{"ok":true}', 1)["ok"] is False
    assert decode_result(b'{"ok":true}', 0, crashed=True)["ok"] is False
    assert "未分类异常" in resume_message({"ok": False, "reason": "RESUME_CHECK_FAILED"})
    assert "未解除暂停" in resume_message({"ok": True, "preflight_only": True})


class Page(QWidget):
    def __init__(self):
        super().__init__()
        self._resume_process = None
        self.resume_button = QPushButton(self)
        self.resume_result_label = QLabel(self)
        self.polls = 0

    def poll_service(self):
        self.polls += 1


def wait(qapp, page):
    deadline = time.monotonic() + 5
    while page._resume_process is not None and time.monotonic() < deadline:
        page._resume_process.waitForFinished(50)
        qapp.processEvents()
        time.sleep(0.005)
    assert page._resume_process is None
    qapp.processEvents()


def test_real_child_json_reaches_desktop_and_duplicate_click_cannot_replace_it(qapp):
    page = Page()
    code = "import json;print(json.dumps({'ok':False,'reason':'DAILY_BILLS_INCOMPLETE'}))"
    start_resume_check(page, ["-c", code])
    process = page._resume_process
    start_resume_check(page, ["-c", "raise Exception()"])
    assert page._resume_process is process
    assert not page.resume_button.isEnabled()
    wait(qapp, page)
    assert "账单覆盖不完整" in page.resume_result_label.text() and page.polls == 1
    page.close()


def test_result_storage_failure_still_completes_and_keeps_the_actual_reason(qapp):
    page = Page()

    def failed_save(result):
        raise OSError("DO_NOT_ECHO")

    page.record_resume_result = failed_save
    start_resume_check(page, ["-c", 'print(\'{"ok":false,"reason":"DAILY_BILLS_INCOMPLETE"}\')'])
    wait(qapp, page)
    assert "账单覆盖不完整" in page.resume_result_label.text()
    assert "未能保存" in page.resume_result_label.text()
    assert "DO_NOT_ECHO" not in page.resume_result_label.text()
    page.close()


def test_failed_child_start_cleans_up_and_allows_retry(qapp, monkeypatch):
    monkeypatch.setattr(sys, "executable", "nonexistent-resume-python-92.exe")
    page = Page()
    start_resume_check(page, ["-c", "pass"])
    wait(qapp, page)
    assert "未能启动" in page.resume_result_label.text()
    assert page.resume_button.isEnabled() and page.polls == 1
    page.close()


def test_hung_child_has_explicit_unknown_outcome_without_automatic_retry(qapp):
    page = Page()
    start_resume_check(page, ["-c", "import time;time.sleep(20)"], timeout_ms=50)
    wait(qapp, page)
    assert "超过等待时限" in page.resume_result_label.text() and page.polls == 1
    page.close()
