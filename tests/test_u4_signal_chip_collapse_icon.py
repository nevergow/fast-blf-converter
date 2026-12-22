#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""U4 信号标签折叠按钮图标及缺失矢量图标修复单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from gui import icons as ui_icons
from gui.plot_minimap import SignalChipStrip


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _count_visible_pixels(icon, size: int = 16) -> int:
    pm = icon.pixmap(QSize(size, size))
    img = pm.toImage()
    count = 0
    for y in range(img.height()):
        for x in range(img.width()):
            if img.pixelColor(x, y).alpha() > 20:
                count += 1
    return count


def test_previously_missing_icons_render_non_empty_pixels():
    _app()
    for name in ("chevron-up", "chevron-down", "more-v", "check-all", "clear"):
        ic = ui_icons.icon(name, size=16)
        assert not ic.isNull(), f"图标 {name} 为空"
        vis = _count_visible_pixels(ic, 16)
        assert vis >= 8, f"图标 {name} 渲染像素过少 ({vis})，疑似空白图标"


def test_signal_chip_strip_collapse_button_icon_visible_in_both_states():
    _app()
    strip = SignalChipStrip()
    # 展开态应显示清晰的向上箭头图标（而非空白正方形）
    assert not strip.is_collapsed()
    assert _count_visible_pixels(strip.btn_collapse.icon(), 13) >= 6
    assert "收起" in strip.btn_collapse.toolTip()

    # 折叠态应显示清晰的向下箭头图标
    strip.set_collapsed(True, emit=False)
    assert strip.is_collapsed()
    assert _count_visible_pixels(strip.btn_collapse.icon(), 13) >= 6
    assert "展开" in strip.btn_collapse.toolTip()
