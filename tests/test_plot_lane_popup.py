"""Automated Qt regressions for double-click lane popup window (Roadmap 3.9)."""
from __future__ import annotations

from pathlib import Path

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from test_dbc_enum_gui import KEYS, _mount, _workspace, app as app
from test_dbc_enum_native import recording as recording
from gui import computed_expr, external_data_panel
from test_time_range_matrix import (
    _add_external,
    _build_mf4,
    _mdf_session,
    _voltage_keys,
    _write_csv,
    _write_xlsx,
)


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
        assert all(
            popup.canvas._signal_label(key) == ws.canvas._signal_label(key)
            and popup.canvas._signal_label(key) != key
            for key in popup.lane_keys
        )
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


def test_lane_popup_inherits_live_metadata_and_survives_refresh_rename_reopen(
    app, recording, tmp_path: Path
):
    """Incremental metadata updates leave main._info stale; popup must mirror main's live meta."""
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)

        # Two different physical sources share the same display name: only keys
        # distinguish them.  Full fields include display name, unit, provenance,
        # enum mapping and colour.
        main_meta = ws.canvas._signal_meta
        main_meta[KEYS[0]].update({
            "signal": "同源显示名",
            "unit": "rpm",
            "source_kind": "external",
            "source_id": "bench_a",
            "source_path": "/tmp/bench_a.xlsx",
            "enum_values": {"0": "关闭", "1": "运行"},
        })
        main_meta[KEYS[1]].update({
            "signal": "同源显示名",
            "unit": "rpm",
            "source_kind": "dbc",
            "source_id": "dbc_b",
            "source_path": "/tmp/other.dbc",
            "enum_values": {"0": "Off", "1": "On"},
        })
        ws.canvas._styles[KEYS[0]].color = "#123456"
        ws.canvas._styles[KEYS[1]].color = "#abcdef"
        ws.canvas._unit_overrides[KEYS[0]] = "rev/min"
        ws.canvas._decimals_overrides[KEYS[0]] = 2
        # Simulate an incremental/prefetch/computed update path that changed
        # _signal_meta without rewriting the original _info snapshot.
        ws.canvas._info["signals"] = [
            item for item in ws.canvas._info.get("signals", [])
            if item.get("key") not in {KEYS[0], KEYS[1]}
        ]
        assert all(k not in ws.canvas._info["signals"] for k in KEYS[:2])

        ws._open_lane_popup("lane", [KEYS[0], KEYS[1]])
        app.processEvents()
        popup = ws._lane_popups[-1]
        canvas = popup.canvas
        assert canvas._session is session

        for key, source_id in ((KEYS[0], "bench_a"), (KEYS[1], "dbc_b")):
            assert canvas._signal_meta[key] == ws.canvas._signal_meta[key]
            assert canvas._signal_meta[key]["source_id"] == source_id
            assert canvas._signal_label(key) == "同源显示名"
            assert canvas._styles[key].color == ws.canvas._styles[key].color
            assert canvas.effective_unit(key) == ws.canvas.effective_unit(key)
            assert canvas.effective_decimals(key) == ws.canvas.effective_decimals(key)
        assert canvas._signal_meta[KEYS[0]]["enum_values"] == {"0": "关闭", "1": "运行"}
        assert canvas._signal_meta[KEYS[1]]["enum_values"] == {"0": "Off", "1": "On"}
        rows = {row["key"]: row for row in canvas._cursor_data_payload()["rows"]}
        assert rows[KEYS[0]]["name"] == "同源显示名"
        assert rows[KEYS[0]]["unit"] == "rev/min"
        assert rows[KEYS[0]]["color"] == "#123456"

        # Live style and display-setting updates propagate to the open popup.
        ws._on_style_color_changed(KEYS[1], "#fedcba")
        ws._on_style_line_width_changed(KEYS[1], 3.5)
        ws.set_signal_display_override(
            KEYS[1], unit_override="rps", decimals_override=4
        )
        app.processEvents()
        assert canvas._styles[KEYS[1]].color == "#fedcba"
        assert canvas._styles[KEYS[1]].line_width == 3.5
        assert canvas.effective_unit(KEYS[1]) == "rps"
        assert canvas.effective_decimals(KEYS[1]) == 4
        rows = {row["key"]: row for row in canvas._cursor_data_payload()["rows"]}
        assert rows[KEYS[1]]["unit"] == "rps"
        assert rows[KEYS[1]]["color"] == "#fedcba"

        # Main metadata refresh / rename pushes to an already-open popup.
        ws.canvas._signal_meta[KEYS[0]]["signal"] = "重命名后的信号"
        ws.canvas._signal_meta[KEYS[0]]["unit"] = "Hz"
        ws._refresh_lane_popup_metadata()
        app.processEvents()
        assert canvas._signal_label(KEYS[0]) == "重命名后的信号"
        assert canvas._signal_meta[KEYS[0]]["unit"] == "Hz"
        assert all(
            canvas._signal_meta[key] == ws.canvas._signal_meta[key]
            for key in canvas.keys()
        )
        rows = {row["key"]: row for row in canvas._cursor_data_payload()["rows"]}
        assert rows[KEYS[0]]["name"] == "重命名后的信号"

        # The legacy full refresh path uses the same live metadata merge.
        ws.canvas._signal_meta[KEYS[0]]["signal"] = "再次重命名"
        popup.refresh_shared_data()
        app.processEvents()
        assert canvas._signal_label(KEYS[0]) == "再次重命名"
        assert canvas._session is session

        # Closing and reopening must not fall back to internal keys even though
        # main._info still lacks the incremental entries.
        popup.close()
        app.processEvents()
        assert not ws._lane_popups
        ws._open_lane_popup("lane", [KEYS[0], KEYS[1]])
        app.processEvents()
        reopened = ws._lane_popups[-1]
        assert reopened.canvas._session is session
        assert reopened.canvas._signal_label(KEYS[0]) == "再次重命名"
        assert reopened.canvas._signal_label(KEYS[1]) == "同源显示名"
        assert reopened.canvas._signal_meta[KEYS[1]]["source_kind"] == "dbc"


