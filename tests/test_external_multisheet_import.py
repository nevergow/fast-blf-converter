"""Regression: multi-sheet XLSX import, recipe paste, preview/import parity.

Covers:
- A description sheet (more valid rows, auto-selected by inspect) followed by a
  ``record`` sheet. The user selects ``record`` in the real dialog, pastes a
  recipe (absolute ISO time at column 13, string/duration columns 1..4 not
  selected), confirms, re-opens the recipe for editing, and restores the
  project from a saved .fbc file.
- Preview only validates actually selected value columns; unselected text and
  ``HH:mm:ss`` duration columns stay neutral instead of being flagged red.
- Single-sheet XLSX and CSV still import, and genuinely invalid time values
  still fail with concrete diagnostics (sheet / time column / format / counts /
  sample values).
"""

from __future__ import annotations

import copy
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QPlainTextEdit

import fast_blf_core as core
from gui import external_data_panel, external_preview, external_recipes
from gui.external_import_dialog import ExternalImportDialog
from tests.test_c1_c3_external_bench import _write_minimal_xlsx
from tests.test_export_formula import _window
from tests.test_export_formula import app as app  # noqa: F401

GREEN = QColor("#E4F3EA")
RED = QColor("#FBE6E5")

TIME_COL = 13
# Selected numeric columns used by the bench recipe: 序号 + 电流..温度3.
NUMERIC_COLS = [0, 5, 6, 7, 8, 9, 10, 11, 12]
# Unselected text/duration columns (工步类型 = 3, HH:mm:ss 时长 = 4).
TEXT_COLS = [1, 2, 3, 4]

HEADER = [
    "序号", "设备编号", "工站", "工步类型", "唯一时长",
    "电流(A)", "电压(V)", "容量(Ah)", "能量(Wh)", "功率(W)",
    "温度1(℃)", "温度2(℃)", "温度3(℃)", "时间",
]


def _record_rows(n=12, bad_times=()):
    bad = set(bad_times)
    rows = [list(HEADER)]
    for i in range(n):
        time_text = "BAD-TIME" if i in bad else f"2026-11-24 18:52:{33 + i:02d}"
        rows.append([
            i + 1, "BENCH-01", "ST1", "恒流恒压", "00:01:30",
            1.0 + i * 0.01, 3.6, 3.0, 10.0, 14.4, 25.0, 26.0, 27.0,
            time_text,
        ])
    return rows


def _description_rows(n=18):
    # More valid rows than `record`, so inspect auto-selects this first sheet.
    return [["说明", f"第 {i + 1} 条：本工作簿为电芯台架记录"] for i in range(n)]


def _col_name(index: int) -> str:
    return HEADER[index].split("(")[0]


def _record_recipe(inspect_res: dict) -> dict:
    recipe = external_recipes.make_default_recipe_from_inspect(inspect_res)
    recipe["time_config"]["col_index"] = TIME_COL
    recipe["time_config"]["date_col_index"] = None
    recipe["time_config"]["format"] = "iso"
    recipe["columns"] = [
        {"index": i, "name": _col_name(i), "unit": ""} for i in NUMERIC_COLS
    ]
    return external_recipes.validate_recipe(recipe)


def _assert_record_loaded(rec, rows: int) -> None:
    assert rec.status == "ready", rec.error_message
    assert rec.error_message == ""
    assert rec.parsed_rows == rows and rec.failed_time_rows == 0
    assert len(rec.signals) == len(NUMERIC_COLS)
    assert rec.recipe["time_config"]["format"] == "iso"
    assert rec.recipe["time_config"]["col_index"] == TIME_COL
    assert [c["index"] for c in rec.recipe["columns"]] == NUMERIC_COLS


