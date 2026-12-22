#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""U3 全部弹出窗口与浮层支持调整大小单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QLabel

from gui.main_dialogs import AboutDialog, CacheSettingsDialog
from gui.plot_minimap import ViewStylePopover
from gui.plot_pickers import ExportProgressDialog
from gui.plot_style_drawer import CurveStylePopover
from gui.plot_view_panel_window import ViewRefFloatingWindow


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _assert_resizable(widget, min_w: int, target_w: int, target_h: int) -> None:
    assert widget.maximumWidth() > widget.minimumWidth(), f"{type(widget).__name__} 宽度被锁死"
    assert widget.maximumHeight() > widget.minimumHeight(), f"{type(widget).__name__} 高度被锁死"
    assert widget.minimumWidth() <= min_w + 80
    widget.resize(target_w, target_h)
    _app().processEvents()
    assert widget.width() == target_w
    assert widget.height() == target_h


def test_floating_and_popover_windows_are_resizable():
    _app()

    # 1. ViewRefFloatingWindow（坐标轴与视图 / 图例弹出窗共用）
    floating = ViewRefFloatingWindow(title_key="图例 · 已选信号")
    host = QLabel("host")
    floating.host_widget(host)
    _assert_resizable(floating, 260, 520, 640)
    assert floating._resize_ctrl.hit_edges(QPoint(floating.width() - 2, floating.height() - 2)) == (2 | 8)
    assert floating._resize_ctrl.grip.cursor().shape() == Qt.CursorShape.SizeFDiagCursor
    # 用户拖拽调整后再次调用 sync_hosted_size 应保留用户尺寸
    floating._on_user_resized()
    floating.sync_hosted_size()
    assert floating.width() == 520
    assert floating.height() == 640

    # 2. CurveStylePopover（曲线样式气泡浮层）
    curve_pop = CurveStylePopover()
    _assert_resizable(curve_pop, 268, 420, 540)
    curve_pop._on_user_resized()
    curve_pop.show_near(QPoint(600, 300))
    assert curve_pop.width() == 420
    assert curve_pop.height() == 540
    curve_pop.hide()

    # 3. ViewStylePopover（视图/参考线浮层）
    view_pop = ViewStylePopover()
    _assert_resizable(view_pop, 268, 460, 580)
    view_pop._on_user_resized()
    view_pop.show_above(QPoint(600, 700))
    assert view_pop.width() == 460
    assert view_pop.height() == 580
    view_pop.hide()


def test_dialogs_are_resizable_with_size_grip():
    _app()

    about = AboutDialog({"version": "1.0.3", "kernel_version": "0.1.0"})
    _assert_resizable(about, 440, 640, 460)
    assert about.isSizeGripEnabled()

    cache_dlg = CacheSettingsDialog(512, None)
    _assert_resizable(cache_dlg, 520, 680, 360)
    assert cache_dlg.isSizeGripEnabled()

    exp_dlg = ExportProgressDialog("导出测试")
    _assert_resizable(exp_dlg, 410, 680, 260)
    assert exp_dlg.isSizeGripEnabled()
