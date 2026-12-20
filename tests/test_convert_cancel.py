"""End-to-end cancellation via the native API and Qt's real cancel button."""

from pathlib import Path
from threading import Event

import fast_blf_core as core
import pytest
from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

FIX = Path(__file__).resolve().parents[1] / "fixtures"
BLF = str(FIX / "multi_channel.blf")
DBC = str(FIX / "demo.dbc")


def config_at(root, channels):
    return {
        "blf_paths": [BLF],
        "dbc_by_channel": {ch: DBC for ch in channels},
        "selected": {},
        "split_by_message": True,
        "resample_hz": None,
        "export_format": "csv",
        "out_dir": str(root / "export"),
        "temp_dir": str(root / "shards"),
    }


def assert_no_artifacts(config):
    assert not list(Path(config["out_dir"]).glob("**/*"))
    assert not list(Path(config["temp_dir"]).glob("**/*"))


def test_native_cancel_before_start_without_callback_and_fresh_token_succeeds(tmp_path):
    cancelled, fresh = core.CancelToken(), core.CancelToken()
    config = config_at(tmp_path, [1, 2])
    cancelled.cancel()
    cancelled.cancel()
    with pytest.raises(core.CoreError, match=r"^CANCELLED:"):
        core.convert({**config, "cancel_token": cancelled})
    assert_no_artifacts(config)

    report = core.convert({**config, "cancel_token": fresh})
    assert report["ok"] is True
    assert report["total_rows"] == 555
    assert len(report["tables"]) == 3
    assert all(Path(table["path"]).is_file() for table in report["tables"])
    assert not list(Path(config["temp_dir"]).glob("**/*"))


def test_native_zero_matches_without_cancel(tmp_path):
    config = config_at(tmp_path, [99])
    with pytest.raises(core.CoreError, match=r"^EMPTY_RESULT:"):
        core.convert({**config, "cancel_token": core.CancelToken()})
    assert_no_artifacts(config)


def test_legacy_callback_can_cancel_without_token(tmp_path):
    config = config_at(tmp_path, [1, 2])

    def progress(event):
        assert event["phase"] == 1 and event["done"] == 0
        raise RuntimeError("CANCELLED: legacy callback")

    with pytest.raises(core.CoreError, match=r"^CANCELLED:"):
        core.convert(config, progress)
    assert_no_artifacts(config)


def test_qt_cancel_button_reaches_native_worker_without_progress_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FAST_BLF_LOG_DIR", str(tmp_path / "logs"))
    from gui import main

    app = QApplication.instance() or QApplication(["test-convert-cancel"])
    window = main.MainWindow()
    window.quiet_dialogs = True
    release = Event()
    native_events, native_errors, button_enabled = [], [], []
    native_convert = core.convert

    class Gate(QObject):
        entered_decode = Signal()

        @Slot()
        def click_cancel(self):
            try:
                button_enabled.append(window.btn_cancel_task.isEnabled())
                QTest.mouseClick(window.btn_cancel_task, Qt.MouseButton.LeftButton)
            finally:
                release.set()

    gate = Gate()
    gate.entered_decode.connect(gate.click_cancel, Qt.ConnectionType.QueuedConnection)

    def convert_with_gate(config, _worker_progress):
        # Observe real Rust progress only for synchronization. Never call the Worker's
        # callback, which would turn its Python-side flag into a cancellation exception.
        def observe(event):
            native_events.append((event["phase"], event["done"]))
            if len(native_events) == 1:
                gate.entered_decode.emit()
                release.wait(10)

        try:
            return native_convert(config, observe)
        except core.CoreError as exc:
            native_errors.append(str(exc).split(":", 1)[0])
            raise

    try:
        window.show()
        assert window.add_blf_paths([BLF]) == 1
        window.bind_dbc_to_channel(1, DBC)
        window._on_dbc_parse_ok(core.parse_dbc({1: DBC}))
        window._on_scan_ok(core.scan([BLF], {1: DBC}))
        window._restore_selection({"1": {"VehSpd": ["Spd"]}})
        assert window.build_selection() == {"1": {"VehSpd": ["Spd"]}}
        monkeypatch.setattr(core, "convert", convert_with_gate)

        loop = QEventLoop()
        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(loop.quit)
        window.start_convert(out_dir=str(tmp_path / "gui-export"))
        worker = window.convert_worker
        original_config = worker.config
        worker.finished.connect(loop.quit)
        watchdog.start(15_000)
        loop.exec()
        watchdog.stop()

        assert button_enabled == [True]
        assert native_events == [(1, 0)]
        assert native_errors == ["CANCELLED"]
        assert window.convert_worker is None
        assert window.last_report is None and window.last_error is None
        assert not window.btn_cancel_task.isEnabled()
        assert window.entries[0].status == main.STATUS_PENDING
        assert "cancel_token" not in original_config
        assert not list((tmp_path / "gui-export").glob("**/*.csv"))
        assert not list((tmp_path / "gui-export" / ".fast_blf_tmp").glob("**/*"))
    finally:
        release.set()
        window.close()
        app.processEvents()