def test_multisheet_gui_import_edit_and_project_restore(app, tmp_path, monkeypatch):  # noqa: F811
    path = tmp_path / "bench_multisheet.xlsx"
    _write_minimal_xlsx(path, {"说明": _description_rows(), "record": _record_rows()})
    insp = core.inspect_external_table(str(path), "record", 60)
    recipe = _record_recipe(insp)
    recipe_text = json.dumps(recipe, ensure_ascii=False)
    seen: dict = {}

    def import_exec(self):
        # Simulate the user in the real dialog opened by MainWindow:
        # auto-selected 说明 → choose record → paste recipe → confirm.
        seen["auto_sheet"] = self._inspect.get("selected_sheet")
        assert seen["auto_sheet"] == "说明"  # the first sheet is auto-selected
        self.show()
        app.processEvents()
        self.combo_sheet.setCurrentIndex(self.combo_sheet.findData("record"))
        app.processEvents()
        assert self._inspect.get("selected_sheet") == "record"

        orig_exec = QDialog.exec
        orig_to_plain = QPlainTextEdit.toPlainText
        monkeypatch.setattr(QDialog, "exec", lambda dlg: QDialog.DialogCode.Accepted)
        monkeypatch.setattr(QPlainTextEdit, "toPlainText", lambda editor: recipe_text)
        try:
            self._on_paste_recipe()
        finally:
            monkeypatch.setattr(QDialog, "exec", orig_exec)
            monkeypatch.setattr(QPlainTextEdit, "toPlainText", orig_to_plain)
        app.processEvents()

        assert self._current_sheet_name() == "record"
        assert self.combo_time_fmt.currentData() == "iso"
        assert int(self.combo_time_col.currentData()) == TIME_COL
        ev = self._evaluate_preview()
        seen["preview"] = ev
        assert ev["ok_time"] == 12 and ev["fail_time"] == 0 and ev["fail_values"] == 0, ev
        # time column green; unselected 工步类型 / 时长 neutral (no red/green brush)
        assert self.table.item(1, TIME_COL).background().color() == GREEN
        assert self.table.item(1, 3).background().style() == Qt.BrushStyle.NoBrush
        assert self.table.item(1, 4).background().style() == Qt.BrushStyle.NoBrush
        # 24-column rows mismatch guard: a real column table was built
        assert self.col_table.rowCount() == len(HEADER)

        self.btn_ok.click()
        return int(self.result())

    with _window(app, with_dbc=False) as win:
        win.quiet_dialogs = False
        monkeypatch.setattr(ExternalImportDialog, "exec", import_exec)
        ids = win.import_external_data_paths([str(path)], auto_recipe=False)
        assert len(ids) == 1
        sid = ids[0]
        rec = win.external_sources.get(sid)
        assert rec is not None
        # build_recipe() ran after the dialog had been hidden/accepted:
        # the sheet must still be `record`, never None / first sheet.
        assert rec.recipe["sheet_name"] == "record", rec.recipe.get("sheet_name")
        assert rec.sheet_name == "record"
        assert seen["preview"]["ok_time"] == 12
        _assert_record_loaded(rec, 12)
        assert seen["auto_sheet"] == "说明"
        app.processEvents()

        # ---- Re-open the saved recipe for editing through the real window ----
        def edit_exec(self):
            seen["edit_initial_sheet"] = self._current_sheet_name()
            seen["edit_recipe_sheet"] = self._recipe.get("sheet_name")
            seen["edit_preview"] = self._evaluate_preview()
            self.show()
            app.processEvents()
            self.btn_ok.click()
            return int(self.result())

        monkeypatch.setattr(ExternalImportDialog, "exec", edit_exec)
        assert win.edit_external_recipe(sid) is True
        app.processEvents()
        assert seen["edit_initial_sheet"] == "record"
        assert seen["edit_recipe_sheet"] == "record"
        ev_edit = seen["edit_preview"]
        assert ev_edit["ok_time"] == 12 and ev_edit["fail_time"] == 0 and ev_edit["fail_values"] == 0, ev_edit
        rec = win.external_sources.get(sid)
        assert rec is not None
        assert rec.recipe["sheet_name"] == "record"
        assert rec.sheet_name == "record"
        _assert_record_loaded(rec, 12)

        # ---- Save project, wipe runtime state, restore from .fbc ----
        fbc = tmp_path / "bench_multisheet.fbc"
        saved = win.save_fbc_project(str(fbc))
        assert saved is not None and fbc.is_file()
        win.external_sources.clear()
        win._refresh_external_view()
        app.processEvents()
        assert win.external_sources.list_sources() == []
        opened = win.open_fbc_project(str(fbc))
        app.processEvents()
        assert opened is not None
        recs = win.external_sources.list_sources()
        assert len(recs) == 1
        rec = recs[0]
        assert rec.recipe["sheet_name"] == "record"
        assert rec.sheet_name == "record"
        _assert_record_loaded(rec, 12)
        names = [str(s.get("name") or "") for s in rec.signals]
        assert not any("工步" in n or "时长" in n for n in names), names


