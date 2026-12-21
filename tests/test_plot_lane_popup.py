"""Automated Qt regressions for double-click lane popup window (Roadmap 3.9)."""
from __future__ import annotations

from pathlib import Path

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from test_dbc_enum_gui import KEYS, _mount, _workspace, app as app
from test_dbc_enum_native import recording as recording


def test_double_click_lane_opens_shared_session_popup_with_sync_and_detach(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)

        # Pre-configure main view zoom & A/B cursors
        ws.canvas.set_view_window(0.1, 1.0, coarse=False, push_undo=False)
        ws.canvas.set_ab_mode(True)
        ws.canvas.set_cursor_time("a", 0.25)
        ws.canvas.set_cursor_time("b", 0.75)
        app.processEvents()

        lanes = ws.canvas._lane_group_rects()
        assert len(lanes) >= 2
        _lbl, lane0_keys, rect0, _grp = lanes[0]
        header_pt = QPoint(round(rect0.center().x()), round(rect0.top() + 12))

        # Double-click lane title bar -> opens independent popup window sharing PlotSession (zero re-decode)
        QTest.mouseDClick(ws.canvas, Qt.MouseButton.LeftButton, pos=header_pt)
        app.processEvents()
        assert len(ws._lane_popups) == 1
        popup = ws._lane_popups[0]
        assert popup.isVisible()
        assert popup.windowType() == Qt.WindowType.Window
        assert popup.lane_keys == tuple(lane0_keys)
        # Reuses exact same native PlotSession & pyramid cache (no re-decode!)
        assert popup.canvas._session is ws.canvas._session
        # Initial sync: time window & A/B cursors match main canvas
        assert popup.is_synced() is True
        assert popup.canvas._view[0] == pytest.approx(0.1, abs=1e-6)
        assert popup.canvas._view[1] == pytest.approx(1.0, abs=1e-6)
        assert popup.canvas._cursor_a == pytest.approx(0.25, abs=1e-6)
        assert popup.canvas._cursor_b == pytest.approx(0.75, abs=1e-6)

        # Main -> Popup live sync (zoom + cursor move)
        ws.canvas.set_view_window(0.2, 0.9, coarse=False, push_undo=False)
        ws.canvas.set_cursor_time("a", 0.30)
        app.processEvents()
        assert popup.canvas._view[0] == pytest.approx(0.2, abs=1e-6)
        assert popup.canvas._view[1] == pytest.approx(0.9, abs=1e-6)
        assert popup.canvas._cursor_a == pytest.approx(0.30, abs=1e-6)

        # Popup -> Main live sync
        popup.canvas.set_view_window(0.25, 0.85, coarse=False, push_undo=False)
        popup.canvas.set_cursor_time("b", 0.80)
        app.processEvents()
        assert ws.canvas._view[0] == pytest.approx(0.25, abs=1e-6)
        assert ws.canvas._view[1] == pytest.approx(0.85, abs=1e-6)
        assert ws.canvas._cursor_b == pytest.approx(0.80, abs=1e-6)

        # Detach ("解除联动") -> popup zoom & cursors become fully independent
        QTest.mouseClick(popup.btn_sync, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert popup.is_synced() is False
        popup.canvas.set_view_window(0.0, 0.5, coarse=False, push_undo=False)
        popup.canvas.set_cursor_time("a", 0.15)
        app.processEvents()
        assert ws.canvas._view[0] == pytest.approx(0.25, abs=1e-6)
        assert ws.canvas._cursor_a == pytest.approx(0.30, abs=1e-6)

        # Re-sync ("同步主视图") -> immediately snaps back to main view
        QTest.mouseClick(popup.btn_sync, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert popup.is_synced() is True
        assert popup.canvas._view[0] == pytest.approx(0.25, abs=1e-6)
        assert popup.canvas._cursor_a == pytest.approx(0.30, abs=1e-6)

        # Fullscreen toggle + Esc quick close; closing preserves main session & original lane layout
        orig_visible = list(ws.canvas.visible_keys())
        popup.toggle_fullscreen()
        app.processEvents()
        popup.toggle_fullscreen()
        app.processEvents()
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        app.processEvents()
        assert not popup.isVisible()
        assert len(ws._lane_popups) == 0
        # Main session is still alive and main lane layout is untouched!
        assert ws.canvas._session is session
        assert ws.canvas.visible_keys() == orig_visible
        assert session.stats(lane0_keys)[0]["count"] > 0
