"""Automated Qt regressions for custom Y-axis range dialog & locking (Roadmap 3.4)."""
from __future__ import annotations

from pathlib import Path

from time import monotonic

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui import plot_y_range
from test_dbc_enum_gui import KEYS, PLAIN, STANDARD, _mount, _workspace, app as app
from test_dbc_enum_native import recording as recording
from tests.test_dbc_filter import _click_menu_action


def _drive_yrange_modal(trigger, handler):
    seen = {"ok": False, "err": None}
    deadline = monotonic() + 3.0
    timer = QTimer()

    def poll():
        dlg = QApplication.activeModalWidget()
        if isinstance(dlg, plot_y_range.YAxisRangeDialog) and dlg.isVisible():
            timer.stop()
            seen["ok"] = True
            try:
                handler(dlg)
            except BaseException as exc:
                seen["err"] = exc
                dlg.reject()
            return
        if monotonic() >= deadline:
            timer.stop()
            if dlg is not None:
                dlg.reject()

    timer.timeout.connect(poll)
    timer.start(20)
    try:
        trigger()
    finally:
        timer.stop()
    if seen["err"] is not None:
        raise seen["err"]
    return seen["ok"]


def test_parse_y_range_validation():
    assert plot_y_range.parse_y_range("0", "10")[0] == (0.0, 10.0)
    assert plot_y_range.parse_y_range("-5.5", "-1.25")[0] == (-5.5, -1.25)
    assert plot_y_range.parse_y_range("10", "10")[0] is None
    assert plot_y_range.parse_y_range("12", "5")[0] is None
    assert plot_y_range.parse_y_range("abc", "5")[0] is None
    assert plot_y_range.parse_y_range("nan", "5")[0] is None
    assert plot_y_range.parse_y_range("-inf", "5")[0] is None


def test_y_axis_range_dialog_live_validation(app):
    dlg = plot_y_range.YAxisRangeDialog(axis_label="Voltage [V]", current_lo=0.0, current_hi=100.0, is_locked=False)
    try:
        dlg.show()
        app.processEvents()
        assert dlg.btn_ok.isEnabled()
        assert not dlg.btn_auto.isEnabled()
        dlg.edit_min.setText("50")
        dlg.edit_max.setText("50")
        assert not dlg.btn_ok.isEnabled()
        assert dlg.lbl_error.isVisible()
        dlg.edit_max.setText("20")
        assert not dlg.btn_ok.isEnabled()
        dlg.edit_max.setText("120.5")
        assert dlg.btn_ok.isEnabled()
        assert not dlg.lbl_error.isVisible()
    finally:
        dlg.close()