def test_multisheet_import_survives_actual_dialog_visibility(app, tmp_path):  # noqa: F811
    """build_recipe() must not depend on widget visibility after accept()."""
    path = tmp_path / "bench_single_sheet.xlsx"
    _write_minimal_xlsx(path, {"说明": _description_rows(), "record": _record_rows()})
    insp = core.inspect_external_table(str(path), "record", 60)
    recipe = _record_recipe(insp)
    dlg = ExternalImportDialog(file_path=str(path))
    try:
        dlg.show()
        app.processEvents()
        assert dlg._inspect.get("selected_sheet") == "说明"
        dlg.combo_sheet.setCurrentIndex(dlg.combo_sheet.findData("record"))
        dlg.apply_recipe_json_text(json.dumps(recipe, ensure_ascii=False))
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 12 and ev["fail_time"] == 0 and ev["fail_values"] == 0, ev
        dlg.btn_ok.click()
        app.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.isVisible() is False
        built = dlg.build_recipe()
    finally:
        dlg.close()
        dlg.deleteLater()
    assert built["sheet_name"] == "record"
    assert built["time_config"]["format"] == "iso"
    assert built["time_config"]["col_index"] == TIME_COL
    assert [c["index"] for c in built["columns"]] == NUMERIC_COLS
    assert built["data_start_row"] == 1
    assert built["header_columns"] == HEADER


def test_paste_recipe_is_validated_transactionally(app, tmp_path):  # noqa: F811
    path = tmp_path / "bench_validate.xlsx"
    _write_minimal_xlsx(path, {"说明": _description_rows(), "record": _record_rows()})
    insp = core.inspect_external_table(str(path), "record", 60)
    recipe = _record_recipe(insp)
    dlg = ExternalImportDialog(file_path=str(path))
    try:
        dlg.show()
        app.processEvents()
        assert dlg._current_sheet_name() == "说明"

        # Unknown sheet
        bad = copy.deepcopy(recipe)
        bad["sheet_name"] = "不存在的表"
        with pytest.raises(ValueError) as ei:
            dlg.apply_recipe_json_text(json.dumps(bad, ensure_ascii=False))
        assert "工作表不存在" in str(ei.value)
        assert dlg._current_sheet_name() == "说明"
        assert dlg._inspect.get("selected_sheet") == "说明"

        # Tampered header column (recipe says record, actual headers differ)
        bad = copy.deepcopy(recipe)
        bad["header_columns"][0] = "篡改的表头"
        with pytest.raises(ValueError) as ei:
            dlg.apply_recipe_json_text(json.dumps(bad, ensure_ascii=False))
        assert "表头" in str(ei.value) and "record" in str(ei.value)
        assert dlg._current_sheet_name() == "说明"

        # Selected column index outside the actual sheet width
        bad = copy.deepcopy(recipe)
        bad["columns"].append({"index": 99, "name": "越界列", "unit": ""})
        with pytest.raises(ValueError) as ei:
            dlg.apply_recipe_json_text(json.dumps(bad, ensure_ascii=False))
        assert "列索引" in str(ei.value) and "99" in str(ei.value)

        # Time column index outside the actual sheet width
        bad = copy.deepcopy(recipe)
        bad["time_config"]["col_index"] = 99
        with pytest.raises(ValueError) as ei:
            dlg.apply_recipe_json_text(json.dumps(bad, ensure_ascii=False))
        assert "列索引" in str(ei.value) and "99" in str(ei.value)

        # Header fingerprint from another sheet/file (header text unchanged)
        bad = copy.deepcopy(recipe)
        bad["header_fingerprint"] = "0" * 64
        with pytest.raises(ValueError) as ei:
            dlg.apply_recipe_json_text(json.dumps(bad, ensure_ascii=False))
        assert "指纹" in str(ei.value)

        # None of the rejected pastes leaked state into the dialog
        assert dlg._current_sheet_name() == "说明"
        assert dlg._inspect.get("selected_sheet") == "说明"
        assert dlg.combo_time_fmt.currentData() != "iso"
        assert dlg._selected_column_indices() != NUMERIC_COLS
        assert dlg.table.item(1, 1).background().color() != GREEN
        assert dlg.table.item(1, 1) is not None
        assert dlg.table.item(1, 3) is None  # still showing the 2-column 说明 sheet

        # The valid recipe switches to record and applies everything atomically
        dlg.apply_recipe_json_text(json.dumps(recipe, ensure_ascii=False))
        assert dlg._current_sheet_name() == "record"
        assert dlg._inspect.get("selected_sheet") == "record"
        assert dlg.combo_time_fmt.currentData() == "iso"
        assert dlg._selected_column_indices() == NUMERIC_COLS
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 12 and ev["fail_time"] == 0 and ev["fail_values"] == 0, ev
    finally:
        dlg.close()
        dlg.deleteLater()


