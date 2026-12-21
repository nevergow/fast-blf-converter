"""End-to-end GUI regression tests covering all 10 UI/UX optimizations."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QNativeGestureEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from gui import check_delegate, computed_expr, i18n, main as gui_main, plot_format, plot_signal_menu, plot_view, presets as preset_store, signal_tree, theme_tokens
from gui.main import DbcFilterMode, MainWindow
from tests.test_dbc_enum_gui import KEYS, PLAIN, STANDARD, _mount, _workspace, app as app, recording as recording  # noqa: F401
from tests.test_dbc_filter import _click_menu_action  # noqa: F401
import fast_blf_core as core


def _make_static_ws(qapp, *, include_computed: bool = False) -> plot_view.PreviewWorkspace:
    ws = plot_view.PreviewWorkspace()
    ws.resize(1280, 780)
    series = [
        {
            "channel": 1, "message": "EEC1", "signal": "EngSpeed", "unit": "rpm",
            "t": [0.0, 5.0, 10.0], "min": [800.0, 3200.0, 1500.0],
            "max": [800.0, 3200.0, 1500.0], "mean": [800.0, 3200.0, 1500.0],
        },
        {
            "channel": 1, "message": "ESP", "signal": "VehSpd", "unit": "km/h",
            "t": [0.0, 5.0, 10.0], "min": [0.0, 80.0, 60.0],
            "max": [0.0, 80.0, 60.0], "mean": [0.0, 80.0, 60.0],
        },
    ]
    if include_computed:
        series.append({
            "key": "calc/power_est", "channel": 0, "message": "calc", "signal": "PowerEst", "unit": "kW",
            "t": [0.0, 5.0, 10.0], "min": [10.0, 120.0, 55.0],
            "max": [10.0, 120.0, 55.0], "mean": [10.0, 120.0, 55.0],
        })
    ws.set_static_data(
        {"t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "", "series": series},
        settings={"mode": "lanes"},
    )
    ws.selected_panel.set_items(series, session_active=True)
    ws.show()
    qapp.processEvents()
    return ws


def test_item1_axis_panel_y_range_click_and_apply(app):
    ws = _make_static_ws(app)
    try:
        ws.set_legend_visible(True)
        ws.axis_view_panel.set_collapsed(False)
        app.processEvents()
        bands = ws.canvas._y_axis_bands()
        assert len(bands) == 2
        _aid0, keys0, band0 = bands[0]
        _aid1, keys1, band1 = bands[1]
        # Clicking 2nd Y-axis selects it in AxisViewPanel
        pt1 = QPoint(round(band1.center().x()), round(band1.center().y()))
        QTest.mouseClick(ws.canvas, Qt.MouseButton.LeftButton, pos=pt1)
        app.processEvents()
        entry = ws.axis_view_panel._current_y_axis_entry()
        assert entry is not None and keys1[0] in entry["keys"]
        # Editing min/max in AxisViewPanel locks Y range on canvas
        ws.axis_view_panel.edit_y_min.setText("-10")
        ws.axis_view_panel.edit_y_max.setText("150")
        QTest.mouseClick(ws.axis_view_panel.btn_yrange_apply, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.canvas.y_override(keys1[0]) == (-10.0, 150.0)
        # Clicking Reset Auto restores automatic range
        QTest.mouseClick(ws.axis_view_panel.btn_yrange_auto, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.canvas.y_override(keys1[0]) is None
    finally:
        ws.close()


def test_item2_and_item3_popout_redock_pin_and_minimal_hud(app):
    ws = _make_static_ws(app)
    try:
        # Item 2: Right sidebar pin button exists and emits pin state
        pin_events: list[bool] = []
        ws.right_sidebar_pin_changed.connect(pin_events.append)
        ws.set_legend_visible(True)
        app.processEvents()
        assert ws.selected_panel.btn_pin.isVisible()
        assert ws.is_right_sidebar_pinned() is True
        ws.selected_panel.btn_pin.click()
        app.processEvents()
        assert pin_events[-1] is False
        assert ws.is_right_sidebar_pinned() is False
        ws.selected_panel.btn_pin.click()
        app.processEvents()
        assert pin_events[-1] is True
        assert ws.is_right_sidebar_pinned() is True

        # Item 3a: Pop out Legend panel -> floats in legend_popover; close -> re-docks to right pane
        ws.selected_panel.btn_popout.click()
        app.processEvents()
        assert ws.legend_popover.isVisible()
        assert ws.selected_panel.parent() is not ws._right_pane
        ws.legend_popover.close()
        app.processEvents()
        assert not ws.legend_popover.isVisible()
        assert ws._right_pane.isVisible()
        assert ws.selected_panel.btn_popout.isVisible()

        # Item 3b: Pop out AxisViewPanel -> floats in view_popover; close -> re-docks to right pane
        ws.axis_view_panel.btn_popout.click()
        app.processEvents()
        assert ws.view_popover.isVisible()
        ws.view_popover.close()
        app.processEvents()
        assert not ws.view_popover.isVisible()
        assert ws.axis_view_panel.btn_popout.isVisible()

        # Item 3c: Ultra-minimal default HUD hides secondary buttons; customizable toggle reveals & persists them
        assert ws.floating_hud.isVisible()
        assert ws.btn_fit_all.isVisible()
        assert ws.btn_single_cursor.isVisible()
        assert ws.btn_ab.isVisible()
        assert ws.btn_hud_customize.isVisible()
        assert not ws.btn_ref_lines.isVisible()
        assert not ws.btn_style.isVisible()
        assert not ws.btn_undo.isVisible()
        assert not ws.btn_equal_lanes.isVisible()
        assert not ws.btn_hud_copy_img.isVisible()

        for tid in ("ref_lines", "view_popover", "screenshot"):
            ws.set_hud_tool_visible(tid, True, persist=False)
        app.processEvents()
        assert ws.btn_ref_lines.isVisible()
        assert ws.btn_style.isVisible()
        assert ws.btn_hud_copy_img.isVisible()
        assert set(ws.plot_settings()["hud_tools"]) == {"ref_lines", "view_popover", "screenshot"}
    finally:
        ws.view_popover.hide()
        ws.legend_popover.hide()
        ws.close()


def test_item4_and_item10_computed_menu_everywhere_and_collapsible_chips(app):
    ws = _make_static_ws(app, include_computed=True)
    try:
        comp_key = "calc/power_est"
        edited: list[str] = []
        ws.computed_edit_requested.connect(edited.append)

        # Item 10a: Collapsible SignalChipStrip visible in ALL time views (including lanes & unit_lanes)
        for mode in ("lanes", "unit_lanes", "multi_axis", "single_axis"):
            ws.apply_mode(mode)
            app.processEvents()
            assert ws.signal_chip_strip.isVisible(), f"chip strip should be visible in {mode}"
            assert len(ws.signal_chip_strip._chip_frames) == 3

        # Collapse & expand chip strip
        ws.signal_chip_strip.btn_collapse.click()
        app.processEvents()
        assert ws.signal_chip_strip.is_collapsed() is True
        assert ws.signal_chip_strip.height() == ws.signal_chip_strip.COLLAPSED_H
        ws.signal_chip_strip.btn_collapse.click()
        app.processEvents()
        assert ws.signal_chip_strip.is_collapsed() is False
        assert ws.signal_chip_strip.height() == ws.signal_chip_strip.EXPANDED_H

        # Item 10b & Item 4: Comprehensive signal menu via chip ··· contains style, color, y_range, hide, solo, remove, edit_computed
        menu_actions: list[str] = []

        def inspect_and_click_edit(menu: QMenu):
            menu_actions[:] = [a.text() for a in menu.actions() if not a.isSeparator()]
            return next((a for a in menu.actions() if "编辑计算公式" in a.text() or "Edit Formula" in a.text()), None)

        _click_menu_action(
            lambda: ws._show_signal_action_menu(comp_key, ws.mapToGlobal(QPoint(200, 200))),
            inspect_and_click_edit,
        )
        assert edited == [comp_key]
        joined = " | ".join(menu_actions).lower()
        assert ("曲线样式" in joined or "curve style" in joined)
        assert ("颜色" in joined or "color" in joined)
        assert ("y 轴范围" in joined or "y-axis range" in joined)
        assert ("隐藏" in joined or "hide" in joined)
        assert ("独奏" in joined or "solo" in joined)
        assert ("移出" in joined or "remove" in joined)

        # Item 4b: Canvas Y-axis right-click on computed lane also offers Edit Formula
        ws.apply_mode("lanes")
        app.processEvents()
        bands = ws.canvas._y_axis_bands()
        comp_band = next(b for _aid, ks, b in bands if comp_key in ks)
        pt = QPoint(round(comp_band.center().x()), round(comp_band.center().y()))
        ws.canvas._last_context_pos = pt.toPointF()
        edited.clear()
        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.canvas.mapToGlobal(pt)),
            lambda m: next((a for a in m.actions() if "编辑计算公式" in a.text() or "Edit Formula" in a.text()), None),
        )
        assert edited == [comp_key]

        # Item 4c: LiveReadoutPanel right-click on computed row also offers Edit Formula
        ws.live_readouts.set_expanded(True)
        app.processEvents()
        row_idx = next(r for r in range(ws.live_readouts.model.rowCount()) if ws.live_readouts.model.row_key(r) == comp_key)
        cell_pos = ws.live_readouts.table.visualRect(ws.live_readouts.model.index(row_idx, 0)).center()
        tvp = ws.live_readouts.table.viewport()
        edited.clear()
        _click_menu_action(
            lambda: QApplication.sendEvent(
                tvp, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, cell_pos, tvp.mapToGlobal(cell_pos))
            ),
            lambda m: next((a for a in m.actions() if "编辑计算公式" in a.text() or "Edit Formula" in a.text()), None),
        )
        assert edited == [comp_key]
    finally:
        ws.close()


def test_item6_trackpad_pinch_zoom_and_wheel_direction(app):
    ws = _make_static_ws(app)
    try:
        # Wheel zoom delta respects inverted flag (scroll forward = zoom in > 0)
        class _FakeWheel:
            def __init__(self, dy: int, inverted: bool = False):
                self._dy = dy
                self._inv = inverted

            def angleDelta(self):
                return QPoint(0, self._dy)

            def pixelDelta(self):
                return QPoint(0, 0)

            def inverted(self):
                return self._inv

        assert plot_format.wheel_zoom_delta(_FakeWheel(120, False)) > 0
        assert plot_format.wheel_zoom_delta(_FakeWheel(-120, False)) < 0
        assert plot_format.wheel_zoom_delta(_FakeWheel(-120, True)) > 0
        assert plot_format.wheel_zoom_delta(_FakeWheel(120, True)) < 0

        # Trackpad pinch-to-zoom on PlotCanvas: factor < 1 zooms in, factor > 1 zooms out
        center = ws.canvas._time_rect().center()
        v0, v1 = ws.canvas._view
        span0 = v1 - v0
        ws.canvas.pinch_zoom_at(center, 0.7)
        z0, z1 = ws.canvas._view
        assert (z1 - z0) < span0 * 0.85
        ws.canvas.pinch_zoom_at(center, 1.4)
        u0, u1 = ws.canvas._view
        assert (u1 - u0) > (z1 - z0) * 1.15
    finally:
        ws.close()


def test_item5_item7_item8_item9_mainwindow_integration(app, recording, tmp_path: Path, monkeypatch, request):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FAST_BLF_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    monkeypatch.setattr(preset_store, "config_dir", lambda: cfg_dir)
    monkeypatch.setattr(theme_tokens, "load_last_workspace", lambda: "preview")
    monkeypatch.setattr(theme_tokens, "save_last_workspace", lambda _m: None)
    monkeypatch.setattr(theme_tokens, "load_ui_prefs", lambda: {
        "restore_last_workspace": False,
        "show_frequent_signals": True,
        "auto_check_updates": False,
    })
    prev_lang = i18n.get_language_pref()
    i18n.set_language_pref("zh")
    request.addfinalizer(lambda: i18n.set_language_pref(prev_lang))
    theme_tokens.set_reduce_motion(True)
    win = MainWindow()
    win.quiet_dialogs = True
    win.set_language_mode("zh", persist=False)
    try:
        win.resize(1380, 860)
        win.show()
        app.processEvents()

        # Item 5: Left & right sidebar toggles are symmetric pure-icon 28x28 buttons
        assert win.btn_source_pill.objectName() == "sidebarToggleBtn"
        assert win.preview_workspace.btn_legend.objectName() == "sidebarToggleBtn"
        assert win.btn_source_pill.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
        assert win.preview_workspace.btn_legend.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
        assert win.btn_source_pill.size() == win.preview_workspace.btn_legend.size()

        # Item 7: Alignment & consistent heights in topbar and batch export header
        assert win.btn_source_pill.height() == win.preview_workspace.btn_legend.height() == 28
        assert win.preview_workspace.btn_start_preview.height() == 28
        win.switch_workspace("convert", animate=False, persist=False)
        app.processEvents()
        assert win.btn_add_blf_dashed.height() == win.btn_queue_parse_toggle.height() == win.btn_queue_remove.height() == 26
        assert (
            win.btn_add_blf_dashed.geometry().center().y()
            == win.btn_queue_parse_toggle.geometry().center().y()
            == win.btn_queue_remove.geometry().center().y()
        )
        win.switch_workspace("preview", animate=False, persist=False)
        app.processEvents()

        # Load real DBC + BLF WITHOUT running BLF scan
        win.add_blf_paths(list(recording["blf_paths"]))
        for ch_key, dbc_path in recording["dbc_by_channel"].items():
            win.bind_dbc_to_channel(int(ch_key), str(dbc_path))
        win.preview_btn_rescan.click()
        for _ in range(120):
            app.processEvents()
            if win.dbc_worker is None and STANDARD in win._sig_item_by_key:
                break
            QTest.qWait(25)
        assert STANDARD in win._sig_item_by_key

        # Item 8 & Item 9: Open a real preview session (without manual BLF scan) -> eye icon clickable & HAS_DATA backfilled
        sig_item = win._sig_item_by_key[STANDARD]
        sig_item.setCheckState(Qt.CheckState.Checked)
        app.processEvents()

        cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
        session = core.open_plot_session(cfg)
        try:
            assert session.add_signals(KEYS)["pending"] == 0
            info = session.info()
            win._open_preview_session({
                "session": session,
                "info": info,
                "config": cfg,
                "initial_keys": list(KEYS),
            })
            app.processEvents()

            # Item 8: Verify _hits_eye returns True for Checked item (even when Qt returns int CheckStateRole) and clicking toggles visibility
            win.signal_view.expandAll()
            proxy_idx = win.signal_proxy.mapFromSource(sig_item.index())
            assert proxy_idx.isValid()
            rect = win.signal_view.visualRect(proxy_idx)
            eye_pt = check_delegate.CheckStateDelegate.eye_rect(rect).center()
            assert win.signal_view._hits_eye(proxy_idx, eye_pt) is True
            QTest.mouseClick(win.signal_view.viewport(), Qt.MouseButton.LeftButton, pos=eye_pt)
            app.processEvents()
            assert not win.preview_workspace.canvas.is_key_visible(STANDARD)
            QTest.mouseClick(win.signal_view.viewport(), Qt.MouseButton.LeftButton, pos=eye_pt)
            app.processEvents()
            assert win.preview_workspace.canvas.is_key_visible(STANDARD)

            # Item 9: Switch to HAS_DATA filter -> backfilled from preview stats without manual BLF scan!
            win.preview_btn_hide_zero.click()
            app.processEvents()
            assert win.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA
            assert win.signal_proxy.rowCount() >= 1
        finally:
            session.close()
    finally:
        win.close()
