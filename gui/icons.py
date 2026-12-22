#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精密线性矢量图标系统（纯 QPainter，零外部依赖，支持双主题与 2x HiDPI）。

设计原则：
* 1.65px 统一描边、圆润端帽与折角（RoundCap / RoundJoin），风格对标 Braun / Leica / Linear；
* 按当前主题（Dark / Light）动态着色，一次性为每个 QIcon 渲染 Normal / Active / Disabled 三态；
* 不依赖 QtSvg 或外部字体文件，开发态与 PyInstaller 冻结态渲染完全一致。
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

try:
    import theme_tokens  # type: ignore
except ImportError:
    from gui import theme_tokens  # type: ignore


def _draw_glyph(painter: QPainter, name: str, color: QColor, size: float) -> None:
    """在 24×24 虚拟坐标系中绘制统一线宽的线性矢量图标。"""
    s = size / 24.0
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(s, s)

    pen = QPen(color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "folder-plus":
        p = QPainterPath()
        p.moveTo(3, 7)
        p.quadTo(3, 5, 5, 5)
        p.lineTo(9.5, 5)
        p.lineTo(11.5, 7.5)
        p.lineTo(19, 7.5)
        p.quadTo(21, 7.5, 21, 9.5)
        p.lineTo(21, 17.5)
        p.quadTo(21, 19.5, 19, 19.5)
        p.lineTo(5, 19.5)
        p.quadTo(3, 19.5, 3, 17.5)
        p.closeSubpath()
        painter.drawPath(p)
        painter.drawLine(QPointF(12, 11), QPointF(12, 16))
        painter.drawLine(QPointF(9.5, 13.5), QPointF(14.5, 13.5))

    elif name == "scan":
        p = QPainterPath()
        p.moveTo(3, 12.5)
        p.lineTo(6.5, 12.5)
        p.lineTo(9, 6.5)
        p.lineTo(12.5, 17.5)
        p.lineTo(15.5, 10)
        p.lineTo(17.5, 12.5)
        p.lineTo(21, 12.5)
        painter.drawPath(p)

    elif name == "waveform":
        painter.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2.5, 2.5)
        p = QPainterPath()
        p.moveTo(5.5, 13)
        p.lineTo(8.2, 13)
        p.lineTo(10.2, 8.5)
        p.lineTo(13.2, 15.5)
        p.lineTo(15.5, 11)
        p.lineTo(18.5, 11)
        painter.drawPath(p)

    elif name == "export-html":
        p = QPainterPath()
        p.moveTo(14, 3.5)
        p.lineTo(7, 3.5)
        p.quadTo(5, 3.5, 5, 5.5)
        p.lineTo(5, 18.5)
        p.quadTo(5, 20.5, 7, 20.5)
        p.lineTo(17, 20.5)
        p.quadTo(19, 20.5, 19, 18.5)
        p.lineTo(19, 12)
        painter.drawPath(p)
        painter.drawLine(QPointF(13.5, 10.5), QPointF(20, 4))
        p2 = QPainterPath()
        p2.moveTo(15.5, 4)
        p2.lineTo(20, 4)
        p2.lineTo(20, 8.5)
        painter.drawPath(p2)
        painter.drawLine(QPointF(8.5, 14.5), QPointF(14.5, 14.5))
        painter.drawLine(QPointF(8.5, 17.3), QPointF(12.5, 17.3))

    elif name == "plus-circle":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawLine(QPointF(12, 8.5), QPointF(12, 15.5))
        painter.drawLine(QPointF(8.5, 12), QPointF(15.5, 12))

    elif name == "trash":
        painter.drawLine(QPointF(4.5, 6.5), QPointF(19.5, 6.5))
        p = QPainterPath()
        p.moveTo(9.2, 6.5)
        p.lineTo(9.8, 4.2)
        p.lineTo(14.2, 4.2)
        p.lineTo(14.8, 6.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(6.5, 6.5)
        p2.lineTo(7.4, 18.5)
        p2.quadTo(7.6, 20, 9.2, 20)
        p2.lineTo(14.8, 20)
        p2.quadTo(16.4, 20, 16.6, 18.5)
        p2.lineTo(17.5, 6.5)
        painter.drawPath(p2)
        painter.drawLine(QPointF(10.2, 10.5), QPointF(10.5, 16.5))
        painter.drawLine(QPointF(13.8, 10.5), QPointF(13.5, 16.5))

    elif name == "preset":
        p = QPainterPath()
        p.moveTo(12, 4)
        p.lineTo(20, 8.2)
        p.lineTo(12, 12.4)
        p.lineTo(4, 8.2)
        p.closeSubpath()
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(4, 12.2)
        p2.lineTo(12, 16.4)
        p2.lineTo(20, 12.2)
        painter.drawPath(p2)
        p3 = QPainterPath()
        p3.moveTo(4, 16.2)
        p3.lineTo(12, 20.4)
        p3.lineTo(20, 16.2)
        painter.drawPath(p3)

    elif name == "save":
        p = QPainterPath()
        p.moveTo(5.5, 4)
        p.lineTo(16, 4)
        p.lineTo(19.5, 7.5)
        p.lineTo(19.5, 18.5)
        p.quadTo(19.5, 20, 18, 20)
        p.lineTo(5.5, 20)
        p.quadTo(4, 20, 4, 18.5)
        p.lineTo(4, 5.5)
        p.quadTo(4, 4, 5.5, 4)
        p.closeSubpath()
        painter.drawPath(p)
        painter.drawRect(QRectF(8, 4, 7, 5))
        painter.drawRoundedRect(QRectF(7.5, 13, 9, 7), 1.0, 1.0)

    elif name == "folder-open":
        p = QPainterPath()
        p.moveTo(3, 7)
        p.quadTo(3, 5.2, 4.8, 5.2)
        p.lineTo(9.2, 5.2)
        p.lineTo(11, 7.4)
        p.lineTo(18.5, 7.4)
        p.quadTo(20, 7.4, 20, 9)
        p.lineTo(20, 10.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(3, 18.2)
        p2.lineTo(5.5, 11)
        p2.lineTo(21, 11)
        p2.lineTo(18.7, 18.2)
        p2.quadTo(18.4, 19.2, 17.2, 19.2)
        p2.lineTo(4.2, 19.2)
        p2.quadTo(3, 19.2, 3, 18.2)
        p2.closeSubpath()
        painter.drawPath(p2)

    elif name in ("sliders", "sliders-h"):
        painter.drawLine(QPointF(4, 7), QPointF(20, 7))
        painter.drawLine(QPointF(4, 12), QPointF(20, 12))
        painter.drawLine(QPointF(4, 17), QPointF(20, 17))
        painter.setBrush(color)
        painter.drawEllipse(QPointF(9, 7), 2.0, 2.0)
        painter.drawEllipse(QPointF(15.5, 12), 2.0, 2.0)
        painter.drawEllipse(QPointF(10.5, 17), 2.0, 2.0)

    elif name == "terminal":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.5, 2.5)
        p = QPainterPath()
        p.moveTo(7.5, 9.5)
        p.lineTo(10.8, 12)
        p.lineTo(7.5, 14.5)
        painter.drawPath(p)
        painter.drawLine(QPointF(12.8, 14.5), QPointF(16.5, 14.5))

    elif name == "play":
        p = QPainterPath()
        p.moveTo(7.5, 5.2)
        p.lineTo(19, 12)
        p.lineTo(7.5, 18.8)
        p.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(p)

    elif name == "search":
        painter.drawEllipse(QRectF(4.2, 4.2, 12.2, 12.2))
        painter.drawLine(QPointF(14.8, 14.8), QPointF(19.8, 19.8))

    elif name == "file-dbc":
        p = QPainterPath()
        p.moveTo(6.5, 3.5)
        p.lineTo(14, 3.5)
        p.lineTo(18.5, 8)
        p.lineTo(18.5, 19)
        p.quadTo(18.5, 20.5, 17, 20.5)
        p.lineTo(6.5, 20.5)
        p.quadTo(5, 20.5, 5, 19)
        p.lineTo(5, 5)
        p.quadTo(5, 3.5, 6.5, 3.5)
        p.closeSubpath()
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(13.5, 3.5)
        p2.lineTo(13.5, 8.2)
        p2.lineTo(18.5, 8.2)
        painter.drawPath(p2)
        painter.drawLine(QPointF(8.2, 12.8), QPointF(15.2, 12.8))
        painter.drawLine(QPointF(8.2, 16.2), QPointF(13.2, 16.2))

    elif name in ("remove", "x"):
        painter.drawLine(QPointF(5.5, 5.5), QPointF(18.5, 18.5))
        painter.drawLine(QPointF(18.5, 5.5), QPointF(5.5, 18.5))

    elif name == "upload-drop":
        p = QPainterPath()
        p.moveTo(12, 15.5)
        p.lineTo(12, 5.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(8, 9.5)
        p2.lineTo(12, 5.5)
        p2.lineTo(16, 9.5)
        painter.drawPath(p2)
        p3 = QPainterPath()
        p3.moveTo(4.5, 15.5)
        p3.lineTo(4.5, 18)
        p3.quadTo(4.5, 19.5, 6.2, 19.5)
        p3.lineTo(17.8, 19.5)
        p3.quadTo(19.5, 19.5, 19.5, 18)
        p3.lineTo(19.5, 15.5)
        painter.drawPath(p3)

    elif name == "sun":
        painter.drawEllipse(QPointF(12, 12), 4.0, 4.0)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = 12.0 + math.cos(rad) * 6.8
            y1 = 12.0 + math.sin(rad) * 6.8
            x2 = 12.0 + math.cos(rad) * 9.0
            y2 = 12.0 + math.sin(rad) * 9.0
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    elif name == "moon":
        p = QPainterPath()
        p.moveTo(19.2, 14.5)
        p.cubicTo(17.6, 17.8, 13.8, 19.6, 10.1, 18.6)
        p.cubicTo(6.3, 17.6, 4.1, 13.7, 5.1, 9.9)
        p.cubicTo(5.8, 7.1, 8.1, 5.0, 10.9, 4.5)
        p.cubicTo(9.4, 7.6, 10.4, 11.4, 13.3, 13.3)
        p.cubicTo(15.1, 14.5, 17.2, 14.8, 19.2, 14.5)
        p.closeSubpath()
        painter.drawPath(p)

    elif name == "contrast":
        # 外观切换双半圆精密符号
        painter.drawEllipse(QRectF(3.8, 3.8, 16.4, 16.4))
        p = QPainterPath()
        p.moveTo(12, 3.8)
        p.arcTo(QRectF(3.8, 3.8, 16.4, 16.4), 90, -180)
        p.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(p)

    elif name == "stop":
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(6, 6, 12, 12), 2.2, 2.2)

    elif name == "filter":
        p = QPainterPath()
        p.moveTo(4, 5.5)
        p.lineTo(20, 5.5)
        p.lineTo(14, 12.2)
        p.lineTo(14, 18.5)
        p.lineTo(10, 16.5)
        p.lineTo(10, 12.2)
        p.closeSubpath()
        painter.drawPath(p)

    elif name == "expand-all":
        p = QPainterPath()
        p.moveTo(7, 9)
        p.lineTo(12, 4.5)
        p.lineTo(17, 9)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(7, 15)
        p2.lineTo(12, 19.5)
        p2.lineTo(17, 15)
        painter.drawPath(p2)

    elif name == "collapse-all":
        p = QPainterPath()
        p.moveTo(7, 5.5)
        p.lineTo(12, 10)
        p.lineTo(17, 5.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(7, 18.5)
        p2.lineTo(12, 14)
        p2.lineTo(17, 18.5)
        painter.drawPath(p2)

    elif name == "download":
        painter.drawLine(QPointF(12, 4.5), QPointF(12, 14.5))
        p = QPainterPath()
        p.moveTo(8, 10.8)
        p.lineTo(12, 14.8)
        p.lineTo(16, 10.8)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(4.5, 15.5)
        p2.lineTo(4.5, 18)
        p2.quadTo(4.5, 19.5, 6.2, 19.5)
        p2.lineTo(17.8, 19.5)
        p2.quadTo(19.5, 19.5, 19.5, 18)
        p2.lineTo(19.5, 15.5)
        painter.drawPath(p2)

    elif name == "ruler":
        painter.drawLine(QPointF(7, 4.5), QPointF(7, 19.5))
        painter.drawLine(QPointF(17, 4.5), QPointF(17, 19.5))
        painter.drawLine(QPointF(7, 12), QPointF(17, 12))
        p = QPainterPath()
        p.moveTo(10, 9.5)
        p.lineTo(7, 12)
        p.lineTo(10, 14.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(14, 9.5)
        p2.lineTo(17, 12)
        p2.lineTo(14, 14.5)
        painter.drawPath(p2)

    elif name == "undo":
        p = QPainterPath()
        p.moveTo(9, 7)
        p.lineTo(4.5, 11)
        p.lineTo(9, 15)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(5.5, 11)
        p2.lineTo(14.5, 11)
        p2.cubicTo(18.5, 11, 19.5, 14, 19.5, 16)
        p2.cubicTo(19.5, 18, 17.5, 19, 15, 19)
        painter.drawPath(p2)

    elif name == "redo":
        p = QPainterPath()
        p.moveTo(15, 7)
        p.lineTo(19.5, 11)
        p.lineTo(15, 15)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(18.5, 11)
        p2.lineTo(9.5, 11)
        p2.cubicTo(5.5, 11, 4.5, 14, 4.5, 16)
        p2.cubicTo(4.5, 18, 6.5, 19, 9, 19)
        painter.drawPath(p2)

    elif name == "eye":
        p = QPainterPath()
        p.moveTo(2.5, 12)
        p.cubicTo(5.2, 6.8, 8.6, 5.2, 12, 5.2)
        p.cubicTo(15.4, 5.2, 18.8, 6.8, 21.5, 12)
        p.cubicTo(18.8, 17.2, 15.4, 18.8, 12, 18.8)
        p.cubicTo(8.6, 18.8, 5.2, 17.2, 2.5, 12)
        p.closeSubpath()
        painter.drawPath(p)
        painter.drawEllipse(QPointF(12, 12), 2.8, 2.8)

    elif name == "eye-off":
        p1 = QPainterPath()
        p1.moveTo(10.0, 5.5)
        p1.cubicTo(14.5, 4.7, 18.7, 7.0, 21.5, 12.0)
        p1.cubicTo(20.6, 13.6, 19.4, 15.0, 18.1, 16.0)
        painter.drawPath(p1)
        p2 = QPainterPath()
        p2.moveTo(14.2, 18.4)
        p2.cubicTo(9.8, 19.3, 5.4, 17.0, 2.5, 12.0)
        p2.cubicTo(3.5, 10.2, 4.7, 8.8, 6.1, 7.8)
        painter.drawPath(p2)
        p3 = QPainterPath()
        p3.moveTo(9.8, 10.2)
        p3.cubicTo(9.0, 11.4, 9.2, 13.0, 10.4, 14.0)
        p3.cubicTo(11.4, 14.8, 12.8, 14.9, 13.8, 14.2)
        painter.drawPath(p3)
        painter.drawLine(QPointF(3.5, 3.5), QPointF(20.5, 20.5))

    elif name == "panel-left":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.5, 2.5)
        painter.drawLine(QPointF(9.2, 4.5), QPointF(9.2, 19.5))

    elif name == "panel-right":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.5, 2.5)
        painter.drawLine(QPointF(14.8, 4.5), QPointF(14.8, 19.5))

    elif name == "cursor-line":
        painter.drawLine(QPointF(12.0, 3.5), QPointF(12.0, 20.5))
        painter.drawRoundedRect(QRectF(8.5, 4.0, 7.0, 5.2), 1.5, 1.5)
        painter.drawEllipse(QPointF(12.0, 14.5), 2.0, 2.0)

    elif name == "fit-all":
        tl = QPainterPath()
        tl.moveTo(4.5, 9)
        tl.lineTo(4.5, 5.8)
        tl.quadTo(4.5, 4.5, 5.8, 4.5)
        tl.lineTo(9, 4.5)
        painter.drawPath(tl)
        tr = QPainterPath()
        tr.moveTo(15, 4.5)
        tr.lineTo(18.2, 4.5)
        tr.quadTo(19.5, 4.5, 19.5, 5.8)
        tr.lineTo(19.5, 9)
        painter.drawPath(tr)
        br = QPainterPath()
        br.moveTo(19.5, 15)
        br.lineTo(19.5, 18.2)
        br.quadTo(19.5, 19.5, 18.2, 19.5)
        br.lineTo(15, 19.5)
        painter.drawPath(br)
        bl = QPainterPath()
        bl.moveTo(9, 19.5)
        bl.lineTo(5.8, 19.5)
        bl.quadTo(4.5, 19.5, 4.5, 18.2)
        bl.lineTo(4.5, 15)
        painter.drawPath(bl)

    elif name == "fit-x":
        painter.drawLine(QPointF(4.5, 12), QPointF(19.5, 12))
        left_head = QPainterPath()
        left_head.moveTo(8.2, 8.2)
        left_head.lineTo(4.5, 12)
        left_head.lineTo(8.2, 15.8)
        painter.drawPath(left_head)
        right_head = QPainterPath()
        right_head.moveTo(15.8, 8.2)
        right_head.lineTo(19.5, 12)
        right_head.lineTo(15.8, 15.8)
        painter.drawPath(right_head)

    elif name == "fit-y":
        painter.drawLine(QPointF(12, 4.5), QPointF(12, 19.5))
        top_head = QPainterPath()
        top_head.moveTo(8.2, 8.2)
        top_head.lineTo(12, 4.5)
        top_head.lineTo(15.8, 8.2)
        painter.drawPath(top_head)
        bot_head = QPainterPath()
        bot_head.moveTo(8.2, 15.8)
        bot_head.lineTo(12, 19.5)
        bot_head.lineTo(15.8, 15.8)
        painter.drawPath(bot_head)

    elif name == "chevron-down":
        chev_pen = QPen(color, 2.0)
        chev_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        chev_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(chev_pen)
        p = QPainterPath()
        p.moveTo(4.8, 8.2)
        p.lineTo(12.0, 15.8)
        p.lineTo(19.2, 8.2)
        painter.drawPath(p)

    elif name == "chevron-up":
        chev_pen = QPen(color, 2.0)
        chev_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        chev_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(chev_pen)
        p = QPainterPath()
        p.moveTo(4.8, 15.8)
        p.lineTo(12.0, 8.2)
        p.lineTo(19.2, 15.8)
        painter.drawPath(p)

    elif name == "chevron-right":
        chev_pen = QPen(color, 2.0)
        chev_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        chev_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(chev_pen)
        p = QPainterPath()
        p.moveTo(8.2, 4.8)
        p.lineTo(15.8, 12.0)
        p.lineTo(8.2, 19.2)
        painter.drawPath(p)

    elif name == "more":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(5.5, 12), 1.65, 1.65)
        painter.drawEllipse(QPointF(12.0, 12), 1.65, 1.65)
        painter.drawEllipse(QPointF(18.5, 12), 1.65, 1.65)

    elif name == "more-v":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(12.0, 5.5), 1.65, 1.65)
        painter.drawEllipse(QPointF(12.0, 12.0), 1.65, 1.65)
        painter.drawEllipse(QPointF(12.0, 18.5), 1.65, 1.65)

    elif name == "check":
        p = QPainterPath()
        p.moveTo(5.2, 12.6)
        p.lineTo(9.8, 17.2)
        p.lineTo(19.0, 7.4)
        painter.drawPath(p)

    elif name == "check-all":
        p1 = QPainterPath()
        p1.moveTo(2.8, 12.8)
        p1.lineTo(7.0, 17.0)
        p1.lineTo(15.2, 7.6)
        painter.drawPath(p1)
        p2 = QPainterPath()
        p2.moveTo(9.8, 14.4)
        p2.lineTo(12.4, 17.0)
        p2.lineTo(20.8, 7.6)
        painter.drawPath(p2)

    elif name == "clear":
        painter.drawEllipse(QRectF(4.0, 4.0, 16.0, 16.0))
        painter.drawLine(QPointF(9.0, 9.0), QPointF(15.0, 15.0))
        painter.drawLine(QPointF(15.0, 9.0), QPointF(9.0, 15.0))

    elif name == "file":
        p = QPainterPath()
        p.moveTo(6.5, 3.5)
        p.lineTo(14, 3.5)
        p.lineTo(18.5, 8)
        p.lineTo(18.5, 19)
        p.quadTo(18.5, 20.5, 17, 20.5)
        p.lineTo(6.5, 20.5)
        p.quadTo(5, 20.5, 5, 19)
        p.lineTo(5, 5)
        p.quadTo(5, 3.5, 6.5, 3.5)
        p.closeSubpath()
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(13.8, 3.5)
        p2.lineTo(13.8, 8.2)
        p2.lineTo(18.5, 8.2)
        painter.drawPath(p2)

    elif name == "image":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.4, 2.4)
        painter.drawEllipse(QPointF(8.6, 9.2), 1.45, 1.45)
        p = QPainterPath()
        p.moveTo(4.5, 17.2)
        p.lineTo(9.8, 12.2)
        p.lineTo(13.2, 15.2)
        p.lineTo(15.8, 12.8)
        p.lineTo(19.5, 17.2)
        painter.drawPath(p)

    elif name == "table":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.2, 2.2)
        painter.drawLine(QPointF(3.5, 9.5), QPointF(20.5, 9.5))
        painter.drawLine(QPointF(3.5, 14.5), QPointF(20.5, 14.5))
        painter.drawLine(QPointF(9.5, 4.5), QPointF(9.5, 19.5))

    elif name == "file-chart":
        p = QPainterPath()
        p.moveTo(6.5, 3.5)
        p.lineTo(14, 3.5)
        p.lineTo(18.5, 8)
        p.lineTo(18.5, 19)
        p.quadTo(18.5, 20.5, 17, 20.5)
        p.lineTo(6.5, 20.5)
        p.quadTo(5, 20.5, 5, 19)
        p.lineTo(5, 5)
        p.quadTo(5, 3.5, 6.5, 3.5)
        p.closeSubpath()
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(13.8, 3.5)
        p2.lineTo(13.8, 8.2)
        p2.lineTo(18.5, 8.2)
        painter.drawPath(p2)
        painter.drawLine(QPointF(8.6, 17.2), QPointF(8.6, 14.0))
        painter.drawLine(QPointF(12.0, 17.2), QPointF(12.0, 11.6))
        painter.drawLine(QPointF(15.4, 17.2), QPointF(15.4, 13.0))

    elif name == "folder":
        p = QPainterPath()
        p.moveTo(3, 7)
        p.quadTo(3, 5, 5, 5)
        p.lineTo(9.5, 5)
        p.lineTo(11.5, 7.5)
        p.lineTo(19, 7.5)
        p.quadTo(21, 7.5, 21, 9.5)
        p.lineTo(21, 17.5)
        p.quadTo(21, 19.5, 19, 19.5)
        p.lineTo(5, 19.5)
        p.quadTo(3, 19.5, 3, 17.5)
        p.closeSubpath()
        painter.drawPath(p)

    elif name == "maximize":
        # 对角向外展开箭头（最大化画布）
        p1 = QPainterPath()
        p1.moveTo(14.5, 4.5)
        p1.lineTo(19.5, 4.5)
        p1.lineTo(19.5, 9.5)
        painter.drawPath(p1)
        painter.drawLine(QPointF(19.2, 4.8), QPointF(13.8, 10.2))
        p2 = QPainterPath()
        p2.moveTo(9.5, 19.5)
        p2.lineTo(4.5, 19.5)
        p2.lineTo(4.5, 14.5)
        painter.drawPath(p2)
        painter.drawLine(QPointF(4.8, 19.2), QPointF(10.2, 13.8))

    elif name == "minimize":
        # 对角向内收拢箭头（还原两侧栏）
        p1 = QPainterPath()
        p1.moveTo(19.0, 10.0)
        p1.lineTo(14.0, 10.0)
        p1.lineTo(14.0, 5.0)
        painter.drawPath(p1)
        painter.drawLine(QPointF(14.3, 9.7), QPointF(19.5, 4.5))
        p2 = QPainterPath()
        p2.moveTo(5.0, 14.0)
        p2.lineTo(10.0, 14.0)
        p2.lineTo(10.0, 19.0)
        painter.drawPath(p2)
        painter.drawLine(QPointF(9.7, 14.3), QPointF(4.5, 19.5))

    elif name in ("gear", "settings"):
        painter.drawEllipse(QPointF(12, 12), 3.1, 3.1)
        painter.drawEllipse(QPointF(12, 12), 6.5, 6.5)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = 12.0 + math.cos(rad) * 6.8
            y1 = 12.0 + math.sin(rad) * 6.8
            x2 = 12.0 + math.cos(rad) * 9.8
            y2 = 12.0 + math.sin(rad) * 9.8
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    elif name == "pin":
        # 斜置空心图钉（未固定态）
        painter.save()
        painter.translate(12.0, 12.0)
        painter.rotate(38.0)
        painter.translate(-12.0, -12.0)
        p = QPainterPath()
        p.moveTo(8.5, 4.0)
        p.lineTo(15.5, 4.0)
        p.lineTo(14.5, 10.5)
        p.lineTo(17.2, 13.2)
        p.lineTo(6.8, 13.2)
        p.lineTo(9.5, 10.5)
        p.closeSubpath()
        painter.drawPath(p)
        painter.drawLine(QPointF(12.0, 13.2), QPointF(12.0, 20.5))
        painter.restore()

    elif name == "pin-filled":
        # 竖直实心图钉（已固定态）
        p = QPainterPath()
        p.moveTo(8.2, 3.8)
        p.lineTo(15.8, 3.8)
        p.lineTo(14.8, 10.5)
        p.lineTo(17.6, 13.4)
        p.lineTo(6.4, 13.4)
        p.lineTo(9.2, 10.5)
        p.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(p)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(12.0, 13.4), QPointF(12.0, 20.8))

    elif name == "link":
        p1 = QPainterPath()
        p1.moveTo(10.0, 13.5)
        p1.cubicTo(11.8, 15.3, 14.7, 15.3, 16.5, 13.5)
        p1.lineTo(19.0, 11.0)
        p1.cubicTo(20.6, 9.4, 20.6, 6.8, 19.0, 5.2)
        p1.cubicTo(17.4, 3.6, 14.8, 3.6, 13.2, 5.2)
        p1.lineTo(11.6, 6.8)
        painter.drawPath(p1)
        p2 = QPainterPath()
        p2.moveTo(14.0, 10.5)
        p2.cubicTo(12.2, 8.7, 9.3, 8.7, 7.5, 10.5)
        p2.lineTo(5.0, 13.0)
        p2.cubicTo(3.4, 14.6, 3.4, 17.2, 5.0, 18.8)
        p2.cubicTo(6.6, 20.4, 9.2, 20.4, 10.8, 18.8)
        p2.lineTo(12.4, 17.2)
        painter.drawPath(p2)

    elif name == "refresh":
        painter.drawArc(QRectF(4.5, 4.5, 15.0, 15.0), 35 * 16, 295 * 16)
        p = QPainterPath()
        p.moveTo(19.5, 4.0)
        p.lineTo(19.5, 9.0)
        p.lineTo(14.5, 9.0)
        painter.drawPath(p)

    elif name == "drawer":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17.0, 15.0), 2.5, 2.5)
        painter.drawLine(QPointF(9.5, 4.5), QPointF(9.5, 19.5))

    elif name == "export-up":
        painter.drawLine(QPointF(12.0, 4.0), QPointF(12.0, 15.0))
        p = QPainterPath()
        p.moveTo(7.5, 8.5)
        p.lineTo(12.0, 4.0)
        p.lineTo(16.5, 8.5)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(4.5, 15.5)
        p2.lineTo(4.5, 18.5)
        p2.quadTo(4.5, 20.0, 6.0, 20.0)
        p2.lineTo(18.0, 20.0)
        p2.quadTo(19.5, 20.0, 19.5, 18.5)
        p2.lineTo(19.5, 15.5)
        painter.drawPath(p2)

    elif name == "bookmark":
        p = QPainterPath()
        p.moveTo(6.5, 4.5)
        p.lineTo(17.5, 4.5)
        p.lineTo(17.5, 20.0)
        p.lineTo(12.0, 16.0)
        p.lineTo(6.5, 20.0)
        p.closeSubpath()
        painter.drawPath(p)

    elif name == "plus":
        painter.drawLine(QPointF(12.0, 5.5), QPointF(12.0, 18.5))
        painter.drawLine(QPointF(5.5, 12.0), QPointF(18.5, 12.0))

    elif name == "ref-line":
        # 水平虚线参考线 + 右端小标记，清晰呼应波形水平参考线
        dash_pen = QPen(painter.pen())
        dash_pen.setStyle(Qt.PenStyle.CustomDashLine)
        dash_pen.setDashPattern([2.4, 2.2])
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(3.5, 12.0), QPointF(16.5, 12.0))
        painter.setPen(pen)
        painter.drawEllipse(QPointF(19.0, 12.0), 1.7, 1.7)
        painter.drawLine(QPointF(3.5, 6.0), QPointF(3.5, 18.0))

    elif name in ("panel-left", "panel-left-filled", "panel-right", "panel-right-filled"):
        # 镜像对称的左右侧栏展开/折叠图标（空心=已收起，半透明实心侧条=已展开）
        is_left = name.startswith("panel-left")
        filled = name.endswith("-filled")
        outer = QRectF(3.2, 4.2, 17.6, 15.6)
        div_x = 9.2 if is_left else 14.8
        if filled:
            fill_c = QColor(color)
            fill_c.setAlpha(68)
            painter.save()
            clip_p = QPainterPath()
            clip_p.addRoundedRect(outer, 2.6, 2.6)
            painter.setClipPath(clip_p)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill_c)
            if is_left:
                painter.drawRect(QRectF(outer.left(), outer.top(), div_x - outer.left(), outer.height()))
            else:
                painter.drawRect(QRectF(div_x, outer.top(), outer.right() - div_x, outer.height()))
            painter.restore()
        painter.drawRoundedRect(outer, 2.6, 2.6)
        painter.drawLine(QPointF(div_x, outer.top() + 0.4), QPointF(div_x, outer.bottom() - 0.4))
        # 侧栏内两条精致微缩行线，增强面板识别度且左右完全镜像
        lx1, lx2 = (5.3, 7.3) if is_left else (16.7, 18.7)
        painter.drawLine(QPointF(lx1, 9.2), QPointF(lx2, 9.2))
        painter.drawLine(QPointF(lx1, 13.0), QPointF(lx2, 13.0))

    elif name == "popout":
        # 弹出独立浮窗图标（窗口框 + 右上角外逸箭头）
        p = QPainterPath()
        p.moveTo(13.2, 4.8)
        p.lineTo(6.4, 4.8)
        p.quadTo(4.5, 4.8, 4.5, 6.7)
        p.lineTo(4.5, 17.6)
        p.quadTo(4.5, 19.5, 6.4, 19.5)
        p.lineTo(17.3, 19.5)
        p.quadTo(19.2, 19.5, 19.2, 17.6)
        p.lineTo(19.2, 10.8)
        painter.drawPath(p)
        painter.drawLine(QPointF(11.6, 12.4), QPointF(19.5, 4.5))
        arr = QPainterPath()
        arr.moveTo(14.6, 4.5)
        arr.lineTo(19.5, 4.5)
        arr.lineTo(19.5, 9.4)
        painter.drawPath(arr)

    painter.restore()


