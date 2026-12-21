"""Automated Qt regressions for the unified live readout panel (Roadmap 3.1)."""
from __future__ import annotations

import math
from pathlib import Path

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from gui import i18n
from gui.plot_xy_readout import XyTimeLookup
from test_dbc_enum_gui import (
    KEYS,
    PLAIN,
    STANDARD,
    _drag,
    _hover,
    _mount,
    _until,
    _workspace,
    app as app,
)
from test_dbc_enum_native import recording as recording


def _table_rows(panel) -> dict[str, list[str]]:
    model = panel.model
    out: dict[str, list[str]] = {}
    for r in range(model.rowCount()):
        vals = [str(model.data(model.index(r, c), Qt.ItemDataRole.DisplayRole) or "") for c in range(model.columnCount())]
        key = str(model._rows[r].get("key") or "")
        out[vals[0]] = vals
        if key:
            out[key] = vals
    return out


def test_xy_time_lookup_nearest_and_edge_cases():
    lookup = XyTimeLookup()
    lookup.set_data([
        {"x": [0.0, 10.0, float("nan"), 20.0], "y": [0.0, 5.0, 2.0, 10.0], "t": [1.0, 2.5, 3.0, 4.0]},
    ])
    assert lookup.nearest(10.2, 5.1, x_per_pixel=0.1, y_per_pixel=0.1, radius=10.0) == pytest.approx(2.5)
    assert lookup.nearest(100.0, 100.0, x_per_pixel=0.1, y_per_pixel=0.1, radius=10.0) is None
    assert lookup.nearest(10.0, 5.0, x_per_pixel=0.0, y_per_pixel=0.1) is None


def test_live_readouts_across_all_time_views_and_xy_with_enums(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)
        panel = ws.live_readouts
        assert panel.isVisible()
        assert not panel.is_expanded()

        # Expand collapsible readout table
        QTest.mouseClick(panel.toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert panel.is_expanded()
        assert panel.table.isVisible()

        # Hover, single cursor C, and A/B cursors in lane view (mid-interval timestamps avoid pixel-edge rounding)
        ws.canvas.set_single_cursor_mode(True)
        _drag(ws.canvas, "c", 0.55)
        ws.canvas.set_ab_mode(True)
        _drag(ws.canvas, "a", 0.30)
        _drag(ws.canvas, "b", 1.25)
        _hover(ws.canvas, 0.80)
        _until(
            app,
            lambda: (
                "Neg" in _table_rows(panel).get(STANDARD, [""] * 7)[2]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 7)[3]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 7)[4]
                and "RealOne" in _table_rows(panel).get(STANDARD, [""] * 7)[5]
                and "Δt" in panel.summary.text()
            ),
        )

        # Check every time-series view mode preserves unified live readouts (current, C, A, B, ΔY, Δt, enum)
        for mode in ("lanes", "unit_lanes", "multi_axis", "single_axis"):
            ws.canvas.set_mode(mode)
            _hover(ws.canvas, 0.80)
            _until(
                app,
                lambda: (
                    panel.isVisible()
                    and panel.is_expanded()
                    and "Neg" in _table_rows(panel).get(STANDARD, [""] * 7)[2]
                ),
            )
            rows = _table_rows(panel)
            std_row = rows[STANDARD]
            plain_row = rows[PLAIN]
            assert "Neg" in std_row[2], f"mode={mode} hover enum missing: {std_row}"
            assert "Two" in std_row[3], f"mode={mode} cursor C enum missing: {std_row}"
            assert "Two" in std_row[4], f"mode={mode} cursor A enum missing: {std_row}"
            assert "RealOne" in std_row[5], f"mode={mode} cursor B enum missing: {std_row}"
            assert std_row[6].startswith("-") or std_row[6].startswith("+"), f"mode={mode} ΔY missing: {std_row}"
            assert plain_row[4] != "" and plain_row[5] != "", f"mode={mode} numeric A/B missing: {plain_row}"
            assert "Δt" in panel.summary.text()

        # Switch to X-Y view: hover sample, capture A and B, verify ΔY, Δt, enum text, and sync back
        ws.set_xy_signal(PLAIN)
        ws.set_xy_y_signal(STANDARD)
        ws.plot_xy_now()
        app.processEvents()
        assert ws._x_mode == "xy"
        assert panel.isVisible() and panel.is_expanded()

        series = ws.xy_canvas.series_data()
        assert series and len(series[0]["x"]) >= 2
        rect = ws.xy_canvas._plot_area()
        vx0, vx1 = ws.xy_canvas._view_x
        vy0, vy1 = ws.xy_canvas._view_y

        def xy_point_px(idx: int) -> QPoint:
            px = rect.left() + (series[0]["x"][idx] - vx0) / max(1e-12, vx1 - vx0) * rect.width()
            py = rect.bottom() - (series[0]["y"][idx] - vy0) / max(1e-12, vy1 - vy0) * rect.height()
            return QPoint(round(px), round(py))

        ts = series[0]["t"]
        idx_a = min(range(len(ts)), key=lambda i: abs(ts[i] - 0.0))
        idx_b = min(range(len(ts)), key=lambda i: abs(ts[i] - 0.25))
        assert idx_a != idx_b

        QTest.mouseMove(ws.xy_canvas, xy_point_px(idx_a))
        _until(app, lambda: "Zero" in _table_rows(panel).get(STANDARD, [""] * 7)[2])
        assert panel.capture_a.isEnabled()
        QTest.mouseClick(panel.capture_a, Qt.MouseButton.LeftButton)

        QTest.mouseMove(ws.xy_canvas, xy_point_px(idx_b))
        _until(app, lambda: "Two" in _table_rows(panel).get(STANDARD, [""] * 7)[2])
        QTest.mouseClick(panel.capture_b, Qt.MouseButton.LeftButton)

        _until(
            app,
            lambda: (
                "Zero" in _table_rows(panel).get(STANDARD, [""] * 7)[4]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 7)[5]
                and "Δt" in panel.summary.text()
            ),
        )
        assert math.isclose(ws.canvas._cursor_a, ts[idx_a], abs_tol=1e-6)
        assert math.isclose(ws.canvas._cursor_b, ts[idx_b], abs_tol=1e-6)

        # Switch back to time view: A/B cursors remain synced
        ws.set_x_mode("time")
        app.processEvents()
        assert ws.canvas._cursor_a == pytest.approx(ts[idx_a], abs=1e-6)
        assert ws.canvas._cursor_b == pytest.approx(ts[idx_b], abs=1e-6)

        # Language toggle + theme refresh
        orig_lang = i18n.get_language_pref()
        try:
            i18n.set_language_pref("en")
            ws.apply_theme()
            assert panel.toggle.text() == "Live readouts"
        finally:
            i18n.set_language_pref(orig_lang)
            ws.apply_theme()

        # Clear session hides panel and clears rows
        ws.clear_session()
        app.processEvents()
        assert not panel.isVisible()
        assert panel.model.rowCount() == 0
