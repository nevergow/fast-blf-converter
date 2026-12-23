"""Automated Qt regressions for universal curve color editing & cross-view sync (Roadmap 3.2)."""
from __future__ import annotations

from pathlib import Path

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from gui import i18n, plot_color_actions, plot_dialogs, plot_selected_list
from test_dbc_enum_gui import KEYS, PLAIN, STANDARD, _mount, _until, _workspace, app as app
from test_dbc_enum_native import recording as recording
from tests.test_dbc_filter import _click_menu_action


def _assert_synced_color(ws, key: str, expected_hex: str) -> None:
    expected = expected_hex.upper()
    assert ws.canvas.style(key).color.upper() == expected
    li = ws.selected_panel._items_by_key[key]
    assert str(li.data(plot_selected_list._SEL_COLOR_ROLE) or "").upper() == expected
    # Live readout decoration color matches
    model = ws.live_readouts.model
    for r in range(model.rowCount()):
        if model.row_key(r) == key:
            # 第 0 列是眼睛显隐按钮，第 1 列才是信号色块装饰
            col = model.data(model.index(r, 1), Qt.ItemDataRole.DecorationRole)
            assert isinstance(col, QColor) and col.name().upper() == expected
            break
    else:
        pytest.fail(f"{key} missing from live readout model")
    # Signal chip color bar matches (when chip strip is visible in overlay/single/xy modes)
    card = ws.signal_chip_strip._chip_frames.get(key)
    if ws.signal_chip_strip.isVisible() and card is not None:
        bar = card.findChild(QToolButton, "signalChipColorBtn")
        assert bar is not None
        assert expected.lower() in bar.styleSheet().lower()


