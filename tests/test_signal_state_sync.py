#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：图例移除/清空信号后，图例、信号标签、实时读数与画布必须同步更新。

覆盖三种状态的区分：
- 已加载缓存（静态回退下为完整原始快照 _static_data_raw / 会话 _cache）；
- 当前视图已选信号（画布 _keys / 图例）；
- 当前可见信号（眼睛，仅控制 _visible，不等于移除）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import main as gui_main  # noqa: E402
from gui import presets as preset_store  # noqa: E402
from gui import theme_tokens  # noqa: E402

S1, S2, S3 = "ch1/M/S1", "ch1/M/S2", "ch1/M/S3"


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-gui"])
    assert isinstance(app, QApplication)
    gui_main.load_theme(app, theme_tokens.LIGHT_MODE)
    return app


def _make_loaded_window(tmp_path: Path, monkeypatch, qapp) -> gui_main.MainWindow:
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "cfg"))
    preset_store._DIR_CACHE.clear()
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    win.dbc_by_channel = {1: str(tmp_path / "demo.dbc")}
    win.channel_summary = {
        "1": {
            "dbc": str(tmp_path / "demo.dbc"),
            "messages": [{
                "id": 1, "id_hex": "0x1", "name": "M", "frame_count": 100, "cycle_ms": 10.0,
                "signals": [
                    {"name": f"S{i}", "unit": "V", "bit_len": 8, "byte_order": "intel",
                     "is_signed": False, "factor": 1.0, "offset": 0.0}
                    for i in (1, 2, 3)
                ],
            }],
        },
    }
    win._populate_signal_tree()
    win.switch_workspace("preview", animate=False)
    ws = win.preview_workspace
    ts = [0.0, 1.0, 2.0]
    ws.set_static_data({
        "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
        "series": [
            {"channel": 1, "message": "M", "signal": f"S{i}", "unit": "V", "t": ts,
             "min": [float(i)] * 3, "max": [float(i)] * 3, "mean": [float(i)] * 3}
            for i in (1, 2, 3)
        ],
    })
    qapp.processEvents()
    return win


def _state(win: gui_main.MainWindow) -> dict:
    ws = win.preview_workspace
    return {
        "panel": list(win.selected_panel.keys()),
        "canvas": list(ws.canvas.keys()),
        "chips": list(ws.signal_chip_strip._chip_frames.keys()),
        "visible": set(ws.visible_keys()),
        "readout": [row.get("key") for row in ws.canvas._cursor_data_payload().get("rows") or []],
        "raw": [str(s.get("signal")) for s in (ws.canvas._static_data_raw or {}).get("series") or []],
    }


def test_remove_signal_clears_legend_chips_and_readout(qapp, tmp_path, monkeypatch) -> None:
    win = _make_loaded_window(tmp_path, monkeypatch, qapp)
    try:
        initial = _state(win)
        assert set(initial["canvas"]) == {S1, S2, S3}
        assert set(initial["panel"]) == {S1, S2, S3}
        assert set(initial["chips"]) == {S1, S2, S3}
        assert set(initial["readout"]) == {S1, S2, S3}

        win._on_selected_remove_requested([S1])
        qapp.processEvents()
        state = _state(win)
        assert state["panel"] == state["canvas"] == state["chips"] == [S2, S3]
        assert state["visible"] == {S2, S3}
        assert state["readout"] == [S2, S3]
        # 缓存与原始数据不受影响
        assert state["raw"] == ["S1", "S2", "S3"]
        assert S1 not in win._selected_order

        win._on_selected_clear_all()
        qapp.processEvents()
        state = _state(win)
        assert state["panel"] == state["canvas"] == state["chips"] == []
        assert state["readout"] == []
        assert state["visible"] == set()
        assert state["raw"] == ["S1", "S2", "S3"]
        assert win._selected_order == []
    finally:
        win.close()


def test_eye_hide_only_controls_visibility(qapp, tmp_path, monkeypatch) -> None:
    win = _make_loaded_window(tmp_path, monkeypatch, qapp)
    try:
        ws = win.preview_workspace
        ws.set_signal_visible(S2, False)
        qapp.processEvents()
        state = _state(win)
        # 眼睛隐藏：仍是已选信号，图例/标签仍在；仅 visible 与读数变化
        assert state["canvas"] == [S1, S2, S3]
        assert state["panel"] == [S1, S2, S3]
        assert state["chips"] == [S1, S2, S3]
        assert state["visible"] == {S1, S3}
        assert state["readout"] == [S1, S3]
        assert state["raw"] == ["S1", "S2", "S3"]

        ws.set_signal_visible(S2, True)
        qapp.processEvents()
        assert _state(win)["visible"] == {S1, S2, S3}
    finally:
        win.close()


def test_readd_after_remove_and_clear_has_no_duplicates_or_resurrection(qapp, tmp_path, monkeypatch) -> None:
    win = _make_loaded_window(tmp_path, monkeypatch, qapp)
    try:
        win._on_selected_remove_requested([S1])
        qapp.processEvents()
        win._on_signals_dragged_in([S1], -1)
        qapp.processEvents()
        state = _state(win)
        assert state["canvas"] == [S2, S3, S1]
        assert state["panel"] == [S2, S3, S1]
        assert len(state["canvas"]) == len(set(state["canvas"]))
        assert state["chips"] == [S2, S3, S1]

        win._on_selected_clear_all()
        qapp.processEvents()
        win._on_signals_dragged_in([S2], -1)
        qapp.processEvents()
        state = _state(win)
        # 只重新出现主动添加的信号，已删除的 S1/S3 不会复活
        assert state["canvas"] == [S2]
        assert state["panel"] == [S2]
        assert state["chips"] == [S2]
        assert state["visible"] == {S2}
        assert state["readout"] == [S2]
    finally:
        win.close()