def test_computed_signal_rename_updates_open_popup_label(app, recording, tmp_path: Path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg, keys=KEYS)
        spec = computed_expr.ComputedSignalSpec(
            key="calc/popup_label", name="原始计算名", unit="m/s",
            expr="A * 2", vars={"A": KEYS[0]},
        )
        ok, err = ws.register_computed_signal(spec, catalog_keys=list(KEYS))
        assert ok, err
        app.processEvents()

        ws._open_lane_popup("computed", [spec.key])
        app.processEvents()
        popup = ws._lane_popups[-1]
        assert popup.canvas._signal_label(spec.key) == "原始计算名"
        assert popup.canvas._signal_meta[spec.key]["unit"] == "m/s"
        assert popup.canvas._session is session

        renamed = computed_expr.ComputedSignalSpec(
            key=spec.key, name="重命名计算名", unit="km/h",
            expr="A * 2", vars={"A": KEYS[0]},
        )
        ok, err = ws.register_computed_signal(renamed, catalog_keys=list(KEYS))
        assert ok, err
        app.processEvents()
        assert popup.canvas._signal_label(spec.key) == "重命名计算名"
        assert popup.canvas._signal_meta[spec.key]["signal"] == "重命名计算名"
        assert popup.canvas._signal_meta[spec.key]["unit"] == "km/h"
        assert popup.canvas._signal_meta[spec.key]["computed"] is True
        rows = {row["key"]: row for row in popup.canvas._cursor_data_payload()["rows"]}
        assert rows[spec.key]["name"] == "重命名计算名"


def test_static_preview_popup_inherits_live_metadata(app, recording):
    out = core.series_for_plot(dict(recording, buckets=100))
    assert out["ok"] and not out["errors"] and not out["dbc_errors"], out
    with _workspace(app) as ws:
        _mount(ws, app, static=out)
        key = ws.canvas.keys()[0]
        ws.canvas._signal_meta[key].update({
            "signal": "静态回退显示名",
            "unit": "rpm",
            "source_kind": "external",
            "source_id": "static_src",
            "enum_values": {"0": "Off"},
        })
        ws.canvas._styles[key].color = "#654321"
        ws.canvas._info = {}
        ws._open_lane_popup("static", [key])
        app.processEvents()
        popup = ws._lane_popups[-1]
        assert popup.canvas._signal_label(key) == "静态回退显示名"
        assert popup.canvas._signal_meta[key] == ws.canvas._signal_meta[key]
        assert popup.canvas._styles[key].color == "#654321"
        assert popup.canvas._session is None

        ws.canvas._signal_meta[key]["signal"] = "静态重命名"
        ws._refresh_lane_popup_metadata()
        assert popup.canvas._signal_label(key) == "静态重命名"