def test_color_entry_points_and_realtime_sync_across_all_views(app, recording, tmp_path: Path, monkeypatch, request):
    prev_lang = i18n.get_language_pref()
    i18n.set_language_pref("zh")
    request.addfinalizer(lambda: i18n.set_language_pref(prev_lang))
    picked_queue: list[str] = []

    def _fake_pick_color(current, **kwargs):
        return QColor(picked_queue.pop(0)) if picked_queue else None

    monkeypatch.setattr(plot_dialogs.CurveColorPickerDialog, "pick_color", staticmethod(_fake_pick_color))

    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)
        ws.live_readouts.set_expanded(True)
        app.processEvents()

        # 1. SelectedSignalsPanel right-click menu -> changes color across all views
        picked_queue.append("#E6194B")
        item = ws.selected_panel._items_by_key[STANDARD]
        ws.selected_panel.list.scrollToItem(item)
        pos = ws.selected_panel.list.visualItemRect(item).center()
        vp = ws.selected_panel.list.viewport()
        _click_menu_action(
            lambda: QApplication.sendEvent(
                vp, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, vp.mapToGlobal(pos))
            ),
            lambda menu: next((a for a in menu.actions() if "颜色" in a.text()), None),
        )
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#E6194B")
        _assert_synced_color(ws, STANDARD, "#E6194B")

        # 2. LiveReadoutPanel right-click menu in multi_axis view -> syncs everywhere
        ws.canvas.set_mode("multi_axis")
        app.processEvents()
        picked_queue.append("#3CB44B")
        row_idx = next(r for r in range(ws.live_readouts.model.rowCount()) if ws.live_readouts.model.row_key(r) == STANDARD)
        cell_pos = ws.live_readouts.table.visualRect(ws.live_readouts.model.index(row_idx, 0)).center()
        tvp = ws.live_readouts.table.viewport()
        _click_menu_action(
            lambda: QApplication.sendEvent(
                tvp, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, cell_pos, tvp.mapToGlobal(cell_pos))
            ),
            lambda menu: next((a for a in menu.actions() if "颜色" in a.text() or "color" in a.text().lower()), None),
        )
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#3CB44B")
        _assert_synced_color(ws, STANDARD, "#3CB44B")

        # 3. SignalChipStrip color bar click & right-click in single_axis view
        ws.canvas.set_mode("single_axis")
        app.processEvents()
        assert ws.signal_chip_strip.isVisible()
        picked_queue.append("#FFE119")
        card = ws.signal_chip_strip._chip_frames[STANDARD]
        bar = card.findChild(QToolButton, "signalChipColorBtn")
        assert bar is not None
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton)
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#FFE119")
        _assert_synced_color(ws, STANDARD, "#FFE119")

        picked_queue.append("#4363D8")
        card = ws.signal_chip_strip._chip_frames[STANDARD]
        _click_menu_action(
            lambda: ws.signal_chip_strip._on_chip_context_menu(STANDARD, True, card, QPoint(12, 12)),
            lambda menu: next((a for a in menu.actions() if "颜色" in a.text() or "color" in a.text().lower()), None),
        )
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#4363D8")
        _assert_synced_color(ws, STANDARD, "#4363D8")

        # 4. Unit-lanes pill swatch click in unit_lanes view
        ws.canvas.set_mode("unit_lanes")
        app.processEvents()
        groups = ws.canvas._unit_lane_rects()
        pill_pos = None
        for unit, gkeys, rect in groups:
            if STANDARD in gkeys:
                _u, items, _m = ws.canvas._unit_lane_pill_layout(unit, gkeys, rect)
                for pr, k, _el, _col in items:
                    if k == STANDARD:
                        pill_pos = QPoint(round(pr.left() + 8), round(pr.center().y()))
                        break
        assert pill_pos is not None
        picked_queue.append("#F58231")
        QTest.mouseClick(ws.canvas, Qt.MouseButton.LeftButton, pos=pill_pos)
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#F58231")
        _assert_synced_color(ws, STANDARD, "#F58231")

        # 5. Canvas right-click menu in lanes / multi_axis / single_axis / unit_lanes
        for mode, new_hex in (
            ("lanes", "#911EB4"),
            ("unit_lanes", "#42D4F4"),
            ("multi_axis", "#F032E6"),
            ("single_axis", "#BFEF45"),
        ):
            ws.canvas.set_mode(mode)
            app.processEvents()
            rect = ws.canvas._time_rect()
            click_pt = QPoint(round(rect.center().x()), round(rect.top() + 60))
            ws.canvas._last_context_pos = click_pt.toPointF()
            picked_queue.append(new_hex)
            _click_menu_action(
                lambda: ws._on_canvas_context_menu(ws.canvas.mapToGlobal(click_pt)),
                lambda menu: next(
                    (a for a in menu.actions() if ("颜色" in a.text() or "color" in a.text().lower()) and a.menu() is None),
                    None,
                ),
            )
            _until(app, lambda c=new_hex: any(ws.canvas.style(k).color.upper() == c for k in KEYS))
            changed_key = next(k for k in KEYS if ws.canvas.style(k).color.upper() == new_hex)
            _assert_synced_color(ws, changed_key, new_hex)

        # 6. X-Y view: canvas right-click menu changes color & updates XyPlotCanvas live
        ws.set_xy_signal(PLAIN)
        ws.set_xy_y_signal(STANDARD)
        ws.plot_xy_now()
        app.processEvents()
        assert ws._x_mode == "xy"
        xy_rect = ws.xy_canvas._plot_area()
        xy_pt = QPoint(round(xy_rect.center().x()), round(xy_rect.center().y()))
        ws.xy_canvas._last_context_pos = xy_pt.toPointF()
        picked_queue.append("#DCBEFF")
        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.xy_canvas.mapToGlobal(xy_pt)),
            lambda menu: next(
                (a for a in menu.actions() if ("颜色" in a.text() or "color" in a.text().lower()) and a.menu() is None),
                None,
            ),
        )
        _until(app, lambda: ws.canvas.style(STANDARD).color.upper() == "#DCBEFF")
        _assert_synced_color(ws, STANDARD, "#DCBEFF")
        assert ws.xy_canvas.series_data()[0]["color"].upper() == "#DCBEFF"

        # Switch back to lanes: color stays synced
        ws.set_x_mode("time")
        app.processEvents()
        _assert_synced_color(ws, STANDARD, "#DCBEFF")


def test_color_targets_helper_deduplicates_keys():
    class _StubStyle:
        def __init__(self, c):
            self.color = c

    class _StubCanvas:
        def __init__(self):
            self._signal_meta = {"a": {"signal": "SigA"}, "b": {"signal": "SigB"}}

        def keys(self):
            return ["a", "b"]

        def style(self, k):
            return _StubStyle("#112233" if k == "a" else "#445566")

    targets = plot_color_actions.color_targets_for_keys(_StubCanvas(), ["a", "b", "a", "missing"])
    assert targets == [("a", "SigA", "#112233"), ("b", "SigB", "#445566")]
