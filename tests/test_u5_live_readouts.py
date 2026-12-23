#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""U5 实时读数弹出独立悬浮窗 + 全列可调列宽单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QHeaderView

from gui import theme_tokens
from gui.plot_live_readouts import LiveReadoutPanel
from gui.plot_view import PreviewWorkspace


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_live_readout_all_columns_resizable_and_persisted(monkeypatch):
    _app()
    store: dict = {}
    monkeypatch.setattr(theme_tokens, "load_ui_prefs", lambda: dict(store))
    monkeypatch.setattr(theme_tokens, "save_ui_prefs", lambda data: store.update(data))

    panel = LiveReadoutPanel()
    hdr = panel.table.horizontalHeader()
    assert not hdr.stretchLastSection(), "末列不应被强制拉伸，需允许自由调节每一列宽度"
    for col in range(len(panel.model.HEADERS)):
        assert hdr.sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive

    # 调整每一列宽度（含第 0 列眼睛按钮、第 1 列信号名与最后一列 ΔY）
    target_widths = [30, 240, 82, 160, 130, 140, 145, 155]
    for col, w in enumerate(target_widths):
        panel.table.setColumnWidth(col, w)
    assert panel.column_widths() == target_widths
    assert store.get(LiveReadoutPanel.PREF_KEY_COL_WIDTHS) == target_widths

    # 新建实例应恢复持久化的列宽
    panel2 = LiveReadoutPanel()
    assert panel2.column_widths() == target_widths

    # 复位默认列宽
    panel2.reset_column_widths(persist=True)
    assert panel2.column_widths() == list(LiveReadoutPanel.DEFAULT_COLUMN_WIDTHS)


def test_live_readout_popout_and_return_to_bottom():
    _app()
    view = PreviewWorkspace()
    view.resize(1100, 720)
    view.show()
    view._set_toolbar_enabled(True)
    _app().processEvents()
    assert view.live_readouts.parentWidget() is view._main_col
    assert view.live_readouts.btn_popout.isVisible()

    # 模拟游标数据
    payload = {
        "hover_t": 1.25,
        "rows": [
            {
                "key": "ch1/BMS/PackVoltage",
                "name": "PackVoltage",
                "unit": "V",
                "color": "#38bdf8",
                "hover": 402.5,
                "c": 401.0,
                "a": 400.0,
                "b": 405.0,
                "delta": 5.0,
            }
        ],
    }
    view.live_readouts.update_payload(payload)

    # 弹出独立悬浮窗
    view.popout_live_readouts()
    assert view.readout_popover.isVisible()
    assert view.live_readouts.parentWidget() is view.readout_popover
    assert view.live_readouts.is_floating()
    assert view.live_readouts.is_expanded()
    assert not view.live_readouts.btn_popout.isVisible()
    assert view.live_readouts.model.rowCount() == 1

    # 独立悬浮窗可自由调整大小，且表高解除 126px 锁定
    view.readout_popover.resize(920, 420)
    _app().processEvents()
    assert view.readout_popover.width() == 920
    assert view.readout_popover.height() == 420
    assert view.live_readouts.table.maximumHeight() > 1000

    # 关闭独立悬浮窗后自动归位到底部
    view.readout_popover.hide()
    _app().processEvents()
    assert not view.readout_popover.isVisible()
    assert view.live_readouts.parentWidget() is view._main_col
    assert not view.live_readouts.is_floating()
    assert view.live_readouts.table.maximumHeight() == LiveReadoutPanel.DOCKED_TABLE_HEIGHT
    assert view.live_readouts.isVisible()
