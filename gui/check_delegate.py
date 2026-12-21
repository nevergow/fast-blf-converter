#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三态复选框 + 预览色点/显隐眼 + 转换元数据列自绘 delegate（支持双主题实时切换）。

功能职责：
* 默认模式（``show_eye=False, show_meta=False``）：仅绘制三态复选框（未选 / 部分选 / 全选），
  与 ``--dump-check-states`` 100% 兼容；
* 预览模式（``show_eye=True``，Option A 分离）：
  - 勾选框代表「是否参与导出/会话」，右侧眼睛图标代表「是否在波形画布显示」；
  - 已勾选信号若带 ``PLOT_COLOR_ROLE`` 色值，在勾选框与文字之间绘制 8×8 圆角色点
    （曲线隐藏时色点降为 28% 透明度，文字微暗为 ``text_muted``）；
  - 已勾选信号右侧绘制矢量 ``eye``（悬停清亮/常态柔和）或 ``eye-off``（常态清晰可见）；
* 转换模式（``show_meta=True``）：
  - 若节点携带 ``RIGHT_META_ROLE``（如 ``0x100 · 10.0 ms``）或 ``RIGHT_FRAMES_ROLE``
    （如 ``2,000``），在行右侧对齐绘制等宽次级元信息列，并在主标签省略时自动避让。
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore

#: 导出给主窗口 / 信号树使用的自定义 ItemDataRole。
PLOT_COLOR_ROLE = Qt.ItemDataRole.UserRole + 20   # str | None：曲线色值（#RRGGBB）
PLOT_VIS_ROLE = Qt.ItemDataRole.UserRole + 21     # bool | None：True=画布可见, False=隐藏, None=非信号行
RIGHT_META_ROLE = Qt.ItemDataRole.UserRole + 22   # str | None：转换模式右侧元数据（如 "0x100 · 10.0 ms"）
RIGHT_FRAMES_ROLE = Qt.ItemDataRole.UserRole + 23  # str | None：转换模式右侧帧数（如 "2,000"）

#: 勾选框几何：14×14、圆角 3.5px、左侧留 6px、与文字间距 8px。
BOX_SIZE = 14
BOX_RADIUS = 3.5
BOX_LEFT_PAD = 6
BOX_TEXT_GAP = 8
_PEN_WIDTH = 1.5

#: 预览色点几何：8×8 圆角 2.5px。
DOT_SIZE = 8
DOT_RADIUS = 2.5
DOT_GAP = 6

#: 预览右侧眼睛热区与图标尺寸。
EYE_BOX_SIZE = 24
EYE_RIGHT_PAD = 4
EYE_ICON_SIZE = 14

#: 转换模式右侧等宽元数据列宽度（与 ConvertTreeHeader 对齐）。
META_FRAMES_W = 86
META_INFO_W = 132
META_GAP = 8
META_RIGHT_PAD = 10

_MONO_CANDIDATES = ("Consolas", "Cascadia Mono", "Menlo", "Monaco", "Courier New")
_MONO_FAMILY_CACHE: str | None = None
_MONO_CHECKED: bool = False


def _meta_mono_font(base: QFont) -> QFont:
    global _MONO_FAMILY_CACHE, _MONO_CHECKED
    if not _MONO_CHECKED:
        _MONO_CHECKED = True
        available = set(QFontDatabase.families())
        _MONO_FAMILY_CACHE = next((f for f in _MONO_CANDIDATES if f in available), None)
    if _MONO_FAMILY_CACHE:
        font = QFont(_MONO_FAMILY_CACHE)
    else:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    pt = base.pointSizeF()
    if pt > 0:
        font.setPointSizeF(max(8.5, pt - 0.8))
    elif base.pixelSize() > 0:
        font.setPixelSize(max(10, base.pixelSize() - 1))
    else:
        font.setPixelSize(11)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


