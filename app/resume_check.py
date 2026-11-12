"""Bounded resume subprocess with explicit transport failures and no raw error echo."""

import json
import sqlite3
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer

from execution.resume_diagnostics import resume_message


def decode_result(raw: bytes, exit_code: int, *, crashed: bool = False) -> dict:
    if crashed:
        return {"ok": False, "reason": "RESUME_PROCESS_EXITED"}
    try:
        result = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        return {
            "ok": False,
            "reason": "RESUME_PROCESS_EXITED" if exit_code else "RESUME_REPORT_INVALID",
        }
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        return {"ok": False, "reason": "RESUME_REPORT_INVALID"}
    if not result["ok"] and not isinstance(result.get("reason"), str):
        return {"ok": False, "reason": "RESUME_REPORT_INVALID"}
    if result["ok"] and exit_code != 0:
        return {"ok": False, "reason": "RESUME_PROCESS_EXITED"}
    return result


def start_resume_check(page, arguments: list[str], *, timeout_ms: int = 180_000) -> None:
    if page._resume_process is not None:
        return
    process = QProcess(page)
    page._resume_process = process
    page.resume_button.setEnabled(False)
    page.resume_result_label.setText("正在核对账户与完整账单，请等待；尚未收到检查结果。")
    process.setWorkingDirectory(str(Path(__file__).resolve().parents[1]))
    process.setProgram(sys.executable)
    environment = QProcessEnvironment.systemEnvironment()
    environment.insert("PYTHONIOENCODING", "utf-8")
    process.setProcessEnvironment(environment)
    process.setArguments(arguments)
    timer = QTimer(process)
    timer.setSingleShot(True)
    failure = None

    def finish(code=0, status=QProcess.ExitStatus.NormalExit):
        if page._resume_process is not process:
            return
        timer.stop()
        result = (
            {"ok": False, "reason": failure}
            if failure
            else decode_result(
                bytes(process.readAllStandardOutput()),
                code,
                crashed=status == QProcess.ExitStatus.CrashExit,
            )
        )
        page.resume_result_label.setText(resume_message(result))
        if hasattr(page, "record_resume_result"):
            try:
                page.record_resume_result(result)
            except (OSError, ValueError, sqlite3.Error):
                page.resume_result_label.setText(
                    page.resume_result_label.text() + " 本次结果未能保存，请稍后重新检查。"
                )
        page._resume_process = None
        page.resume_button.setEnabled(True)
        page.poll_service()
        process.finished.disconnect(finish)
        process.errorOccurred.disconnect(failed)
        timer.timeout.disconnect(timeout)
        process.deleteLater()

    def failed(error):
        nonlocal failure
        if error == QProcess.ProcessError.FailedToStart:
            failure = "RESUME_PROCESS_START_FAILED"
            finish()

    def timeout():
        nonlocal failure
        failure = "RESUME_PROCESS_TIMEOUT"
        process.kill()

    process.finished.connect(finish)
    process.errorOccurred.connect(failed)
    timer.timeout.connect(timeout)
    process.start()
    timer.start(timeout_ms)