def _render_pixmap(name: str, color_hex: str, size: int = 16, dpr: float = 2.0) -> QPixmap:
    px = int(round(size * dpr))
    pixmap_obj = QPixmap(px, px)
    pixmap_obj.setDevicePixelRatio(dpr)
    pixmap_obj.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap_obj)
    _draw_glyph(painter, name, QColor(color_hex), float(size))
    painter.end()
    return pixmap_obj


@lru_cache(maxsize=512)
def _cached_icon(name: str, mode: str, size: int, primary: bool,
                 color: str | None) -> QIcon:
    pal = theme_tokens.palette_for(mode)
    qicon = QIcon()
    if color is not None:
        normal, active, disabled = color, color, pal.icon_disabled
    elif primary:
        normal, active, disabled = (
            pal.icon_on_primary, pal.icon_on_primary, pal.icon_on_primary_disabled)
    else:
        normal, active, disabled = pal.icon_normal, pal.icon_active, pal.icon_disabled

    qicon.addPixmap(_render_pixmap(name, normal, size), QIcon.Mode.Normal, QIcon.State.Off)
    qicon.addPixmap(_render_pixmap(name, active, size), QIcon.Mode.Active, QIcon.State.Off)
    qicon.addPixmap(_render_pixmap(name, active, size), QIcon.Mode.Selected, QIcon.State.Off)
    qicon.addPixmap(_render_pixmap(name, disabled, size), QIcon.Mode.Disabled, QIcon.State.Off)
    return qicon