class CheckStateDelegate(QStyledItemDelegate):
    """自绘三态复选框、预览色点/显隐眼以及转换模式右侧元信息列。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._show_eye: bool = False
        self._show_meta: bool = False

    @property
    def show_eye(self) -> bool:
        return self._show_eye

    def set_show_eye(self, enabled: bool) -> None:
        self._show_eye = bool(enabled)

    @property
    def show_meta(self) -> bool:
        return self._show_meta

    def set_show_meta(self, enabled: bool) -> None:
        self._show_meta = bool(enabled)

    @staticmethod
    def applies(index: QModelIndex) -> bool:
        """仅第 0 列且用户可勾选的项启用自绘勾选框。"""
        if index is None or not index.isValid() or index.column() != 0:
            return False
        if not (index.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        return index.data(Qt.ItemDataRole.CheckStateRole) is not None

    @staticmethod
    def eye_rect(opt_rect: QRect) -> QRect:
        """返回右侧 24×24 眼睛图标点击热区（right - 28 .. right - 4），供视图命中测试。"""
        top = opt_rect.top() + (opt_rect.height() - EYE_BOX_SIZE) // 2
        left = opt_rect.right() - EYE_RIGHT_PAD - EYE_BOX_SIZE + 1
        return QRect(left, top, EYE_BOX_SIZE, EYE_BOX_SIZE)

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
        # 仅调用一次 CE_ItemViewItem 绘制完整行背景 / hover / 选中高亮（避免二次绘制叠色）
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        raw_state = index.data(Qt.ItemDataRole.CheckStateRole)
        check_state = Qt.CheckState(int(raw_state))
        is_checked = check_state == Qt.CheckState.Checked

        raw_color = index.data(PLOT_COLOR_ROLE)
        color_hex = (
            raw_color.strip()
            if isinstance(raw_color, str) and raw_color.strip() and QColor(raw_color.strip()).isValid()
            else None
        )
        vis = index.data(PLOT_VIS_ROLE)  # True / False / None

        has_dot = bool(self._show_eye and is_checked and color_hex is not None)
        has_eye = bool(self._show_eye and is_checked and vis is not None)
        hidden_from_plot = bool(self._show_eye and is_checked and vis is False)

        meta_text = str(index.data(RIGHT_META_ROLE) or "") if self._show_meta else ""
        frames_text = str(index.data(RIGHT_FRAMES_ROLE) or "") if self._show_meta else ""

        # 右侧预留宽度：眼睛优先；其次转换模式元数据列（按可用宽优雅降级）
        right_reserve = 0
        draw_meta_info = False
        draw_meta_frames = False
        if has_eye:
            right_reserve = EYE_BOX_SIZE + EYE_RIGHT_PAD + 4
        elif self._show_meta and (meta_text or frames_text):
            avail = opt.rect.width()
            if avail >= 320 and meta_text and frames_text:
                draw_meta_info = True
                draw_meta_frames = True
                right_reserve = META_INFO_W + META_GAP + META_FRAMES_W + META_RIGHT_PAD + 8
            elif avail >= 210 and frames_text:
                draw_meta_frames = True
                right_reserve = META_FRAMES_W + META_RIGHT_PAD + 8
            elif avail >= 240 and meta_text:
                draw_meta_info = True
                right_reserve = META_INFO_W + META_RIGHT_PAD + 8

        self._draw_box(painter, opt, check_state)

        if has_dot and color_hex is not None:
            self._draw_color_dot(painter, opt, color_hex, dimmed=hidden_from_plot)

        if text:
            self._draw_text(
                style, painter, opt, text,
                has_dot=has_dot,
                right_reserve=right_reserve,
                dimmed=hidden_from_plot,
            )

        if has_eye:
            self._draw_eye(painter, opt, visible=bool(vis))
        elif draw_meta_info or draw_meta_frames:
            self._draw_meta(
                painter, opt,
                meta_text=meta_text if draw_meta_info else "",
                frames_text=frames_text if draw_meta_frames else "",
            )

    @staticmethod
    def _text_rect(opt: QStyleOptionViewItem, *, has_dot: bool = False,
                   right_reserve: int = 0) -> QRect:
        r = opt.rect
        if has_dot:
            shift = BOX_LEFT_PAD + BOX_SIZE + DOT_GAP + DOT_SIZE + DOT_GAP
        else:
            shift = BOX_LEFT_PAD + BOX_SIZE + BOX_TEXT_GAP
        width = max(0, r.width() - shift - max(0, right_reserve))
        return QRect(r.left() + shift, r.top(), width, r.height())

    @classmethod
    def _draw_text(
        cls,
        style,
        painter: QPainter,
        opt: QStyleOptionViewItem,
        text: str,
        *,
        has_dot: bool = False,
        right_reserve: int = 0,
        dimmed: bool = False,
    ) -> None:
        text_rect = cls._text_rect(opt, has_dot=has_dot, right_reserve=right_reserve)
        if text_rect.width() <= 0:
            return
        painter.save()
        painter.setFont(opt.font)
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        elided = opt.fontMetrics.elidedText(text, opt.textElideMode, text_rect.width())
        align = int(opt.displayAlignment or (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter))
        palette = opt.palette
        if dimmed:
            muted = QColor(theme_tokens.current().text_muted)
            palette = QPalette(opt.palette)
            palette.setColor(QPalette.ColorRole.Text, muted)
            palette.setColor(QPalette.ColorRole.HighlightedText, muted)
        role = (palette.ColorRole.HighlightedText if selected
                else palette.ColorRole.Text)
        style.drawItemText(painter, text_rect, align, palette, enabled, elided, role)
        painter.restore()

    @staticmethod
    def _draw_color_dot(painter: QPainter, opt: QStyleOptionViewItem,
                        color_hex: str, *, dimmed: bool = False) -> None:
        left = opt.rect.left() + BOX_LEFT_PAD + BOX_SIZE + DOT_GAP
        top = opt.rect.top() + (opt.rect.height() - DOT_SIZE) / 2.0
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if dimmed:
            painter.setOpacity(0.28)
        elif not (opt.state & QStyle.StateFlag.State_Enabled):
            painter.setOpacity(0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color_hex))
        painter.drawRoundedRect(QRectF(left, top, DOT_SIZE, DOT_SIZE), DOT_RADIUS, DOT_RADIUS)
        painter.restore()

    @classmethod
    def _draw_eye(cls, painter: QPainter, opt: QStyleOptionViewItem, *, visible: bool) -> None:
        pal = theme_tokens.current()
        er = cls.eye_rect(opt.rect)
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        if visible:
            icon_name = "eye"
            color = pal.text_primary if hovered else pal.text_muted
            opacity = 0.92 if hovered else 0.44
        else:
            icon_name = "eye-off"
            color = pal.text_secondary if hovered else pal.text_muted
            opacity = 0.95
        pm = ui_icons.pixmap(icon_name, size=EYE_ICON_SIZE, color=color)
        px = er.left() + (er.width() - EYE_ICON_SIZE) / 2.0
        py = er.top() + (er.height() - EYE_ICON_SIZE) / 2.0
        painter.save()
        if hovered:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            pill = QColor(pal.hover)
            pill.setAlpha(180)
            painter.setBrush(pill)
            painter.drawRoundedRect(QRectF(er).adjusted(1.0, 1.0, -1.0, -1.0), 4.0, 4.0)
        painter.setOpacity(opacity)
        painter.drawPixmap(QPointF(px, py), pm)
        painter.restore()

    @staticmethod
    def _draw_meta(painter: QPainter, opt: QStyleOptionViewItem, *,
                   meta_text: str, frames_text: str) -> None:
        pal = theme_tokens.current()
        r = opt.rect
        right_edge = r.right() - META_RIGHT_PAD
        painter.save()
        painter.setFont(_meta_mono_font(opt.font))
        painter.setPen(QColor(pal.text_muted))
        align = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if frames_text:
            f_rect = QRect(right_edge - META_FRAMES_W, r.top(), META_FRAMES_W, r.height())
            painter.drawText(f_rect, align, frames_text)
            right_edge -= META_FRAMES_W + META_GAP
        if meta_text:
            m_rect = QRect(right_edge - META_INFO_W, r.top(), META_INFO_W, r.height())
            painter.drawText(m_rect, align, meta_text)
        painter.restore()

    def _draw_box(self, painter: QPainter, opt: QStyleOptionViewItem,
                  state: Qt.CheckState) -> None:
        pal = theme_tokens.current()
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


__all__ = [
    "BOX_LEFT_PAD",
    "BOX_RADIUS",
    "BOX_SIZE",
    "BOX_TEXT_GAP",
    "CheckStateDelegate",
    "PLOT_COLOR_ROLE",
    "PLOT_VIS_ROLE",
    "RIGHT_FRAMES_ROLE",
    "RIGHT_META_ROLE",
]
