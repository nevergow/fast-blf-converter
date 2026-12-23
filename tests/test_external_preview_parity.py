"""Task #2 regression: preview green == import success (Rust single source of truth),
Excel-like custom time formats, trailing `s` cleaning, instant pending refresh.
"""

from __future__ import annotations

import json

import pytest
from PySide6.QtGui import QColor

import fast_blf_core as core
from gui import external_data_panel, external_preview, external_recipes, external_source_preflight
from gui.external_import_dialog import ExternalImportDialog
from tests.test_c1_c3_external_bench import _write_minimal_xlsx
from tests.test_export_formula import _window
from tests.test_export_formula import app as app  # noqa: F401

GREEN = QColor("#E4F3EA")
RED = QColor("#FBE6E5")


def _suffix_rows(n=10):
    rows = [["时间", "转速", "电压"]]
    for i in range(n):
        rows.append([f"2026/11/24 18:52:{33 + i:02d}.0s", 1000 + i, 12.0 + i])
    return rows


def _write_csv(path, rows):
    path.write_text("\n".join(",".join(map(str, r)) for r in rows) + "\n", encoding="utf-8")
    return path


def _rec_from_dialog(dlg, source_id="src"):
    recipe = external_recipes.validate_recipe(dlg.build_recipe())
    return external_data_panel.ExternalSourceRecord(
        source_id=source_id, path=dlg._file_path, recipe=recipe
    )


def _custom_preview_and_import(path, tmp_path):
    dlg = ExternalImportDialog(file_path=path)
    try:
        dlg._apply_custom_format_preset(external_preview.PREVIEW_TIME_FORMAT_PRESETS[0])
        assert dlg.combo_time_fmt.currentData() == external_preview.CUSTOM_FORMAT_OPTION
        assert dlg.edit_custom_fmt.isEnabled()
        assert dlg.edit_custom_fmt.text() == 'yyyy/MM/dd HH:mm:ss.f"s"'
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 10 and ev["fail_time"] == 0, ev
        assert dlg.table.item(1, 0).background().color() == GREEN
        rec = _rec_from_dialog(dlg)
        assert rec.recipe["time_config"]["format"].startswith("custom:")
    finally:
        dlg.close()
        dlg.deleteLater()

    sess = core.open_empty_plot_session(str(tmp_path / "custom_cache"))
    try:
        mgr = external_data_panel.ExternalSourceManager()
        mgr.add_or_update(rec, session=sess)
        assert rec.status == "ready", rec.error_message
        assert rec.parsed_rows == 10
        assert len(rec.signals) == 2
    finally:
        sess.close()
    return rec


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_suffix_preview_green_then_import_succeeds(app, tmp_path, kind):  # noqa: F811
    rows = _suffix_rows()
    if kind == "csv":
        path = _write_csv(tmp_path / "suffix.csv", rows)
    else:
        path = tmp_path / "suffix.xlsx"
        _write_minimal_xlsx(path, {"Sheet1": rows})

    dlg = ExternalImportDialog(file_path=path)
    try:
        # default: auto + strip_time_suffix=True → every data time cell green
        assert dlg.chk_time_suffix.isChecked()
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 10, ev
        assert ev["fail_time"] == 0, ev
        assert ev["data_rows"] == 10
        assert dlg.table.item(1, 0).background().color() == GREEN
        assert "有效时间 10 行" in dlg.lbl_stats.text()
        rec = _rec_from_dialog(dlg)
        assert rec.recipe["cleaning"]["strip_time_suffix"] is True
        assert rec.recipe["time_config"]["format"] == "auto"
    finally:
        dlg.close()
        dlg.deleteLater()

    sess = core.open_empty_plot_session(str(tmp_path / f"{kind}_cache"))
    try:
        mgr = external_data_panel.ExternalSourceManager()
        mgr.add_or_update(rec, session=sess)
        assert rec.status == "ready", rec.error_message
        assert rec.parsed_rows == 10
        assert len(rec.signals) == 2
        info = sess.info()
        keys = {s["key"] for s in (info.get("signals") or [])}
        assert {s["key"] for s in rec.signals} <= keys
    finally:
        sess.close()

    # custom Excel-like format (preset includes the "s" literal) also works.
    _custom_preview_and_import(path, tmp_path)


