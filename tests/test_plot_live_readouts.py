"""Automated Qt regressions for the unified live readout panel (Roadmap 3.1)."""
from __future__ import annotations

import math
from pathlib import Path

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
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
        out[vals[1]] = vals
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
                "Neg" in _table_rows(panel).get(STANDARD, [""] * 8)[3]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 8)[4]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 8)[5]
                and "RealOne" in _table_rows(panel).get(STANDARD, [""] * 8)[6]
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
                    and "Neg" in _table_rows(panel).get(STANDARD, [""] * 8)[3]
                ),
            )
            rows = _table_rows(panel)
            std_row = rows[STANDARD]
            plain_row = rows[PLAIN]
            assert "Neg" in std_row[3], f"mode={mode} hover enum missing: {std_row}"
            assert "Two" in std_row[4], f"mode={mode} cursor C enum missing: {std_row}"
            assert "Two" in std_row[5], f"mode={mode} cursor A enum missing: {std_row}"
            assert "RealOne" in std_row[6], f"mode={mode} cursor B enum missing: {std_row}"
            assert std_row[7].startswith("-") or std_row[7].startswith("+"), f"mode={mode} ΔY missing: {std_row}"
            assert plain_row[5] != "" and plain_row[6] != "", f"mode={mode} numeric A/B missing: {plain_row}"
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
        _until(app, lambda: "Zero" in _table_rows(panel).get(STANDARD, [""] * 8)[3])
        assert panel.capture_a.isEnabled()
        QTest.mouseClick(panel.capture_a, Qt.MouseButton.LeftButton)

        QTest.mouseMove(ws.xy_canvas, xy_point_px(idx_b))
        _until(app, lambda: "Two" in _table_rows(panel).get(STANDARD, [""] * 8)[3])
        QTest.mouseClick(panel.capture_b, Qt.MouseButton.LeftButton)

        _until(
            app,
            lambda: (
                "Zero" in _table_rows(panel).get(STANDARD, [""] * 8)[5]
                and "Two" in _table_rows(panel).get(STANDARD, [""] * 8)[6]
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


def test_live_readout_eye_button_toggles_visibility_and_stays_in_sync(app, recording, tmp_path: Path):
    """实时读数表最左侧眼睛按钮：隐藏后保留行、可再次显示，并与画布/左侧树状态双向同步。"""
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)
        panel = ws.live_readouts
        panel.set_expanded(True)
        app.processEvents()
        assert panel.is_expanded()

        model = panel.model
        assert model.HEADERS[0] == ""
        assert model.columnCount() == 8
        rows = {model.row_key(r): r for r in range(model.rowCount())}
        assert set(rows) == set(KEYS)
        row = rows[STANDARD]
        assert model.row_visible(row) == (STANDARD in ws.canvas.visible_keys())
        icon_visible = model.data(model.index(row, 0), Qt.ItemDataRole.DecorationRole)
        assert icon_visible is not None
        assert isinstance(model.data(model.index(row, 1), Qt.ItemDataRole.DecorationRole), QColor)

        state: list[set[str]] = []
        ws.plot_state_changed.connect(lambda keys, _colors: state.append(set(keys)))

        # 点击最左侧眼睛列 → 隐藏曲线；行仍留在表内，眼睛图标切到关闭态，树状态信号同步
        panel.table.clicked.emit(model.index(row, 0))
        _until(app, lambda: STANDARD not in ws.canvas.visible_keys() and not model.row_visible(row))
        assert model.rowCount() == len(KEYS)
        assert state and STANDARD not in state[-1]
        icon_hidden = model.data(model.index(row, 0), Qt.ItemDataRole.DecorationRole)
        assert icon_hidden is not None and icon_hidden.cacheKey() != icon_visible.cacheKey()

        # 再次点击眼睛（此时为关闭态）→ 重新显示，表内眼睛状态实时回到可见
        panel.table.clicked.emit(model.index(row, 0))
        _until(app, lambda: STANDARD in ws.canvas.visible_keys() and model.row_visible(row))
        _until(app, lambda: not ws._loading_keys)
        assert model.rowCount() == len(KEYS)
        assert state and STANDARD in state[-1]
        assert model.data(model.index(row, 0), Qt.ItemDataRole.DecorationRole).cacheKey() == icon_visible.cacheKey()

        # 左侧信号树 / 已选栏调用 set_signal_visible 隐藏 → 表内眼睛实时同步为关闭态
        ws.set_signal_visible(STANDARD, False)
        _until(app, lambda: STANDARD not in ws.canvas.visible_keys() and not model.row_visible(row))
        assert state and STANDARD not in state[-1]
        # 再由左侧链路显示 → 表内眼睛同步回可见
        ws.set_signal_visible(STANDARD, True)
        _until(app, lambda: STANDARD in ws.canvas.visible_keys() and model.row_visible(row))
        _until(app, lambda: not ws._loading_keys)
