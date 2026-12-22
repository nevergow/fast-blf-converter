"""Roadmap N8 tests: Formula Editor UI Redesign (formatter, catalog, templates, variables, Qt UX)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui import (
    computed_expr,
    formula_catalog,
    formula_editor_widget,
    formula_formatter,
    formula_templates,
    presets as preset_store,
    theme_tokens,
)


@pytest.fixture
def qt_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    preset_store._DIR_CACHE.clear()
    app = QApplication.instance() or QApplication(["pytest-n8"])
    prev_mode = theme_tokens.get_mode()
    theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
    try:
        yield app, cfg
    finally:
        theme_tokens.set_mode(prev_mode)
        preset_store._DIR_CACHE.clear()


def _sample_signals() -> list[dict]:
    return [
        {"key": "ch1/BMS_Status/PackVoltage", "signal": "PackVoltage", "message": "BMS_Status", "channel": 1, "unit": "V"},
        {"key": "ch1/BMS_Status/PackCurrent", "signal": "PackCurrent", "message": "BMS_Status", "channel": 1, "unit": "A"},
        {"key": "ch1/BMS_Status/SOC", "signal": "SOC", "message": "BMS_Status", "channel": 1, "unit": "%"},
        {"key": "ch1/BMS_Cell/CellVoltageMax", "signal": "CellVoltageMax", "message": "BMS_Cell", "channel": 1, "unit": "V"},
        {"key": "ch1/BMS_Cell/CellVoltageMin", "signal": "CellVoltageMin", "message": "BMS_Cell", "channel": 1, "unit": "V"},
        {"key": "ch1/BMS_Thermal/CellTempMax", "signal": "CellTempMax", "message": "BMS_Thermal", "channel": 1, "unit": "°C"},
        {"key": "ch1/BMS_Thermal/CellTempMin", "signal": "CellTempMin", "message": "BMS_Thermal", "channel": 1, "unit": "°C"},
        {"key": "ch2/ESP_Vehicle/VehicleSpeed", "signal": "VehicleSpeed", "message": "ESP_Vehicle", "channel": 2, "unit": "km/h"},
    ]


def test_formatter_precedence_idempotence_and_error_safety() -> None:
    raw = "lowpass([PackVoltage]*[PackCurrent]/1000,0.2)"
    fmt1, err1 = formula_formatter.format_formula(raw)
    assert err1 is None
    assert "lowpass(" in fmt1
    assert "[PackVoltage] * [PackCurrent] / 1000," in fmt1
    assert "0.2" in fmt1
    # Idempotence
    fmt2, err2 = formula_formatter.format_formula(fmt1)
    assert err2 is None
    assert fmt2 == fmt1

    # Syntax error keeps original unchanged and reports actionable message
    broken = "lowpass([PackVoltage"
    out_b, err_b = formula_formatter.format_formula(broken)
    assert out_b == broken
    assert err_b is not None and "括号" in err_b


def test_catalog_categories_and_templates_crud(qt_env) -> None:
    groups = dict(formula_catalog.functions_by_category())
    assert len(groups[formula_catalog.CATEGORY_TIME_SERIES]) == 5
    assert len(groups[formula_catalog.CATEGORY_MATH_COND]) == 18
    assert len(groups[formula_catalog.CATEGORY_MULTI_AGG]) == 6

    # Rebind template extracts placeholders A, B cleanly
    tpl = formula_templates.add_template(
        name="电池功率（低通）",
        expr="lowpass([PackVoltage] * [PackCurrent] / 1000, 0.2)",
        description="计算电池功率并进行低通滤波",
        unit="kW",
        bind_mode="rebind",
    )
    assert tpl.expr == "lowpass(A * B / 1000, 0.2)"
    assert tpl.placeholders == ["A", "B"]
    loaded = formula_templates.load_templates()
    assert len(loaded) == 1 and loaded[0].name == "电池功率（低通）"

    tpl.name = "电池功率 v2"
    assert formula_templates.update_template(tpl) is True
    assert formula_templates.load_templates()[0].name == "电池功率 v2"
    assert formula_templates.delete_template(tpl.id) is True
    assert formula_templates.load_templates() == []


def test_dialog_end_to_end_interactions_variables_and_themes(qt_env) -> None:
    app, _cfg = qt_env
    sigs = _sample_signals()
    preview_calls: list[str] = []

    def fake_preview(spec_json: str) -> dict:
        preview_calls.append(spec_json)
        return {"count": 128436, "vmin": -20.96, "vmax": 87.82, "mean": 36.68}

    existing = computed_expr.ComputedSignalSpec(
        name="电池功率（低通）",
        unit="kW",
        expr="lowpass(\n    [PackVoltage] * [PackCurrent] / 1000,\n    0.2\n)",
        vars={},
    )
    dlg = computed_expr.ComputedSignalDialog(
        available_signals=sigs,
        existing=existing,
        preview_fn=fake_preview,
    )
    dlg.show()
    app.processEvents()

    assert dlg.windowTitle() == "编辑计算信号"
    assert dlg.btn_ok.isEnabled()
    assert "公式有效" in dlg.lbl_status.text()

    # Trial preview updates 4-column summary card
    QTest.mouseClick(dlg.btn_preview, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert len(preview_calls) == 1
    assert dlg._metric_vals["count"].text() == "128,436"
    assert dlg._metric_vals["vmax"].text() == "87.82"
    assert dlg._metric_units["vmax"].text() == "kW"
    assert dlg.btn_preview.text() == "重新试算"

    # Format button is idempotent and preserves validity
    dlg.edit_expr.setText("lowpass([PackVoltage]*[PackCurrent]/1000,0.2)")
    QTest.mouseClick(dlg.btn_format, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert "\n" in dlg.edit_expr.text()
    assert dlg.btn_ok.isEnabled()

    # Drag-and-drop insertion of a signal token into the editor
    md = QMimeData()
    md.setData(formula_editor_widget.MIME_FORMULA_TOKEN, b"[SOC]")
    ev = QDropEvent(
        QPointF(20.0, 20.0),
        Qt.DropAction.CopyAction,
        md,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dlg.edit_expr.dropEvent(ev)
    app.processEvents()
    assert "[SOC]" in dlg.edit_expr.text()

    # Autocomplete trigger on `[Pack`
    dlg.edit_expr.setText("[Pack")
    dlg.edit_expr.setCursorPosition(len("[Pack"))
    dlg.edit_expr.trigger_autocomplete(force=True)
    app.processEvents()
    assert dlg.edit_expr._popup.isVisible()
    assert dlg.edit_expr._popup.accept_current() is True
    assert dlg.edit_expr.text() in ("[PackVoltage]", "[PackCurrent]")

    # Variable persistence & DBC fingerprint unbound detection
    from cli.v2_variables import DbcBindingRecord

    dlg._var_store.upsert(
        name="PackPower",
        unit="kW",
        expr="[PackVoltage] * [PackCurrent] / 1000",
        description="电池电功率",
        dbc_fingerprint=dlg._dbc_fp,
        slot_bindings={
            "PackVoltage": DbcBindingRecord(slot="PackVoltage", signal_key="ch1/BMS_Status/PackVoltage", source_name="PackVoltage", unit="V"),
            "PackCurrent": DbcBindingRecord(slot="PackCurrent", signal_key="ch1/BMS_Status/PackCurrent", source_name="PackCurrent", unit="A"),
        },
    )
    dlg._var_store.upsert(
        name="CoolingPower",
        unit="kW",
        expr="[CoolantFlow] * 4.18",
        description="冷却功率",
        dbc_fingerprint="deadbeef" * 8,
        slot_bindings={
            "CoolantFlow": DbcBindingRecord(slot="CoolantFlow", signal_key="ch1/Thermal/CoolantFlow", source_name="CoolantFlow", unit="L/min"),
        },
    )
    dlg._refresh_variables_state()
    assert len(dlg.resource_panel._variables) == 1
    assert len(dlg.resource_panel._unbound_vars) == 1
    assert dlg.resource_panel._unbound_vars[0]["name"] == "CoolingPower"

    # Referencing saved variable `[PackPower]` compiles cleanly via inline expansion!
    dlg.edit_expr.setText("integral([PackPower]) / 3600")
    app.processEvents()
    assert dlg.btn_ok.isEnabled()

    # Dark theme switch works cleanly without errors
    dlg.apply_theme(theme_tokens.DARK_MODE)
    app.processEvents()
    dlg.close()