def test_single_sheet_selected_columns_only_are_validated(app, tmp_path):  # noqa: F811
    path = tmp_path / "single_record.xlsx"
    _write_minimal_xlsx(path, {"record": _record_rows()})
    dlg = ExternalImportDialog(file_path=str(path))
    try:
        dlg.show()
        app.processEvents()
        # Default recipe selects every non-time column → text/duration columns are
        # selected and therefore genuinely flagged red.
        ev0 = dlg._evaluate_preview()
        assert ev0["fail_values"] == len(TEXT_COLS) * 12, ev0
        assert dlg.table.item(1, 3).background().color() == RED
        assert dlg.table.item(1, 4).background().color() == RED

        # Untick 工步类型 / 时长 etc. → neutral display and no abnormal values.
        for col in TEXT_COLS:
            dlg.col_table.item(col, 0).setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 12 and ev["fail_time"] == 0 and ev["fail_values"] == 0, ev
        for col in TEXT_COLS:
            assert dlg.table.item(1, col).background().style() == Qt.BrushStyle.NoBrush
            assert ev["rows"][1]["cells"][col].get("value_ok") is None
        assert dlg._selected_column_indices() == NUMERIC_COLS

        dlg.btn_ok.click()
        app.processEvents()
        assert dlg.isVisible() is False
        recipe = dlg.build_recipe()
    finally:
        dlg.close()
        dlg.deleteLater()
    assert recipe["sheet_name"] == "record"
    assert [c["index"] for c in recipe["columns"]] == NUMERIC_COLS
    assert recipe["time_config"]["format"] == "auto"  # user did not force iso
    assert recipe["header_fingerprint"] == external_preview.header_fingerprint(
        "xlsx", HEADER
    )

    sess = core.open_empty_plot_session(str(tmp_path / "single_cache"))
    try:
        mgr = external_data_panel.ExternalSourceManager()
        rec = external_data_panel.ExternalSourceRecord(
            source_id="single",
            path=str(path),
            recipe=recipe,
            sheet_name=recipe.get("sheet_name"),
        )
        mgr.add_or_update(rec, session=sess)
        assert rec.status == "ready", rec.error_message
        assert rec.parsed_rows == 12 and rec.failed_time_rows == 0
        assert len(rec.signals) == len(NUMERIC_COLS)
        assert rec.sheet_name == "record"
        names = {str(s.get("name") or "") for s in rec.signals}
        assert not any("工步" in n or "时长" in n for n in names), names
    finally:
        sess.close()