def test_cleaning_suffix_toggle_and_custom_literal(app, tmp_path):  # noqa: F811
    path = _write_csv(tmp_path / "suffix_off.csv", _suffix_rows())
    dlg = ExternalImportDialog(file_path=path)
    try:
        dlg.chk_time_suffix.setChecked(False)
        dlg._apply_custom_format_preset(external_preview.PREVIEW_TIME_FORMAT_PRESETS[0])
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 10, ev  # raw "…s" matches the literal "s"
        assert dlg.table.item(1, 0).background().color() == GREEN
        assert dlg.build_recipe()["cleaning"]["strip_time_suffix"] is False
    finally:
        dlg.close()
        dlg.deleteLater()


def test_bad_custom_format_turns_preview_red_with_warning(app, tmp_path):  # noqa: F811
    path = _write_csv(tmp_path / "badfmt.csv", _suffix_rows())
    dlg = ExternalImportDialog(file_path=path)
    try:
        dlg._apply_custom_format_preset("yyyy/MM/dd HH:mm:ss\"unclosed")
        ev = dlg._evaluate_preview()
        assert ev["ok_time"] == 0, ev
        assert "格式" in str(ev.get("format_error") or "") or ev.get("format_error")
        assert dlg.table.item(1, 0).background().color() == RED
        assert "有效时间 0 行" in dlg.lbl_stats.text()
        assert dlg.lbl_warning.isVisible() or dlg.lbl_warning.text()
        with pytest.raises(Exception):
            dlg.build_recipe()
    finally:
        dlg.close()
        dlg.deleteLater()


def test_recipe_validation_accepts_custom_and_suffix(tmp_path):
    path = _write_csv(tmp_path / "r.csv", _suffix_rows())
    insp = core.inspect_external_table(str(path), None, 50)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["time_config"]["format"] = 'custom:yyyy/MM/dd HH:mm:ss.f"s"'
    recipe["cleaning"]["strip_time_suffix"] = True
    ok = external_recipes.validate_recipe(recipe)
    assert ok["time_config"]["format"].startswith("custom:")
    assert ok["cleaning"]["strip_time_suffix"] is True
    bad = dict(recipe)
    bad["time_config"] = dict(recipe["time_config"], format="custom:")
    with pytest.raises(Exception):
        external_recipes.validate_recipe(bad)

    schema = json.loads(open("docs/schemas/external_recipe_v1.schema.json", encoding="utf-8").read())
    assert "strip_time_suffix" in schema["properties"]["cleaning"]["properties"]
    assert "oneOf" in schema["properties"]["time_config"]["properties"]["format"]


def test_pending_refreshes_immediately_without_session(tmp_path):
    path = _write_csv(tmp_path / "pending.csv", _suffix_rows())
    insp = core.inspect_external_table(str(path), None, 50)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["time_config"]["format"] = "auto"
    mgr = external_data_panel.ExternalSourceManager()
    rec = external_data_panel.ExternalSourceRecord(source_id="pend", path=str(path), recipe=recipe)
    mgr.add_or_update(rec, session=None)
    assert rec.status == "pending"
    res = external_source_preflight.refresh_record_without_session(rec)
    assert res["ok"], res
    assert rec.status == "ready"
    assert rec.parsed_rows == 10 and len(rec.signals) == 2
    assert rec.error_message == ""

    # bad recipe without a session → concrete error, never silently pending
    rec.recipe["time_config"]["format"] = "custom:yyyy/MM/dd QQ"
    res = external_source_preflight.refresh_record_without_session(rec)
    assert not res["ok"]
    assert rec.status == "error" and rec.error_message
    assert rec.signals == []


def test_gui_import_csv_and_xlsx_with_suffix_no_bad_config(app, tmp_path):  # noqa: F811
    csv_path = _write_csv(tmp_path / "gui.csv", _suffix_rows())
    xlsx_path = tmp_path / "gui.xlsx"
    _write_minimal_xlsx(xlsx_path, {"Sheet1": _suffix_rows()})
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv_path), str(xlsx_path)])
        assert len(ids) == 2
        for sid in ids:
            rec = win.external_sources.get(sid)
            assert rec is not None
            assert rec.status == "ready", rec.error_message
            assert "未解析出任何有效时间行" not in rec.error_message
            assert rec.parsed_rows == 10 and len(rec.signals) == 2
        assert win._active_plot_session() is not None
        app.processEvents()
