"""Real Qt regressions for waveform formula actions."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui.computed_expr import ComputedSignalSpec
from tests.test_dbc_filter import _click_menu_action
from tests.test_export_formula import (
    _cancel_button,
    _drive_modal,
    _wait,
    _window,
    app as app,
    SPD,
)


def test_formula_through_actual_popup(app):
    with _window(app) as win:
        win.switch_workspace("preview", animate=False, persist=False)
        ws = win.preview_workspace
        QTest.mouseClick(ws.btn_start_preview, Qt.MouseButton.LeftButton)
        _wait(app, lambda: ws._session is not None and win.plot_worker is None, 18, "real PlotSession")
        QTest.mouseClick(ws.btn_legend, Qt.MouseButton.LeftButton)
        assert ws.is_legend_visible()

        panel = ws.selected_panel
        spec = ComputedSignalSpec(name="Review Double Speed", unit="km/h", expr="A*2", vars={"A": SPD})
        ok, err = ws.register_computed_signal(spec, catalog_keys=[SPD])
        assert ok, err
        if spec.key not in win._selected_order:
            win._selected_order.append(spec.key)
        win._sync_selected_panel()
        _wait(app, lambda: spec.key in panel._items_by_key, 5, "visible formula row")

        def choose(label):
            item = panel._items_by_key[spec.key]
            panel.list.scrollToItem(item)
            pos = panel.list.visualItemRect(item).center()
            viewport = panel.list.viewport()
            assert viewport.isVisible() and panel.list.itemAt(pos) is item
            _click_menu_action(
                lambda: QApplication.sendEvent(
                    viewport,
                    QContextMenuEvent(
                        QContextMenuEvent.Reason.Mouse,
                        pos,
                        viewport.mapToGlobal(pos),
                    ),
                ),
                lambda menu: next((action for action in menu.actions() if label in action.text()), None),
            )

        def stats():
            return ws._session.stats([spec.key])[0]

        _wait(app, lambda: not stats()["pending"] and stats()["count"] > 0, 10, "original formula stats")
        before = stats()

        def cancel(dlg):
            assert (dlg.current_spec().expr, dlg.current_spec().vars) == ("A*2", {"A": SPD})
            _cancel_button(dlg).click()

        assert _drive_modal(app, lambda: choose("编辑计算公式"), cancel)["seen"]
        assert ws.computed_spec(spec.key).to_dict() == spec.to_dict()
        assert stats() == before

        def edit(dlg):
            assert dlg.current_spec().key == spec.key
            dlg.edit_expr.setText("A*3")
            QTest.mouseClick(dlg.btn_ok, Qt.MouseButton.LeftButton)

        assert _drive_modal(app, lambda: choose("编辑计算公式"), edit)["seen"]
        _wait(
            app,
            lambda: not stats()["pending"] and stats()["vmax"] == pytest.approx(before["vmax"] * 1.5),
            10,
            "updated native formula stats",
        )
        assert stats()["vmin"] == pytest.approx(before["vmin"] * 1.5)
        assert ws.computed_spec(spec.key).expr == "A*3" and ws.canvas.keys().count(spec.key) == 1
        snapshot = win.export_formula_snapshot()["rows"]
        assert any(row["key"] == spec.key and row["expr"] == "A*3" for row in snapshot)

        ws.set_xy_signal(SPD)
        ws.set_xy_y_signal(spec.key)
        ws.plot_xy_now()
        assert ws._x_mode == "xy" and spec.key in ws._xy_y_keys
        choose("删除计算信号")
        assert ws.computed_spec(spec.key) is None and spec.key not in ws.canvas.keys()
        assert spec.key not in panel._items_by_key and spec.key not in ws._xy_y_keys
        assert not any(row["key"] == spec.key for row in win.export_formula_snapshot()["rows"])
        new_idx = win.create_view_tab("Review second view", switch=True)
        assert new_idx != 0
        win.switch_view_tab(0)
        assert ws.computed_spec(spec.key) is None and spec.key not in ws.canvas.keys() and SPD in ws.canvas.keys()


def test_legend_entry_is_visible_on_default_waveform_page(app):
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False, persist=False)
        app.processEvents()
        assert win.preview_workspace.btn_legend.isVisible()
        assert not win.preview_workspace.is_legend_visible()
        win.preview_workspace.btn_legend.click()
        app.processEvents()
        assert win.preview_workspace.is_legend_visible()