def test_csv_import_success_and_invalid_time_diagnostics(app, tmp_path):  # noqa: F811
    good = tmp_path / "good.csv"
    good.write_text(
        "\n".join(
            [",".join(["时间", "转速", "电压"])]
            + [
                f"2026-11-24 18:52:{33 + i:02d},{1000 + i},{12.0 + i}"
                for i in range(5)
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dlg = ExternalImportDialog(file_path=str(good))
    try:
        dlg.show()
        app.processEvents()
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 5 and ev["fail_time"] == 0 and ev["fail_values"] == 0, ev
        dlg.btn_ok.click()
        app.processEvents()
        recipe = dlg.build_recipe()
    finally:
        dlg.close()
        dlg.deleteLater()
    assert recipe["sheet_name"] is None and recipe["file_kind"] == "csv"

    sess = core.open_empty_plot_session(str(tmp_path / "csv_cache"))
    try:
        mgr = external_data_panel.ExternalSourceManager()
        rec = external_data_panel.ExternalSourceRecord(
            source_id="good_csv", path=str(good), recipe=recipe
        )
        mgr.add_or_update(rec, session=sess)
        assert rec.status == "ready", rec.error_message
        assert rec.parsed_rows == 5 and rec.failed_time_rows == 0
    finally:
        sess.close()

    # Real invalid time values in a CSV still fail with concrete diagnostics.
    bad = tmp_path / "bad.csv"
    bad.write_text(
        "时间,转速\nnot-a-time-1,1\nnot-a-time-2,2\nboom,3\n", encoding="utf-8"
    )
    insp = core.inspect_external_table(str(bad), None, 60)
    bad_recipe = external_recipes.make_default_recipe_from_inspect(insp)
    bad_recipe["time_config"]["format"] = "iso"
    bad_recipe = external_recipes.validate_recipe(bad_recipe)
    sess2 = core.open_empty_plot_session(str(tmp_path / "bad_csv_cache"))
    try:
        mgr2 = external_data_panel.ExternalSourceManager()
        rec2 = external_data_panel.ExternalSourceRecord(
            source_id="bad_csv", path=str(bad), recipe=bad_recipe
        )
        with pytest.raises(Exception) as ei:
            mgr2.add_or_update(rec2, session=sess2)
        msg = str(ei.value)
        assert "CSV（无工作表）" in msg
        assert "时间列 0「时间」" in msg
        assert "`iso`" in msg
        assert "失败 3 行" in msg and "成功 0" in msg
        assert "not-a-time-1" in msg and "boom" in msg
        assert rec2.status == "error" and rec2.error_message == msg
        assert rec2.signals == []
    finally:
        sess2.close()


def test_multisheet_invalid_times_report_actual_sheet_and_samples(app, tmp_path):  # noqa: F811
    path = tmp_path / "bad_times_multisheet.xlsx"
    _write_minimal_xlsx(
        path,
        {"说明": _description_rows(), "badtime": _record_rows(n=3, bad_times={0, 1, 2})},
    )
    insp = core.inspect_external_table(str(path), "badtime", 60)
    recipe = _record_recipe(insp)
    assert recipe["sheet_name"] == "badtime"

    sess = core.open_empty_plot_session(str(tmp_path / "bad_multi_cache"))
    try:
        mgr = external_data_panel.ExternalSourceManager()
        rec = external_data_panel.ExternalSourceRecord(
            source_id="badtime",
            path=str(path),
            recipe=recipe,
            sheet_name=recipe.get("sheet_name"),
        )
        with pytest.raises(Exception) as ei:
            mgr.add_or_update(rec, session=sess)
        msg = str(ei.value)
        # Actual sheet / time column / format / counts / sample values.
        assert "工作表「badtime」" in msg
        assert "时间列 13「时间」" in msg
        assert "`iso`" in msg
        assert "成功 0" in msg and "失败 3 行" in msg
        assert "BAD-TIME" in msg
        # Must not silently fall back to the description sheet.
        assert "「说明」" not in msg
        assert rec.status == "error" and rec.error_message == msg
        assert rec.parsed_rows == 0 and rec.failed_time_rows == 0
        assert rec.signals == []
    finally:
        sess.close()
