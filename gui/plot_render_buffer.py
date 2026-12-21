"""Bounded offscreen backing for the static waveform layer."""
from __future__ import annotations

import math

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap


def can_buffer(rect: QRectF, dpr: float) -> bool:
    width, height = rect.width(), rect.height()
    return (16 <= width <= 4096 and 16 <= height <= 2400
            and width * height * dpr * dpr <= 16_000_000)


def render_buffer(rect: QRectF, dpr: float, background: QColor, draw) -> QPixmap:
    """Render in canvas coordinates into a viewport-sized physical pixmap."""
    pixmap = QPixmap(math.ceil(rect.width() * dpr), math.ceil(rect.height() * dpr))
    if pixmap.isNull():
        return pixmap
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(background)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.translate(-rect.left(), -rect.top())
        draw(painter)
    finally:
        painter.end()
    return pixmap


def draw_envelope(painter: QPainter, path: QPainterPath) -> None:
    """Batch opaque solid envelope segments through Qt's direct line rasterizer.

    Dense zigzag paths are expensive to stroke as one joined outline. Their
    independent straight segments have the same endpoints and clip boundaries.
    Keep the original joined path for dashed or translucent strokes, where dash
    phase or overlapping alpha at a join affects the result.
    """
    pen = painter.pen()
    if pen.style() != Qt.PenStyle.SolidLine or pen.color().alpha() != 255:
        painter.drawPath(path)
        return
    lines = []
    previous = None
    for index in range(path.elementCount()):
        element = path.elementAt(index)
        point = QPointF(element.x, element.y)
        if element.isLineTo() and previous is not None:
            lines.append(QLineF(previous, point))
        elif not element.isMoveTo():
            painter.drawPath(path)
            return
        previous = point
    if lines:
        painter.drawLines(lines)