def icon(name: str, *, size: int = 16, primary: bool = False,
         color: str | None = None, mode: str | None = None) -> QIcon:
    """返回适配当前主题（Dark/Light）的 HiDPI 三态矢量 QIcon。"""
    active_mode = mode or theme_tokens.get_mode()
    return _cached_icon(name, active_mode, int(size), bool(primary), color)


def pixmap(name: str, *, size: int = 24, color: str | None = None,
           mode: str | None = None) -> QPixmap:
    """渲染单张 HiDPI 矢量 QPixmap（用于空态插图、品牌徽章等）。"""
    pal = theme_tokens.palette_for(mode)
    return _render_pixmap(name, color or pal.icon_normal, int(size))


def ensure_ui_indicator_assets(out_dir: Path, mode: str | None = None) -> Path:
    """为 Dark / Light 双主题生成 QSS 所需的 @2x 控件指示器 PNG。

    * ``mode is None`` 时同时生成 ``out_dir/dark`` 与 ``out_dir/light``，返回 ``out_dir``；
    * 指定 ``mode`` 时生成对应子目录并返回该目录路径。
    """
    modes = (mode,) if mode in theme_tokens.VALID_MODES else theme_tokens.VALID_MODES
    target_dir = out_dir
    for m in modes:
        pal = theme_tokens.palette_for(m)
        sub = out_dir / m
        sub.mkdir(parents=True, exist_ok=True)
        target_dir = sub

        def _save(filename: str, draw_fn, size: int = 32, folder: Path = sub) -> None:
            pm = QPixmap(size, size)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            draw_fn(p, float(size))
            p.end()
            pm.save(str(folder / filename), "PNG")

        def _draw_check(p: QPainter, s: float, c: str) -> None:
            pen = QPen(QColor(c), s * 0.14)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(s * 0.22, s * 0.52)
            path.lineTo(s * 0.43, s * 0.72)
            path.lineTo(s * 0.78, s * 0.30)
            p.drawPath(path)

        def _draw_dash(p: QPainter, s: float, c: str) -> None:
            pen = QPen(QColor(c), s * 0.14)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(s * 0.25, s * 0.50), QPointF(s * 0.75, s * 0.50))

        def _draw_chevron_down(p: QPainter, s: float, c: str) -> None:
            pen = QPen(QColor(c), s * 0.11)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(s * 0.24, s * 0.36)
            path.lineTo(s * 0.50, s * 0.64)
            path.lineTo(s * 0.76, s * 0.36)
            p.drawPath(path)

        def _draw_chevron_up(p: QPainter, s: float, c: str) -> None:
            pen = QPen(QColor(c), s * 0.11)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(s * 0.24, s * 0.64)
            path.lineTo(s * 0.50, s * 0.36)
            path.lineTo(s * 0.76, s * 0.64)
            p.drawPath(path)

        def _draw_chevron_right(p: QPainter, s: float, c: str) -> None:
            pen = QPen(QColor(c), s * 0.11)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(s * 0.38, s * 0.24)
            path.lineTo(s * 0.66, s * 0.50)
            path.lineTo(s * 0.38, s * 0.76)
            p.drawPath(path)

        _save("check.png", lambda p, s, c=pal.chk_mark: _draw_check(p, s, c))
        _save("check-disabled.png", lambda p, s, c=pal.icon_disabled: _draw_check(p, s, c))
        _save("indeterminate.png", lambda p, s, c=pal.chk_partial_bar: _draw_dash(p, s, c))
        _save("indeterminate-disabled.png", lambda p, s, c=pal.icon_disabled: _draw_dash(p, s, c))
        _save("chevron-down.png", lambda p, s, c=pal.text_secondary: _draw_chevron_down(p, s, c))
        _save("chevron-down-hover.png", lambda p, s, c=pal.text_primary: _draw_chevron_down(p, s, c))
        _save("chevron-down-disabled.png", lambda p, s, c=pal.icon_disabled: _draw_chevron_down(p, s, c))
        _save("chevron-down-warn.png", lambda p, s, c=pal.warning: _draw_chevron_down(p, s, c))
        _save("chevron-up.png", lambda p, s, c=pal.text_secondary: _draw_chevron_up(p, s, c))
        _save("chevron-up-hover.png", lambda p, s, c=pal.text_primary: _draw_chevron_up(p, s, c))
        _save("chevron-up-disabled.png", lambda p, s, c=pal.icon_disabled: _draw_chevron_up(p, s, c))
        _save("branch-closed.png", lambda p, s, c=pal.text_muted: _draw_chevron_right(p, s, c))
        _save("branch-open.png", lambda p, s, c=pal.text_secondary: _draw_chevron_down(p, s, c))
    return target_dir if mode in theme_tokens.VALID_MODES else out_dir
