#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""问题4回归：DBC 通道按需管理（无默认空通道 / 手动添加 / 删除清理 / 不重编号）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt

from gui import external_signal_tree
from gui.plot_selected_list import _SEL_KEY_ROLE
from gui.signal_tree import CH_ROLE, NODE_CHANNEL, NODE_ROLE
from tests.test_export_formula import _wait, _window
from tests.test_export_formula import app as app  # noqa: F401


def _channel_rows(win) -> dict[int, object]:
    out: dict[int, object] = {}
    for row in range(win.signal_model.rowCount()):
        it = win.signal_model.item(row)
        if it is not None and it.data(NODE_ROLE) == NODE_CHANNEL:
            out[int(it.data(CH_ROLE) or 0)] = it
    return out


def test_no_default_empty_channels_and_add_on_demand(app):  # noqa: F811
    with _window(app, with_dbc=False) as win:
        # 不再默认预置 Ch1~Ch8 空通道
        assert _channel_rows(win) == {}
        assert win.channel_slots == set()
        # 用户通过「添加通道」显式加入；已有通道不会重复建
        assert win._add_channel(3) is True
        assert win._add_channel(3) is False
        rows = _channel_rows(win)
        assert set(rows) == {3}
        assert "Ch3" in rows[3].text()
        assert win._add_channel(7) is True
        assert set(_channel_rows(win)) == {3, 7}
        assert win._manual_channels == {3, 7}
        assert win.channel_slots == {3, 7}
        # 通道号显式存于 CH_ROLE：增删其他通道不重编号
        assert int(_channel_rows(win)[7].data(CH_ROLE) or 0) == 7


def test_delete_channel_clears_dbc_selection_legend_and_keeps_numbering(app):  # noqa: F811
    with _window(app, with_dbc=True) as win:
        # 树的通道只来自真实观测（BLF 中 Ch1/Ch2 有帧）/ DBC 绑定 / 手动添加
        assert {1, 2} <= set(_channel_rows(win))
        assert win._add_channel(5) is True
        key = next(iter(win._selected_order))
        assert key.startswith("ch1/")
        win.start_plot_preview()
        _wait(
            app,
            lambda: win.plot_worker is None
            and win.preview_workspace.has_data()
            and key in win.preview_workspace.canvas.keys(),
            30,
            "preview with ch1 signal",
        )
        assert key in win.preview_workspace.visible_keys()
        blf_path = Path(win.entries[0].path)
        dbc_path = Path(win.dbc_by_channel[1])

        assert win.remove_channel(1) is True
        app.processEvents()

        # 通道行与 DBC 绑定消失；Ch2/Ch5 保持原编号，不复用/重排为 Ch1
        rows = _channel_rows(win)
        assert set(rows) == {2, 5}
        assert int(rows[2].data(CH_ROLE) or 0) == 2
        assert int(rows[5].data(CH_ROLE) or 0) == 5
        assert 1 not in win.dbc_by_channel
        assert 1 not in win.channel_slots
        assert 1 not in win._blf_scan_channels
        assert "1" not in win.channel_summary
        # 已选/勾选/画布/图例全部清理，不留 ch1 信号
        assert not any(str(k).startswith("ch1/") for k in win._selected_order)
        assert not any(str(k).startswith("ch1/") for k in (win._checked_keys_cache or set()))
        assert not any(str(k).startswith("ch1/") for k in win.preview_workspace.canvas.keys())
        assert win._find_signal_item(key) is None
        lst = win.selected_panel.list
        legend_keys = {
            str(lst.item(i).data(_SEL_KEY_ROLE) or "")
            for i in range(lst.count())
        }
        assert not any(k.startswith("ch1/") for k in legend_keys)
        # 树重建后已删除通道不会复活
        win._populate_signal_tree()
        app.processEvents()
        assert set(_channel_rows(win)) == {2, 5}
        assert win._find_signal_item(key) is None
        # 原始数据文件保留
        assert blf_path.is_file()
        assert dbc_path.is_file()
        # 外部/虚拟来源分类不能被删除
        assert win.remove_channel(external_signal_tree.EXTERNAL_GROUP_CHANNEL) is False
        assert win.remove_channel(999) is False