def test_real_csv_excel_dbc_multi_source_same_name_metadata(app, recording, tmp_path: Path):
    """Verify real importer metadata survives into a co-axis popup with duplicate labels."""
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_s")
    csv_path = _write_csv(
        tmp_path / "bench.csv", [100 + i for i in range(6)], [1.0 + 0.5 * i for i in range(6)]
    )
    xlsx_path = _write_xlsx(
        tmp_path / "bench.xlsx", [200 + i for i in range(6)], [2.0 + 0.25 * i for i in range(6)]
    )
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        manager = external_data_panel.ExternalSourceManager()
        csv_rec = _add_external(manager, session, csv_path, "csv_bench", "relative_s")
        xlsx_rec = _add_external(manager, session, xlsx_path, "xlsx_bench", "relative_s")
        csv_keys = _voltage_keys(csv_rec)
        xlsx_keys = _voltage_keys(xlsx_rec)
        assert len(csv_keys) == len(xlsx_keys) == 1
        all_keys = list(KEYS) + csv_keys + xlsx_keys
        _mount(ws, app, session=session, cfg=cfg, keys=all_keys)
        ws.set_signal_source_metadata(manager.catalog_entries())
        app.processEvents()

        main = ws.canvas
        ext_keys = csv_keys + xlsx_keys
        assert all(main._signal_label(key) != key for key in all_keys)
        assert {main._signal_meta[key]["source_id"] for key in ext_keys} == {
            "csv_bench", "xlsx_bench",
        }
        assert main._signal_meta[csv_keys[0]]["signal"] == main._signal_meta[xlsx_keys[0]]["signal"]

        ws._open_lane_popup("混合数据源", [KEYS[0], *ext_keys])
        app.processEvents()
        popup = ws._lane_popups[-1]
        canvas = popup.canvas
        assert canvas._session is session
        for key in popup.lane_keys:
            assert canvas._signal_label(key) == main._signal_label(key)
            assert canvas._signal_label(key) != key
            assert canvas._signal_meta[key] == main._signal_meta[key]
            assert canvas._styles[key].color == main._styles[key].color
        assert canvas._signal_label(KEYS[0]) == "State"
        assert canvas._signal_label(csv_keys[0]) == canvas._signal_label(xlsx_keys[0]) == "Voltage"
        rows = {row["key"]: row for row in canvas._cursor_data_payload()["rows"]}
        assert all(rows[key]["name"] == canvas._signal_label(key) for key in popup.lane_keys)

        # A refreshed popup must still retain source provenance and duplicate names.
        popup.refresh_shared_metadata()
        canvas = popup.canvas
        assert {canvas._signal_meta[key]["source_id"] for key in ext_keys} == {
            "csv_bench", "xlsx_bench",
        }
        assert canvas._signal_label(csv_keys[0]) == canvas._signal_label(xlsx_keys[0]) == "Voltage"
        assert canvas._session is session


def test_real_mdf_popup_keeps_display_name(app, tmp_path: Path):
    mf4 = _build_mf4(tmp_path / "only.mf4", samples=12)
    session, cfg, keys = _mdf_session(tmp_path / "cache", mf4)
    with _workspace(app) as ws:
        _mount(ws, app, session=session, cfg=cfg, keys=keys)
        assert ws.canvas._signal_label(keys[0]) == "DcBusVoltage"
        ws._open_lane_popup("MDF", keys)
        app.processEvents()
        popup = ws._lane_popups[-1]
        assert popup.canvas._session is session
        assert popup.canvas._signal_label(keys[0]) == "DcBusVoltage"
        assert popup.canvas._signal_meta[keys[0]] == ws.canvas._signal_meta[keys[0]]