def test_custom_y_axis_range_context_menu_lock_and_reset(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)

        # 1. Lanes view: right-click first Y-axis band -> expands AxisViewPanel & jumps to inline Y-range editor
        bands = ws.canvas._y_axis_bands()
        assert len(bands) >= 2
        _aid0, keys0, band0 = bands[0]
        _aid1, keys1, band1 = bands[1]
        k0, k1 = keys0[0], keys1[0]
        y_pt0 = QPoint(round(band0.center().x()), round(band0.center().y()))
        ws.canvas._last_context_pos = y_pt0.toPointF()

        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.canvas.mapToGlobal(y_pt0)),
            lambda menu: next(
                (a for a in menu.actions() if ("设置 Y 轴范围" in a.text() or "Set Y-Axis Range" in a.text())),
                None,
            ),
        )
        app.processEvents()
        avp = ws.axis_view_panel
        assert avp.isVisible()
        assert (not avp.is_collapsed()) or ws.view_popover.isVisible()
        avp.edit_y_min.setText("100")
        avp.edit_y_max.setText("50")
        QTest.mouseClick(avp.btn_yrange_apply, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.canvas.y_override(k0) is None
        avp.edit_y_min.setText("-20")
        avp.edit_y_max.setText("80")
        QTest.mouseClick(avp.btn_yrange_apply, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.canvas.y_override(k0) == (-20.0, 80.0)
        assert ws.canvas.effective_y_range(k0) == (-20.0, 80.0)

        # Clicking second Y-axis band selects it in AxisViewPanel and displays its current range
        y_pt1 = QPoint(round(band1.center().x()), round(band1.center().y()))
        QTest.mouseClick(ws.canvas, Qt.MouseButton.LeftButton, pos=y_pt1)
        app.processEvents()
        cur_entry = avp._current_y_axis_entry()
        assert cur_entry is not None and k1 in list(cur_entry.get("keys") or [])

        # Lock second lane too, verify X zoom & fit_x preserve both locks
        ws.canvas.set_y_override_keys([k1], 5.0, 15.0)
        ws.canvas.zoom_at(0.5, fetch=False)
        ws.canvas.fit_x()
        assert ws.canvas.y_override(k0) == (-20.0, 80.0)
        assert ws.canvas.y_override(k1) == (5.0, 15.0)

        # Double-clicking first Y-axis band resets ONLY first axis
        QTest.mouseDClick(ws.canvas, Qt.MouseButton.LeftButton, pos=y_pt0)
        app.processEvents()
        assert ws.canvas.y_override(k0) is None
        assert ws.canvas.y_override(k1) == (5.0, 15.0)

        # Right-click second Y-axis band -> "Restore Auto Range" resets second axis
        ws.canvas._last_context_pos = y_pt1.toPointF()
        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.canvas.mapToGlobal(y_pt1)),
            lambda menu: next(
                (a for a in menu.actions() if ("恢复自动范围" in a.text() or "Restore Auto Range" in a.text() or "Reset Auto Range" in a.text())),
                None,
            ),
        )
        assert ws.canvas.y_override(k1) is None

        # 2. Multi-axis & Unit-lanes & Single-axis all hit Y-axis bands and lock properly
        for mode in ("unit_lanes", "multi_axis", "single_axis"):
            ws.canvas.set_mode(mode)
            app.processEvents()
            mbands = ws.canvas._y_axis_bands()
            assert mbands, f"mode={mode} has no Y-axis bands"
            _id, mkeys, mband = mbands[0]
            mpt = QPoint(round(mband.center().x()), round(mband.center().y()))
            hit = plot_y_range.hit_y_axis(ws.canvas, mpt.toPointF())
            assert hit is not None and hit[1] == mkeys
            ws.canvas.set_y_override_keys(mkeys, -5.0, 25.0)
            assert all(ws.canvas.y_override(k) == (-5.0, 25.0) for k in mkeys)
            # Double-click Y-axis band (stacked) or plot center (overlay) resets lock
            if mode == "unit_lanes":
                QTest.mouseDClick(ws.canvas, Qt.MouseButton.LeftButton, pos=mpt)
            else:
                plot_center = QPoint(round(ws.canvas._time_rect().center().x()), round(ws.canvas._time_rect().center().y()))
                QTest.mouseDClick(ws.canvas, Qt.MouseButton.LeftButton, pos=plot_center)
            app.processEvents()
            assert all(ws.canvas.y_override(k) is None for k in mkeys)

        # 3. X-Y view: right-click Y-axis -> jumps to AxisViewPanel inline editor -> set custom range -> double-click resets
        ws.set_xy_signal(PLAIN)
        ws.set_xy_y_signal(STANDARD)
        ws.plot_xy_now()
        app.processEvents()
        xy_rect = ws.xy_canvas._plot_area()
        xy_y_pt = QPoint(round(xy_rect.left() * 0.5), round(xy_rect.center().y()))
        ws.xy_canvas._last_context_pos = xy_y_pt.toPointF()

        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.xy_canvas.mapToGlobal(xy_y_pt)),
            lambda menu: next(
                (a for a in menu.actions() if ("设置 Y 轴范围" in a.text() or "Set Y-Axis Range" in a.text())),
                None,
            ),
        )
        app.processEvents()
        avp.edit_y_min.setText("0")
        avp.edit_y_max.setText("50")
        QTest.mouseClick(avp.btn_yrange_apply, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.xy_canvas.y_override() == (0.0, 50.0)
        assert ws.xy_canvas._view_y == [0.0, 50.0]

        # Double-click X-Y Y-axis band resets lock
        QTest.mouseDClick(ws.xy_canvas, Qt.MouseButton.LeftButton, pos=xy_y_pt)
        app.processEvents()
        assert ws.xy_canvas.y_override() is None
