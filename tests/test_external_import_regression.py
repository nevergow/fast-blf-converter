"""Regression tests for external bench-data import state (bug #1).

Covers: dialog defaults to auto-detect + 50-row green preview, auto-loaded
external signals stay visible, survive a BLF re-mount, and survive a
save/restart/restore round trip.
"""

from __future__ import annotations

import json
import struct

from PySide6.QtGui import QColor

import fast_blf_core as core
from gui import external_data_panel, external_recipes
from gui.external_import_dialog import ExternalImportDialog
from tests.test_export_formula import _window
from tests.test_export_formula import app as app  # noqa: F401
from tests.test_n2_v2_inspect import _write_blf_bytes

GREEN = QColor("#E4F3EA")


def _csv(tmp_path):
    p = tmp_path / "bench.csv"
    lines = ["Time(s),Voltage (V),Current (A)"]
    for i in range(20):
        lines.append(f"{i * 0.001:.3f},{4.0 + i * 0.01:.3f},{1.0 + i * 0.1:.3f}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _make_blf_session(tmp_path):
    dbc = tmp_path / "bms.dbc"
    dbc.write_text(
        'VERSION ""\nNS_ :\nBS_:\nBU_: BMS\nBO_ 256 Pack: 8 BMS\n'
        ' SG_ BlfCurr : 0|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        ' SG_ BlfVolt : 16|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n',
        encoding="utf-8",
    )
    frames = [(float(t), 1, 256, struct.pack("<hH4x", int(50 * 10), int(400 * 10))) for t in range(12)]
    blf = tmp_path / "run.blf"
    _write_blf_bytes(blf, frames)
    return core.open_plot_session({
        "blf_paths": [str(blf)],
        "dbc_by_channel": {1: str(dbc)},
        "selected": {"1": {"Pack": ["BlfCurr"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "blf_cache"),
    })


def test_dialog_defaults_auto_with_green_preview(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    dlg = ExternalImportDialog(file_path=csv)
    try:
        assert dlg.combo_time_fmt.currentData() == "auto"
        assert dlg._recipe["time_config"]["format"] == "auto"
        # First data row, time column: probed immediately and shown green.
        item = dlg.table.item(1, 0)
        assert item is not None
        assert item.background().color() == GREEN
        assert "时间失败 0" in dlg.lbl_stats.text()
        assert dlg.table.rowCount() <= 50
    finally:
        dlg.close()
        dlg.deleteLater()


def test_auto_load_visible_then_survives_blf_and_restart(tmp_path):
    csv = _csv(tmp_path)
    insp = core.inspect_external_table(str(csv), None, 50)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["time_config"]["format"] = "auto"

    mgr = external_data_panel.ExternalSourceManager()
    rec = external_data_panel.ExternalSourceRecord(
        source_id="bench", path=str(csv), recipe=recipe,
        file_sha256=str(insp.get("file_sha256") or ""),
    )
    # 1) external-only workspace: an empty session carries the signals.
    empty = core.open_empty_plot_session(str(tmp_path / "ext_cache"))
    try:
        mgr.add_or_update(rec, session=empty)
        assert rec.status == "ready", rec.error_message
        keys = [s["key"] for s in rec.signals]
        assert keys, rec.error_message
        info_keys = {s["key"] for s in (empty.info().get("signals") or [])}
        assert set(keys) <= info_keys
    finally:
        empty.close()

    # 2) re-mount with a BLF session: must not flip back to error.
    sess = _make_blf_session(tmp_path)
    try:
        mgr.sync_all_to_session(sess)
        assert rec.status == "ready", rec.error_message
        assert rec.signals, rec.error_message
        info_keys = {s["key"] for s in (sess.info().get("signals") or [])}
        assert set(keys) <= info_keys
    finally:
        sess.close()

    # 3) restart: recipe is JSON-serializable; a fresh manager restores it.
    saved = json.loads(json.dumps(recipe, ensure_ascii=False))
    mgr2 = external_data_panel.ExternalSourceManager()
    rec2 = external_data_panel.ExternalSourceRecord(
        source_id="bench", path=str(csv), recipe=external_recipes.validate_recipe(saved)
    )
    mgr2.add_or_update(rec2, session=None)
    assert rec2.status == "pending"  # never "Loaded" with an empty signal list
    sess2 = _make_blf_session(tmp_path)
    try:
        mgr2.sync_all_to_session(sess2)
        assert rec2.status == "ready", rec2.error_message
        assert rec2.signals
    finally:
        sess2.close()


def test_load_failure_exposes_specific_reason(tmp_path):
    csv = tmp_path / "bad.csv"
    csv.write_text("Time(s),Value\nnot-a-time,1.0\nstill-bad,2.0\n", encoding="utf-8")
    insp = core.inspect_external_table(str(csv), None, 50)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["time_config"]["format"] = "auto"
    mgr = external_data_panel.ExternalSourceManager()
    rec = external_data_panel.ExternalSourceRecord(source_id="bad", path=str(csv), recipe=recipe)
    sess = core.open_empty_plot_session(str(tmp_path / "bad_cache"))
    try:
        try:
            mgr.add_or_update(rec, session=sess)
        except Exception:  # noqa: BLE001
            pass
        assert rec.status == "error"
        assert rec.error_message and "时间" in rec.error_message
        assert rec.signals == []
        mgr.sync_all_to_session(sess)  # error sources are retried, not skipped forever
    finally:
        sess.close()


def test_gui_import_external_without_blf_makes_signals_visible(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        assert win._active_plot_session() is None
        ids = win.import_external_data_paths([str(csv)])
        assert ids
        rec = win.external_sources.get(ids[0])
        assert rec is not None
        assert rec.status == "ready", rec.error_message
        assert rec.signals
        session = win._active_plot_session()
        assert session is not None
        assert rec.signals[0]["key"] in {
            s["key"] for s in (session.info().get("signals") or [])
        }
        app.processEvents()
