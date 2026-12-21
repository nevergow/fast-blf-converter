"""Automated Qt regressions for HD waveform clipboard screenshot copy (Roadmap 3.7)."""
from __future__ import annotations

from pathlib import Path

import fast_blf_core as core
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from test_dbc_enum_gui import KEYS, PLAIN, STANDARD, _mount, _workspace, app as app
from test_dbc_enum_native import recording as recording
from tests.test_dbc_filter import _click_menu_action


def test_copy_hd_waveform_screenshot_across_views_and_toast(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)
        ws.canvas.set_ab_mode(True)
        app.processEvents()

        # 1. Lanes mode: direct copy via menu action writes >=2x HD image & shows 1.5s toast
        rect = ws.canvas._time_rect()
        click_pt = QPoint(round(rect.center().x()), round(rect.center().y()))
        ws.canvas._last_context_pos = click_pt.toPointF()
        _click_menu_action(
            lambda: ws._on_canvas_context_menu(ws.canvas.mapToGlobal(click_pt)),
            lambda menu: next(
                (a for a in menu.actions() if ("复制截图" in a.text() or "Copy Screenshot" in a.text())),
                None,
            ),
        )
        app.processEvents()
        clip_img = QApplication.clipboard().image()
        assert not clip_img.isNull()
        assert clip_img.devicePixelRatio() >= 2.0
        assert clip_img.width() >= ws.canvas.width() * 2
        assert clip_img.height() >= ws.canvas.height() * 2
        assert ws._clipboard_toast.isVisible()
        assert ws._clipboard_toast._timer.isActive()
        assert ws.canvas._screenshot_mode is False

        # 2. Overlay mode (multi_axis): includes crisp legend + cursor readout header strip
        ws.canvas.set_mode("multi_axis")
        app.processEvents()
        img_multi = ws.copy_waveform_screenshot()
        assert img_multi is not None and not img_multi.isNull()
        assert img_multi.devicePixelRatio() >= 2.0
        # Header legend + cursor bar makes total height taller than canvas alone
        assert img_multi.height() > ws.canvas.height() * 2

        # 3. X-Y mode: renders clean HD image with legend header to clipboard
        ws.set_xy_signal(PLAIN)
        ws.set_xy_y_signal(STANDARD)
        ws.plot_xy_now()
        app.processEvents()
        img_xy = ws.copy_waveform_screenshot()
        assert img_xy is not None and not img_xy.isNull()
        assert img_xy.devicePixelRatio() >= 2.0
        assert img_xy.width() >= ws.xy_canvas.width() * 2
        assert not QApplication.clipboard().image().isNull()

        # 4. Empty session returns None safely
        ws.clear_session()
        app.processEvents()
        assert ws.copy_waveform_screenshot() is None
