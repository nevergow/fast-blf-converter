#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""U2 图例「信号名 / Y 值」列宽可拖拽调节单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gui import theme_tokens
from gui.plot_selected_panel import SelectedSignalsPanel


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_legend_val_col_width_drag_clamp_reset_and_paint(monkeypatch, tmp_path):
    _app()
    monkeypatch.setattr(theme_tokens, "_prefs_path", lambda: tmp_path / "ui_prefs.v1")

    panel = SelectedSignalsPanel()
    panel.resize(320, 400)
    panel.show()
    _app().processEvents()

    # 初始为自动列宽，句柄存在且带 SplitHCursor
    assert panel.val_col_width() is None
    assert panel._col_resize_handle.cursor().shape() == Qt.CursorShape.SplitHCursor

    emitted: list[object] = []
    panel.val_col_width_changed.connect(emitted.append)

    # 模拟拖拽：向左拖 40px -> Y 值列加宽 40px
    panel._on_col_drag_started()
    start_w = panel._drag_start_val_w
    panel._on_col_drag_moved(-40)
    panel._on_col_drag_finished()
    assert panel.val_col_width() == start_w + 40
    assert panel.list.val_col_width() == start_w + 40
    assert panel._lbl_val_col.width() == start_w + 40
    assert emitted and emitted[-1] == start_w + 40

    # 持久化后新面板能恢复同一列宽
    panel2 = SelectedSignalsPanel()
    panel2.resize(320, 400)
    assert panel2.val_col_width() == start_w + 40
    assert panel2.list.val_col_width() == start_w + 40

    # 极窄/极宽拖拽都能安全夹紧，不挤死信号名列
    panel.set_val_col_width(10)
    assert panel.val_col_width() == panel.MIN_VAL_COL_WIDTH
    panel.set_val_col_width(9999)
    assert panel.val_col_width() <= panel._max_val_col_width_for_header()

    # 填入测试信号并离屏渲染一帧确保委托绘制无异常
    panel.set_items([
        {"key": "ch1/BMS/PackVoltage", "name": "PackVoltage_VeryLongSignalName", "unit": "V", "color": "#245B7A", "visible": True},
    ])
    panel.update_cursor_readout({"values": {"ch1/BMS/PackVoltage": 384.52}, "t": 12.345})
    pm = panel.grab()
    assert not pm.isNull() and pm.width() > 0

    # 双击复位默认宽度并持久化清空
    panel.reset_val_col_width()
    assert panel.val_col_width() is None
    assert panel.list.val_col_width() is None
    assert theme_tokens.load_ui_prefs().get("legend_val_col_width") is None
