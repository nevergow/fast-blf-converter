"""Automated Qt regressions for merged draggable/pinned View & Ref Lines window (Roadmap 3.3)."""
from __future__ import annotations

from pathlib import Path

import fast_blf_core as core
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_dbc_enum_gui import KEYS, _mount, _workspace, app as app
from test_dbc_enum_native import recording as recording


def test_merged_view_ref_window_tabs_drag_pin_and_collapse_layout(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)

        # Docked mode: collapse axis panel, then hide legend and open floating panel
        # Regression: previously axis_view_panel kept maximumHeight=34 and floated in the middle
        ws.axis_view_panel.set_collapsed(True, emit=True)
        app.processEvents()
        assert ws.axis_view_panel.is_collapsed() is True

        ws.set_legend_visible(False)
        app.processEvents()
        assert not ws.is_legend_visible()

        # Open via "View" button -> opens merged floating window on "view" tab, properly expanded
        ws.btn_style.setChecked(True)
        app.processEvents()
        win = ws.view_popover
        assert win.isVisible()
        assert win.windowType() == Qt.WindowType.Tool
        assert ws.axis_view_panel.active_tab() == "view"
        assert not ws.axis_view_panel.is_collapsed()
        assert ws.axis_view_panel.height() >= 200
        assert ws.axis_view_panel._view_section.isVisible()
        assert not ws.axis_view_panel._ref_section.isVisible()

        # Click "Ref Lines" button while already open -> switches to "ref_lines" tab in same window
        QTest.mouseClick(ws.btn_ref_lines, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.isVisible()
        assert ws.axis_view_panel.active_tab() == "ref_lines"
        assert ws.axis_view_panel._ref_section.isVisible()
        assert not ws.axis_view_panel._view_section.isVisible()

        # Collapse inside floating window -> window shrinks tightly (no vertical blank gaps)
        expanded_h = win.height()
        ws.axis_view_panel.set_collapsed(True, emit=True)
        app.processEvents()
        assert ws.axis_view_panel.is_collapsed() is True
        assert win.height() <= win.TITLE_BAR_H + win.COLLAPSED_HOST_H + 6
        assert ws.axis_view_panel.geometry().top() <= win.TITLE_BAR_H + 2
        assert win.height() < expanded_h // 2

        # Expand back inside floating window -> restores full compact height
        ws.axis_view_panel.set_collapsed(False, emit=True)
        app.processEvents()
        assert win.height() >= 300
        assert ws.axis_view_panel.height() >= 200

        # Stay-on-top toggle sets/clears Qt.WindowType.WindowStaysOnTopHint
        pin_events: list[bool] = []
        win.stay_on_top_changed.connect(pin_events.append)
        assert not win.is_stay_on_top()
        assert not bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        QTest.mouseClick(win.btn_pin, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.is_stay_on_top() is True
        assert bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) is True
        assert win.isVisible()
        assert pin_events[-1] is True

        QTest.mouseClick(win.btn_pin, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.is_stay_on_top() is False
        assert bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) is False
        assert pin_events[-1] is False

        # Drag title bar -> moves window smoothly
        win.move(120, 140)
        app.processEvents()
        start_pos = win.pos()
        local_pt = QPointF(40.0, 12.0)
        global_start = QPointF(win.mapToGlobal(QPoint(40, 12)))
        global_end = QPointF(global_start.x() + 90.0, global_start.y() + 65.0)
        QApplication.sendEvent(
            win,
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                local_pt,
                global_start,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            win,
            QMouseEvent(
                QEvent.Type.MouseMove,
                local_pt,
                global_end,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        QApplication.sendEvent(
            win,
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                local_pt,
                global_end,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        app.processEvents()
        assert win.pos().x() == start_pos.x() + 90
        assert win.pos().y() == start_pos.y() + 65

        # Clicking active Ref Lines button again hides window
        QTest.mouseClick(ws.btn_ref_lines, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert not win.isVisible()

        # Re-dock into right pane and collapse both panels -> headers pinned at top, no middle float
        ws.set_legend_visible(True)
        ws.selected_panel.set_collapsed(True, emit=True)
        ws.axis_view_panel.set_collapsed(True, emit=True)
        app.processEvents()
        assert ws.selected_panel.geometry().top() <= 2
        assert ws.axis_view_panel.geometry().top() <= 50
        assert ws._right_bottom_fill.isVisible()
