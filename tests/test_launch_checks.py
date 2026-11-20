import json
import os
import time
from decimal import Decimal
from pathlib import Path

import pytest

from execution.launch_checks import StorageUnavailable, process_alive, require_writable_storage


def test_storage_probe_retains_database_bytes_and_cleans_its_own_sidecar(tmp_path):
    database = tmp_path / "history.sqlite3"
    database.write_bytes(b"original ledger bytes")
    require_writable_storage(tmp_path, database)
    assert database.read_bytes() == b"original ledger bytes"
    assert list(tmp_path.iterdir()) == [database]


def test_denied_database_write_is_specific_and_does_not_replace_file(tmp_path, monkeypatch):
    database = tmp_path / "history.sqlite3"
    database.write_bytes(b"preserved")
    original = Path.open

    def denied(path, mode="r", *args, **kwargs):
        if path == database and mode == "r+b":
            raise PermissionError(13, "denied")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(StorageUnavailable) as caught:
        require_writable_storage(tmp_path, database)
    assert caught.value.report()["reason"] == "LOCAL_LEDGER_NOT_WRITABLE"
    assert caught.value.path == database
    assert database.read_bytes() == b"preserved"


def test_sidecar_denial_is_not_misreported_as_read_only_file(tmp_path, monkeypatch):
    original = Path.open

    def denied(path, mode="r", *args, **kwargs):
        if path.name.startswith(".storage-check-"):
            raise PermissionError(13, "directory denied")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(StorageUnavailable) as caught:
        require_writable_storage(tmp_path)
    assert caught.value.path == tmp_path
    assert list(tmp_path.iterdir()) == []


def test_storage_denial_prevents_spawn_and_even_credential_loading(tmp_path, monkeypatch):
    from execution import service

    def denied():
        raise StorageUnavailable(tmp_path, PermissionError(13, "denied"))

    def forbidden(*args, **kwargs):
        raise AssertionError("No process or credential access after storage failure")

    monkeypatch.setattr(service, "check_startup_storage", denied)
    monkeypatch.setattr(service, "spawn_detached", forbidden)
    monkeypatch.setattr(service, "client_from_local_env", forbidden)
    with pytest.raises(StorageUnavailable):
        service.spawn_okx_service(tmp_path / ".env", Decimal(100), 3)
    with pytest.raises(StorageUnavailable):
        service.run_service(tmp_path / ".env", Decimal(100), 3)


def page_with_account(qapp, tmp_path, monkeypatch):
    from app.pages import okx_trading

    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: None)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "unused.env")
    page.account_read = {
        "history_path": str(tmp_path / "not-started.sqlite3"),
        "available_usdt": "1000",
        "connected": True,
        "mode": "demo",
        "account_mode": "2",
        "position_mode": "net_mode",
        "trade_permission": True,
        "observed_at_ms": time.time_ns() // 1_000_000,
    }
    page.poll_service()
    assert page.start_button.isEnabled()
    return page


def test_storage_failure_is_immediate_and_survives_polling(qapp, tmp_path, monkeypatch):
    page = page_with_account(qapp, tmp_path, monkeypatch)

    def denied(*args, **kwargs):
        raise StorageUnavailable(tmp_path, PermissionError(13, "denied"))

    monkeypatch.setattr("app.pages.okx_trading.spawn_okx_service", denied)
    page.start_service()
    assert page._launch_requested_ms is None and page.start_button.isEnabled()
    assert "无法写入" in page.overview.reason.text()
    page.poll_service()
    assert "无法写入" in page.runtime_status.text()


def test_creation_failure_is_visible_without_uncaught_qt_exception(qapp, tmp_path, monkeypatch):
    page = page_with_account(qapp, tmp_path, monkeypatch)

    def denied(*args, **kwargs):
        raise OSError("synthetic failure containing text not safe to echo")

    monkeypatch.setattr("app.pages.okx_trading.spawn_okx_service", denied)
    page.start_service()
    assert "进程创建失败" in page.runtime_status.text()
    assert "synthetic" not in page.runtime_status.text()
    assert page.start_button.isEnabled()


def test_pending_start_cannot_be_duplicated_or_confirmed_by_old_snapshot(
    qapp, tmp_path, monkeypatch
):
    page = page_with_account(qapp, tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(
        "app.pages.okx_trading.spawn_okx_service", lambda *a, **k: calls.append(1) or 55
    )
    monkeypatch.setattr("app.pages.okx_trading.process_alive", lambda _: True)
    page.start_service()
    page.poll_service()
    page.start_service()
    assert calls == [1] and not page.start_button.isEnabled()
    page._summary_snapshot = {"pid": 55, "started_at_ms": 1, "heartbeat_ms": 1}
    page._launch_requested_ms -= 61_000
    page._show_launch_state()
    assert "超过1分钟" in page.runtime_status.text()
    assert not page.start_button.isEnabled()
    requested = page._launch_requested_ms
    page._summary_snapshot = {"pid": 55, "started_at_ms": requested, "heartbeat_ms": requested}
    page._show_launch_state()
    assert page._launch_requested_ms is None


def test_exited_worker_is_failed_not_running_even_with_old_history(qapp, tmp_path, monkeypatch):
    page = page_with_account(qapp, tmp_path, monkeypatch)
    monkeypatch.setattr("app.pages.okx_trading.process_alive", lambda _: False)
    page._service_pid = 55
    page._launch_requested_ms = time.time_ns() // 1_000_000
    page._summary_snapshot = {"pid": 33, "started_at_ms": 1, "heartbeat_ms": 1}
    page._show_launch_state()
    assert page._launch_requested_ms is None
    assert "已退出" in page.overview.reason.text()


def test_storage_diagnostic_entry_never_invokes_a_worker(tmp_path, monkeypatch):
    from app.frozen_entry import main

    def denied():
        raise StorageUnavailable(tmp_path, PermissionError(13, "denied"))

    monkeypatch.setattr("execution.service.check_startup_storage", denied)
    monkeypatch.setattr("app.frozen_entry.restore_stdio", lambda: None)
    output = tmp_path / "report.json"
    assert main(["--check-storage", str(output)]) == 1
    report = json.loads(output.read_bytes())
    assert not report["ok"] and report["orders_submitted"] == 0
    assert report["permissions_changed"] is False


def test_current_process_probe_does_not_require_termination_permission():
    assert process_alive(os.getpid()) is True
    assert process_alive(-1) is None


def test_probe_name_collision_never_deletes_a_preexisting_file(tmp_path, monkeypatch):
    from types import SimpleNamespace

    original = tmp_path / ".storage-check-existing.tmp"
    original.write_bytes(b"keep")
    monkeypatch.setattr("execution.launch_checks.uuid4", lambda: SimpleNamespace(hex="existing"))
    with pytest.raises(StorageUnavailable):
        require_writable_storage(tmp_path)
    assert original.read_bytes() == b"keep"
