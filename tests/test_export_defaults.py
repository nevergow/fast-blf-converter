"""Automated unit & Qt regressions for saving/restoring default export config (Roadmap 3.6)."""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui import export_defaults, main as gui_main, presets as preset_store


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_export_defaults_persistence_and_output_dir_resolution(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(cfg_dir))
    preset_store._DIR_CACHE.clear()

    assert export_defaults.load_export_defaults() is None
    saved_path = export_defaults.save_export_defaults({
        "export_format": "parquet",
        "time_format": "absolute",
        "split_by_message": False,
        "resample_hz": 100.0,
        "fill_policy": "linear",
        "ffill_max_gap_ms": 50.0,
        "decode_enum_text": True,
        "export_computed": False,
        "out_dir_rule": export_defaults.OUT_DIR_RULE_FIXED,
        "out_dir_custom": str(tmp_path / "out_fixed"),
    })
    assert saved_path.is_file()
    # Must NOT pollute *.json preset scans
    assert preset_store.scan_presets() == ([], 0)

    loaded = export_defaults.load_export_defaults()
    assert loaded is not None
    assert loaded["export_format"] == "parquet"
    assert loaded["time_format"] == "absolute"
    assert loaded["split_by_message"] is False
    assert loaded["resample_hz"] == 100.0
    assert loaded["fill_policy"] == "linear"
    assert loaded["ffill_max_gap_ms"] == 50.0
    assert loaded["decode_enum_text"] is True
    assert loaded["export_computed"] is False
    assert loaded["out_dir_rule"] == export_defaults.OUT_DIR_RULE_FIXED
    assert loaded["out_dir_custom"] == str(tmp_path / "out_fixed")

    # Output directory rules
    src = tmp_path / "logs" / "drive.blf"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"")
    assert export_defaults.resolve_output_dir("ask", "", str(src)) is None
    assert export_defaults.resolve_output_dir("source_dir", "", str(src)) == str(src.parent)
    fixed = tmp_path / "custom_out"
    assert export_defaults.resolve_output_dir("fixed_dir", str(fixed), str(src)) == str(fixed)
    assert fixed.is_dir()


def test_mainwindow_save_export_defaults_and_auto_restore(app, tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg_gui"
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    preset_store._DIR_CACHE.clear()

    fixed_out = tmp_path / "fixed_export"
    win1 = gui_main.MainWindow()
    try:
        win1.switch_workspace("convert", animate=False, persist=False)
        win1.apply_export_policy({
            "export_format": "parquet",
            "time_format": "unix_s",
            "split_by_message": False,
            "resample_hz": 50.0,
            "fill_policy": "linear",
            "decode_enum_text": True,
            "export_computed": False,
            "out_dir_rule": export_defaults.OUT_DIR_RULE_FIXED,
            "out_dir_custom": str(fixed_out),
        })
        QTest.mouseClick(win1.btn_save_export_defaults, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert export_defaults.defaults_path().is_file()
    finally:
        win1.close()
        app.processEvents()

    # Re-open a fresh MainWindow -> automatically restores saved default export configuration
    win2 = gui_main.MainWindow()
    try:
        pol = win2.current_export_defaults()
        assert pol["export_format"] == "parquet"
        assert pol["time_format"] == "unix_s"
        assert pol["split_by_message"] is False
        assert pol["resample_hz"] == 50.0
        assert pol["fill_policy"] == "linear"
        assert pol["decode_enum_text"] is True
        assert pol["export_computed"] is False
        assert pol["out_dir_rule"] == export_defaults.OUT_DIR_RULE_FIXED
        assert pol["out_dir_custom"] == str(fixed_out)
        # Preset export policy schema remains strictly backwards-compatible
        assert "out_dir_rule" not in win2.current_export_policy()
    finally:
        win2.close()
        app.processEvents()
