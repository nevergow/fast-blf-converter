#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三态复选框自绘 delegate（支持 Carbon Dark / Ceramic Light 实时切换）。

用 QPainter 自绘：未选 = 空框，部分选 = 朱砂框 + 横条，全选 = 实心朱砂 + 白勾。
颜色实时取自 :mod:`gui.theme_tokens`，切换深浅主题时无需重建 delegate。
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget,
)

try:
    import theme_tokens  # type: ignore
except ImportError:
    from gui import theme_tokens  # type: ignore

#: 勾选框几何：14×14、圆角 3.5px、左侧留 6px、与文字间距 8px。
BOX_SIZE = 14
BOX_RADIUS = 3.5
BOX_LEFT_PAD = 6
BOX_TEXT_GAP = 8
_PEN_WIDTH = 1.5


class CheckStateDelegate(QStyledItemDelegate):
    """自绘三态复选框；行背景 / 文字 / 选中高亮仍由基类按 QSS 绘制。"""

    @staticmethod
    def applies(index: QModelIndex) -> bool:
        """仅第 0 列且用户可勾选的项启用自绘勾选框。"""
        if index is None or not index.isValid() or index.column() != 0:
            return False
        if not (index.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        return index.data(Qt.ItemDataRole.CheckStateRole) is not None

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return super().sizeHint(option, index)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,  # noqa: N802
              index: QModelIndex) -> None:
        if not self.applies(index):
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget: QWidget | None = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        text = opt.text
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        # 仅调用一次 CE_ItemViewItem 绘制完整行背景 / hover / 选中高亮（避免二次绘制叠色与性能浪费）
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        if text:
            self._draw_text(style, painter, opt, text)
        self._draw_box(painter, opt, index)

    @staticmethod
    def _text_rect(opt: QStyleOptionViewItem) -> QRect:
        r = opt.rect
        shift = BOX_LEFT_PAD + BOX_SIZE + BOX_TEXT_GAP
        return QRect(r.left() + shift, r.top(), max(0, r.width() - shift), r.height())

    @classmethod
    def _draw_text(cls, style, painter: QPainter, opt: QStyleOptionViewItem, text: str) -> None:
        text_rect = cls._text_rect(opt)
        if text_rect.width() <= 0:
            return
        painter.save()
        painter.setFont(opt.font)
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        elided = opt.fontMetrics.elidedText(text, opt.textElideMode, text_rect.width())
        align = int(opt.displayAlignment or (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter))
        role = (opt.palette.ColorRole.HighlightedText if selected
                else opt.palette.ColorRole.Text)
        style.drawItemText(painter, text_rect, align, opt.palette, enabled, elided, role)
        painter.restore()

    def _draw_box(self, painter: QPainter, opt: QStyleOptionViewItem,
                  index: QModelIndex) -> None:
        pal = theme_tokens.current()
        state = Qt.CheckState(int(index.data(Qt.ItemDataRole.CheckStateRole)))
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        top = opt.rect.top() + (opt.rect.height() - BOX_SIZE) // 2
        box = QRect(opt.rect.left() + BOX_LEFT_PAD, top, BOX_SIZE, BOX_SIZE)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not enabled:
            painter.setOpacity(0.48)
        if state == Qt.CheckState.Checked:
            self._paint_checked(painter, box, hovered, pal)
        elif state == Qt.CheckState.PartiallyChecked:
            self._paint_partial(painter, box, hovered, pal)
        else:
            border = QColor(pal.chk_border_hover if hovered else pal.chk_border_unchecked)
            self._frame(painter, box, border, QColor(pal.chk_bg_unchecked))
        painter.restore()

    @staticmethod
    def _frame(painter: QPainter, box: QRect, border: QColor, fill: QColor) -> None:
        painter.setPen(QPen(border, _PEN_WIDTH))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(box).adjusted(0.75, 0.75, -0.75, -0.75),
                                BOX_RADIUS, BOX_RADIUS)

    @classmethod
    def _paint_partial(cls, painter: QPainter, box: QRect, hovered: bool, pal) -> None:
        border = QColor(pal.accent_hover if hovered else pal.accent)
        cls._frame(painter, box, border, QColor(pal.chk_bg_partial))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.chk_partial_bar))
        cx, cy = box.center().x(), box.center().y()
        painter.drawRoundedRect(QRect(cx - 4, cy - 1, 8, 2), 1.0, 1.0)

    @staticmethod
    def _paint_checked(painter: QPainter, box: QRect, hovered: bool, pal) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.accent_hover if hovered else pal.accent))
        painter.drawRoundedRect(QRectF(box).adjusted(0.75, 0.75, -0.75, -0.75),
                                BOX_RADIUS, BOX_RADIUS)
        pen = QPen(QColor(pal.chk_mark), 1.9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(box.left() + 3.2, box.center().y() + 0.4)
        path.lineTo(box.center().x() - 0.6, box.bottom() - 3.2)
        path.lineTo(box.right() - 2.6, box.top() + 3.2)
        painter.drawPath(path)
