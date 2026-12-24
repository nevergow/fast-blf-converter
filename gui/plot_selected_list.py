#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已选信号栏高性能列表委托与拖曳排序列表（``gui/plot_selected_list.py``）。

包含 ``_SEL_*_ROLE`` 数据角色常量、:class:`_SelectedSignalDelegate` 与 :class:`_SelectedSignalList`。
所有交互均通过 Qt Signal 发出，不直接操作主窗口或画布私有状态。
"""

from __future__ import annotations

import json

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_loader  # type: ignore
    import theme_tokens  # type: ignore
    from plot_format import (  # type: ignore
        SIGNAL_DRAG_MIME,
        _scaled_font,
    )
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_loader  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_format import (  # type: ignore
        SIGNAL_DRAG_MIME,
        _scaled_font,
    )

_SEL_KEY_ROLE = Qt.ItemDataRole.UserRole + 1
_SEL_NAME_ROLE = Qt.ItemDataRole.UserRole + 2
_SEL_UNIT_ROLE = Qt.ItemDataRole.UserRole + 3
_SEL_CTX_ROLE = Qt.ItemDataRole.UserRole + 4
_SEL_COLOR_ROLE = Qt.ItemDataRole.UserRole + 5
_SEL_VIS_ROLE = Qt.ItemDataRole.UserRole + 6
_SEL_PENDING_ROLE = Qt.ItemDataRole.UserRole + 7
_SEL_VAL_ROLE = Qt.ItemDataRole.UserRole + 8
_SEL_BASE_TIP_ROLE = Qt.ItemDataRole.UserRole + 9
_SEL_LINE_STYLE_ROLE = Qt.ItemDataRole.UserRole + 10
_SEL_LOADING_ROLE = Qt.ItemDataRole.UserRole + 11
_SEL_GROUP_ROLE = Qt.ItemDataRole.UserRole + 12
_SEL_GROUP_COLOR_ROLE = Qt.ItemDataRole.UserRole + 13
_SEL_COMPUTED_ROLE = Qt.ItemDataRole.UserRole + 14
_SEL_MISSING_REASON_ROLE = Qt.ItemDataRole.UserRole + 15
# Common Axis 图例分组栏（父节点）专用角色：这些角色只出现在分组标题行上。
_SEL_GROUP_HEADER_ROLE = Qt.ItemDataRole.UserRole + 16
_SEL_GROUP_COUNT_ROLE = Qt.ItemDataRole.UserRole + 17
_SEL_GROUP_COLLAPSED_ROLE = Qt.ItemDataRole.UserRole + 18


class _SelectedSignalDelegate(QStyledItemDelegate):
    """高性能自绘委托：颜色+线型徽标 + 紧凑信号名 + 右侧等宽 Y 值（含可选单位） + ⚙/× 热区。"""

    ROW_H = 31
    HEADER_H = 28
    CHK_X = 6
    CHK_SIZE = 14
    DOT_X = 25
    DOT_W = 20
    DOT_H = 14
    GEAR_SIZE = 22
    RM_SIZE = 22
    RM_RIGHT_PAD = 4

    @classmethod
    def check_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.CHK_SIZE) // 2
        return QRect(rect.left() + cls.CHK_X, top, cls.CHK_SIZE, cls.CHK_SIZE)

    @classmethod
    def dot_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.DOT_H) // 2
        return QRect(rect.left() + cls.DOT_X, top, cls.DOT_W, cls.DOT_H)

    @classmethod
    def remove_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.RM_SIZE) // 2
        left = rect.right() - cls.RM_RIGHT_PAD - cls.RM_SIZE + 1
        return QRect(left, top, cls.RM_SIZE, cls.RM_SIZE)

    @classmethod
    def gear_rect(cls, rect: QRect) -> QRect:
        rr = cls.remove_rect(rect)
        top = rect.top() + (rect.height() - cls.GEAR_SIZE) // 2
        return QRect(rr.left() - cls.GEAR_SIZE - 2, top, cls.GEAR_SIZE, cls.GEAR_SIZE)

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        if str(index.data(_SEL_GROUP_HEADER_ROLE) or "").strip():
            return QSize(180, self.HEADER_H)
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), self.ROW_H)

    def _paint_group_header(
        self, painter: QPainter, opt: QStyleOptionViewItem, index, r: QRect, hovered: bool
    ) -> None:
        """共轴分组栏：折叠箭头 + 组色条 + 组名 + 信号数量徽标。"""
        pal = theme_tokens.current()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.row_hover))
            painter.drawRoundedRect(QRectF(r).adjusted(2, 2, -2, -2), 5.0, 5.0)
        name = str(index.data(_SEL_GROUP_HEADER_ROLE) or "")
        collapsed = bool(index.data(_SEL_GROUP_COLLAPSED_ROLE))
        try:
            count = int(index.data(_SEL_GROUP_COUNT_ROLE) or 0)
        except (TypeError, ValueError):
            count = 0
        col_hex = str(index.data(_SEL_GROUP_COLOR_ROLE) or "").strip()
        left = r.left() + 4
        chev = ui_icons.pixmap(
            "chevron-right" if collapsed else "chevron-down",
            size=13,
            color=pal.text_secondary,
        )
        painter.drawPixmap(QPointF(left, r.top() + (r.height() - 13) * 0.5), chev)
        bar_x = left + 18.0
        bar_col = QColor(col_hex) if (col_hex and QColor(col_hex).isValid()) else QColor(pal.accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_col)
        painter.drawRoundedRect(QRectF(bar_x, r.top() + 6.5, 3.0, r.height() - 13.0), 1.5, 1.5)
        font = _scaled_font(opt.font, -0.5, weight=QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        text_left = int(bar_x + 9)
        badge_text = str(count)
        badge_w = max(24, fm.horizontalAdvance(badge_text) + 14)
        badge_h = 17
        badge_rect = QRectF(
            r.right() - 8 - badge_w, r.top() + (r.height() - badge_h) * 0.5, badge_w, badge_h
        )
        avail = max(0, int(badge_rect.left()) - 6 - text_left)
        if avail > 8:
            painter.setFont(font)
            painter.setPen(QColor(pal.text_primary))
            painter.drawText(
                QRect(text_left, r.top(), avail, r.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                fm.elidedText(name, Qt.TextElideMode.ElideRight, avail),
            )
        painter.setPen(QPen(QColor(pal.accent_soft_border), 0.9))
        painter.setBrush(QColor(pal.accent_soft_bg))
        painter.drawRoundedRect(badge_rect, badge_h * 0.5, badge_h * 0.5)
        painter.setFont(_scaled_font(opt.font, -1.2, weight=QFont.Weight.DemiBold))
        painter.setPen(QColor(pal.accent_soft_text))
        painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter), badge_text)
        painter.restore()

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # noqa: N802
        pal = theme_tokens.current()
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        r = opt.rect
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)

        # 共轴分组栏（父节点）：独立绘制，不响应显隐/样式/移除热区
        if str(index.data(_SEL_GROUP_HEADER_ROLE) or "").strip():
            self._paint_group_header(painter, opt, index, r, hovered)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 行背景
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.row_selected))
            painter.drawRoundedRect(QRectF(r).adjusted(2, 1, -2, -1), 5.0, 5.0)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.row_hover))
            painter.drawRoundedRect(QRectF(r).adjusted(2, 1, -2, -1), 5.0, 5.0)

        visible = bool(index.data(_SEL_VIS_ROLE))
        pending = bool(index.data(_SEL_PENDING_ROLE))
        loading = bool(index.data(_SEL_LOADING_ROLE))
        color_hex = str(index.data(_SEL_COLOR_ROLE) or "").strip()
        line_style = str(index.data(_SEL_LINE_STYLE_ROLE) or "line").strip()
        group_name = str(index.data(_SEL_GROUP_ROLE) or "").strip()
        group_col_hex = str(index.data(_SEL_GROUP_COLOR_ROLE) or "").strip()
        name = str(index.data(_SEL_NAME_ROLE) or index.data(_SEL_KEY_ROLE) or "")
        unit = str(index.data(_SEL_UNIT_ROLE) or "").strip()
        val_text = str(index.data(_SEL_VAL_ROLE) or "").strip()

        view = opt.widget
        show_units = bool(getattr(view, "_show_units", True)) if view is not None else True

        # Common Axis 共轴分组左侧细色条标识
        if group_name:
            bar_col = QColor(group_col_hex) if (group_col_hex and QColor(group_col_hex).isValid()) else QColor(pal.accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bar_col)
            painter.drawRoundedRect(QRectF(r.left() + 1.5, r.top() + 3.0, 2.5, r.height() - 6.0), 1.2, 1.2)

        # 1) 左侧可见性复选框
        cr = self.check_rect(r)
        if visible:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_hover if hovered else pal.accent))
            painter.drawRoundedRect(QRectF(cr).adjusted(0.5, 0.5, -0.5, -0.5), 3.5, 3.5)
            mark_pen = QPen(QColor(pal.chk_mark), 1.8)
            mark_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            mark_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(mark_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            mark = QPainterPath()
            mark.moveTo(cr.left() + 3.0, cr.center().y() + 0.4)
            mark.lineTo(cr.center().x() - 0.6, cr.bottom() - 3.0)
            mark.lineTo(cr.right() - 2.6, cr.top() + 3.0)
            painter.drawPath(mark)
        else:
            painter.setPen(QPen(QColor(pal.chk_border_hover if hovered else pal.chk_border_unchecked), 1.4))
            painter.setBrush(QColor(pal.chk_bg_unchecked))
            painter.drawRoundedRect(QRectF(cr).adjusted(0.75, 0.75, -0.75, -0.75), 3.5, 3.5)

        # 2) 颜色 + 线型图例徽标（折线 / 阶梯 / 散点）
        dr = self.dot_rect(r)
        dot_color = QColor(color_hex) if (color_hex and QColor(color_hex).isValid()) else QColor(pal.border_hover)
        painter.save()
        if not visible:
            painter.setOpacity(0.32)
        badge_bg = QColor(dot_color)
        badge_bg.setAlpha(28 if pal.mode == theme_tokens.LIGHT_MODE else 38)
        painter.setPen(QPen(QColor(pal.border), 0.7))
        painter.setBrush(badge_bg)
        painter.drawRoundedRect(QRectF(dr), 3.0, 3.0)

        x0 = dr.left() + 3.0
        x1 = dr.right() - 2.0
        xm = (x0 + x1) * 0.5
        yt = dr.top() + 3.2
        yb = dr.bottom() - 2.2
        ym = (yt + yb) * 0.5
        if line_style == "scatter":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            for px, py in ((x0 + 1.5, yb - 1.2), (xm, yt + 1.5), (x1 - 1.5, ym + 0.6)):
                painter.drawEllipse(QPointF(px, py), 2.0, 2.0)
        elif line_style == "step":
            spen = QPen(dot_color, 1.8)
            spen.setCapStyle(Qt.PenCapStyle.RoundCap)
            spen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(spen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            sp = QPainterPath()
            sp.moveTo(x0, yb)
            sp.lineTo(x0 + (x1 - x0) * 0.36, yb)
            sp.lineTo(x0 + (x1 - x0) * 0.36, yt)
            sp.lineTo(x0 + (x1 - x0) * 0.72, yt)
            sp.lineTo(x0 + (x1 - x0) * 0.72, ym + 1.0)
            sp.lineTo(x1, ym + 1.0)
            painter.drawPath(sp)
        else:
            lpen = QPen(dot_color, 1.9)
            lpen.setCapStyle(Qt.PenCapStyle.RoundCap)
            lpen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(lpen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            lp = QPainterPath()
            lp.moveTo(x0, yb - 0.5)
            lp.lineTo(x0 + (x1 - x0) * 0.38, yt + 0.5)
            lp.lineTo(x0 + (x1 - x0) * 0.68, yb - 1.0)
            lp.lineTo(x1, yt + 1.5)
            painter.drawPath(lp)
        painter.restore()

        # 3) 右侧 ⚙ 样式按钮 & × 移除按钮（放大至 14px，清晰可点）
        rr = self.remove_rect(r)
        gr = self.gear_rect(r)
        hover_part = getattr(view, "_hover_part", "") if view is not None else ""
        hover_row = getattr(view, "_hover_row", -1) if view is not None else -1
        hover_gear = (hovered and hover_part == "gear" and hover_row == index.row())
        hover_rm = (hovered and hover_part == "remove" and hover_row == index.row())

        if hover_gear:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(QRectF(gr), 4.0, 4.0)
        gear_col = pal.accent if hover_gear else (pal.text_primary if (hovered or selected) else pal.text_secondary)
        gear_pm = ui_icons.pixmap("gear", size=14, color=gear_col)
        painter.save()
        painter.setOpacity(1.0 if (hovered or selected) else 0.62)
        painter.drawPixmap(
            QPointF(gr.left() + (gr.width() - 14) * 0.5, gr.top() + (gr.height() - 14) * 0.5),
            gear_pm,
        )
        painter.restore()

        if hover_rm:
            painter.setPen(Qt.PenStyle.NoPen)
            err_bg = QColor(pal.error)
            err_bg.setAlpha(36)
            painter.setBrush(err_bg)
            painter.drawRoundedRect(QRectF(rr), 4.0, 4.0)
        rm_color = pal.error if hover_rm else (pal.text_primary if hovered else pal.text_secondary)
        pm = ui_icons.pixmap("x", size=14, color=rm_color)
        painter.save()
        painter.setOpacity(1.0 if hovered else 0.62)
        painter.drawPixmap(
            QPointF(rr.left() + (rr.width() - 14) * 0.5, rr.top() + (rr.height() - 14) * 0.5),
            pm,
        )
        painter.restore()

        # 4) 紧凑两列布局：左列信号名（可选共轴组标），右列等宽 Y 值 + 单位（或加载中/待加载标签）
        text_left = dr.right() + 7
        text_right = gr.left() - 4
        avail_w = max(0, text_right - text_left)
        if avail_w > 12:
            if loading or pending:
                tag_font = _scaled_font(opt.font, -2.5, weight=QFont.Weight.DemiBold)
                tag_fm = QFontMetrics(tag_font)
                tag_text = "加载中…" if loading else "待加载"
                tag_w = tag_fm.horizontalAdvance(tag_text) + 10
                if avail_w > tag_w + 36:
                    tag_rect = QRectF(text_right - tag_w, r.top() + (r.height() - 17) * 0.5, tag_w, 17)
                    painter.setPen(QPen(QColor(pal.warning if loading else pal.accent_soft_border), 0.9))
                    bg = QColor(pal.warning if loading else pal.accent_soft_bg)
                    if loading:
                        bg.setAlpha(28)
                    painter.setBrush(bg)
                    painter.drawRoundedRect(tag_rect, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(QColor(pal.warning if loading else pal.accent_soft_text))
                    painter.drawText(tag_rect, int(Qt.AlignmentFlag.AlignCenter), tag_text)
                    text_right -= int(tag_w) + 6
                    avail_w = max(0, text_right - text_left)
            elif avail_w >= 84 or (view is not None and getattr(view, "_val_col_w", None) is not None and avail_w >= 72):
                val_display = val_text if (visible and val_text) else "—"
                has_num = bool(visible and val_display != "—")
                unit_suffix = f" {unit}" if (show_units and unit and has_num) else ""
                val_font = QFont(opt.font)
                val_font.setFamily(theme_loader.mono_font_family())
                val_font.setStyleHint(QFont.StyleHint.Monospace)
                val_font = _scaled_font(val_font, -1.5, weight=QFont.Weight.Medium)
                val_fm = QFontMetrics(val_font)
                unit_font = _scaled_font(opt.font, -2.2, weight=QFont.Weight.Normal)
                unit_fm = QFontMetrics(unit_font)

                custom_val_w = getattr(view, "_val_col_w", None) if view is not None else None
                if custom_val_w is not None:
                    max_val_w = max(44, min(int(custom_val_w), max(44, avail_w - 36)))
                else:
                    max_val_w = min(142 if unit_suffix else 116, max(56, int(avail_w * 0.50)))
                unit_w = min(46, unit_fm.horizontalAdvance(unit_suffix)) if unit_suffix else 0
                num_budget = max(28, max_val_w - unit_w)
                elided_num = val_fm.elidedText(val_display, Qt.TextElideMode.ElideLeft, num_budget)
                num_w = val_fm.horizontalAdvance(elided_num)
                total_w = max_val_w if custom_val_w is not None else min(max_val_w, max(40, num_w + unit_w + 4))

                right_cursor = text_right
                if unit_suffix and unit_w > 0:
                    elided_unit = unit_fm.elidedText(unit_suffix, Qt.TextElideMode.ElideRight, unit_w)
                    actual_uw = unit_fm.horizontalAdvance(elided_unit)
                    u_rect = QRect(right_cursor - actual_uw, r.top(), actual_uw, r.height())
                    painter.setFont(unit_font)
                    painter.setPen(QColor(pal.text_muted))
                    painter.drawText(
                        u_rect,
                        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                        elided_unit,
                    )
                    right_cursor -= actual_uw
                num_rect = QRect(right_cursor - num_w - 2, r.top(), num_w + 2, r.height())
                painter.setFont(val_font)
                painter.setPen(QColor(pal.text_primary if has_num else pal.text_muted))
                painter.drawText(
                    num_rect,
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    elided_num,
                )
                text_right -= total_w + 6
                avail_w = max(0, text_right - text_left)

            name_font = _scaled_font(
                opt.font, -0.5,
                weight=QFont.Weight.DemiBold if visible else QFont.Weight.Normal,
            )
            name_fm = QFontMetrics(name_font)
            is_computed = bool(index.data(_SEL_COMPUTED_ROLE))
            missing_reason = str(index.data(_SEL_MISSING_REASON_ROLE) or "")
            disp_name = f"ƒ {name}" if is_computed else name
            # 组名由分组栏（父节点）展示，成员行只保留信号名，避免层级信息重复。
            label = disp_name
            painter.setFont(name_font)
            if missing_reason:
                painter.setPen(QColor(pal.text_muted))
            elif visible:
                painter.setPen(QColor(pal.text_primary))
            else:
                painter.setPen(QColor(pal.text_muted))
            painter.drawText(
                QRect(text_left, r.top(), avail_w, r.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                name_fm.elidedText(label, Qt.TextElideMode.ElideRight, avail_w),
            )

        painter.restore()


class _SelectedSignalList(QListWidget):
    """支持内部拖拽排序、从 DBC 树拖入信号、点击热区与 Delete 键移除的已选信号列表。"""

    visibility_toggled = Signal(str, bool)
    color_pick_requested = Signal(str)
    style_requested = Signal(str)
    style_requested_at = Signal(str, QPoint)
    menu_requested_at = Signal(str, QPoint)
    remove_requested = Signal(list)
    signal_selected = Signal(str)
    signal_hovered = Signal(str)
    signal_double_clicked = Signal(str)
    signals_dropped = Signal(list, int)
    order_changed = Signal(list)
    # 图例分组折叠/展开（仅影响图例展示；不触碰波形显隐）
    group_collapse_changed = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("selectedSignalsList")
        self.setItemDelegate(_SelectedSignalDelegate(self))
        # 分组栏比信号行矮，不能再声明所有行等高
        self.setUniformItemSizes(False)
        self.setAlternatingRowColors(False)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._hover_row: int = -1
        self._hover_part: str = ""
        self._hovered_key: str = ""
        self._drop_active: bool = False
        self._show_units: bool = True
        self._val_col_w: int | None = None
        self.model().rowsMoved.connect(self._on_internal_rows_moved)

    def val_col_width(self) -> int | None:
        return self._val_col_w

    def set_val_col_width(self, width: int | None) -> None:
        normalized = None if width is None else max(44, min(360, int(width)))
        if normalized == self._val_col_w:
            return
        self._val_col_w = normalized
        self.viewport().update()

    @staticmethod
    def is_group_header(item: QListWidgetItem | None) -> bool:
        return item is not None and bool(str(item.data(_SEL_GROUP_HEADER_ROLE) or "").strip())

    def _group_member_items(self, header_item: QListWidgetItem) -> list[QListWidgetItem]:
        """返回紧跟在分组栏之后、直到下一个分组栏/未分组信号前的同组成员。"""
        out: list[QListWidgetItem] = []
        start = self.row(header_item)
        if start < 0:
            return out
        for i in range(start + 1, self.count()):
            it = self.item(i)
            if it is None:
                continue
            if self.is_group_header(it) or not str(it.data(_SEL_GROUP_ROLE) or "").strip():
                break
            out.append(it)
        return out

    def set_group_collapsed(self, group_name: str, collapsed: bool) -> None:
        """设置某共轴组的图例折叠态（仅隐藏/显示成员行，不改信号显隐）。"""
        name = str(group_name or "").strip()
        if not name:
            return
        for i in range(self.count()):
            it = self.item(i)
            if it is not None and str(it.data(_SEL_GROUP_HEADER_ROLE) or "").strip() == name:
                flag = bool(collapsed)
                it.setData(_SEL_GROUP_COLLAPSED_ROLE, flag)
                for member in self._group_member_items(it):
                    member.setHidden(flag)
                self.viewport().update()
                self.group_collapse_changed.emit(name, flag)
                return

    def toggle_group(self, header_item: QListWidgetItem) -> None:
        name = str(header_item.data(_SEL_GROUP_HEADER_ROLE) or "").strip()
        if not name:
            return
        collapsed = not bool(header_item.data(_SEL_GROUP_COLLAPSED_ROLE))
        self.set_group_collapsed(name, collapsed)

    def _signal_order_index(self, row: int) -> int:
        """把含分组栏的视觉行号换算成已选信号序号（拖入插入点用）。"""
        if row < 0:
            return 0
        idx = 0
        limit = min(int(row), self.count())
        for i in range(limit):
            it = self.item(i)
            if it is not None and str(it.data(_SEL_KEY_ROLE) or "").strip():
                idx += 1
        return idx

    def _hit_part(self, item: QListWidgetItem, pos: QPoint) -> str:
        if self.is_group_header(item):
            return "header"
        rect = self.visualItemRect(item)
        if _SelectedSignalDelegate.check_rect(rect).adjusted(-3, -4, 3, 4).contains(pos):
            return "check"
        if _SelectedSignalDelegate.dot_rect(rect).adjusted(-2, -4, 2, 4).contains(pos):
            return "dot"
        if _SelectedSignalDelegate.gear_rect(rect).adjusted(-2, -3, 2, 3).contains(pos):
            return "gear"
        if _SelectedSignalDelegate.remove_rect(rect).adjusted(-2, -3, 2, 3).contains(pos):
            return "remove"
        return "body"

    def _on_internal_rows_moved(self, *_args) -> None:
        keys = [
            str(self.item(i).data(_SEL_KEY_ROLE) or "")
            for i in range(self.count())
            if self.item(i) is not None
        ]
        keys = [k for k in keys if k]
        if keys:
            self.order_changed.emit(keys)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                if self.is_group_header(item):
                    if event.button() == Qt.MouseButton.LeftButton:
                        self.toggle_group(item)
                    event.accept()
                    return
                key = str(item.data(_SEL_KEY_ROLE) or "")
                part = self._hit_part(item, pos)
                if part == "check" and key:
                    cur = bool(item.data(_SEL_VIS_ROLE))
                    self.visibility_toggled.emit(key, not cur)
                    event.accept()
                    return
                if part == "dot" and key:
                    self.color_pick_requested.emit(key)
                    event.accept()
                    return
                if part == "gear" and key:
                    self.signal_selected.emit(key)
                    rect = self.visualItemRect(item)
                    gr = _SelectedSignalDelegate.gear_rect(rect)
                    gpos = self.viewport().mapToGlobal(gr.center())
                    self.menu_requested_at.emit(key, gpos)
                    event.accept()
                    return
                if part == "remove" and key:
                    self.remove_requested.emit([key])
                    event.accept()
                    return
                if key:
                    self.signal_selected.emit(key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                if self.is_group_header(item):
                    event.accept()
                    return
                part = self._hit_part(item, pos)
                key = str(item.data(_SEL_KEY_ROLE) or "")
                if part == "body" and key:
                    self.signal_double_clicked.emit(key)
                    event.accept()
                    return
                if part in ("check", "dot", "gear", "remove"):
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    _PART_TOOLTIPS: dict[str, str] = {
        "check": "显示 / 隐藏曲线",
        "dot": "点击快速修改曲线颜色",
        "gear": "曲线样式 / Y 轴 / 异常值设置",
        "remove": "移出已选信号",
    }

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            item = self.itemAt(pos)
            if item is not None:
                if self.is_group_header(item):
                    name = str(item.data(_SEL_GROUP_HEADER_ROLE) or "")
                    count = int(item.data(_SEL_GROUP_COUNT_ROLE) or 0)
                    tip = f"{name} · {count} 条信号（点击折叠 / 展开）"
                    QToolTip.showText(event.globalPos(), tip, self.viewport())
                    return True
                part = self._hit_part(item, pos)
                tip = self._PART_TOOLTIPS.get(part)
                if tip:
                    QToolTip.showText(event.globalPos(), tip, self.viewport())
                    return True
        return super().viewportEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        new_row = self.row(item) if item is not None else -1
        new_part = self._hit_part(item, pos) if item is not None else ""
        new_key = str(item.data(_SEL_KEY_ROLE) or "") if item is not None else ""
        if new_part in ("check", "dot", "gear", "remove", "header"):
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if new_row != self._hover_row or new_part != self._hover_part:
            self._hover_row = new_row
            self._hover_part = new_part
            QToolTip.hideText()
            self.viewport().update()
        if new_key != self._hovered_key:
            self._hovered_key = new_key
            self.signal_hovered.emit(new_key)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if self._hover_row != -1 or self._hover_part:
            self._hover_row = -1
            self._hover_part = ""
            self.viewport().update()
        if self._hovered_key:
            self._hovered_key = ""
            self.signal_hovered.emit("")
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            keys = [
                str(it.data(_SEL_KEY_ROLE) or "")
                for it in self.selectedItems()
                if it is not None and it.data(_SEL_KEY_ROLE)
            ]
            if keys:
                self.remove_requested.emit(keys)
                event.accept()
                return
        super().keyPressEvent(event)

    @staticmethod
    def _decode_signal_mime(mime: QMimeData) -> list[str]:
        if not mime.hasFormat(SIGNAL_DRAG_MIME):
            return []
        try:
            raw = bytes(mime.data(SIGNAL_DRAG_MIME)).decode("utf-8")
            parsed = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return []
        if not isinstance(parsed, list):
            return []
        return [str(k) for k in parsed if k]

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            self._drop_active = True
            self.setProperty("dropActive", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()
            return
        if event.source() is self:
            super().dragEnterEvent(event)
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        if event.source() is self:
            super().dragMoveEvent(event)
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        if self._drop_active:
            self._drop_active = False
            self.setProperty("dropActive", False)
            self.style().unpolish(self)
            self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if self._drop_active:
            self._drop_active = False
            self.setProperty("dropActive", False)
            self.style().unpolish(self)
            self.style().polish(self)
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            keys = self._decode_signal_mime(event.mimeData())
            if keys:
                item = self.itemAt(event.position().toPoint())
                visual_row = self.row(item) if item is not None else self.count()
                # signals_dropped 的插入点语义是“已选信号序号”，分组栏不占序号
                self.signals_dropped.emit(keys, self._signal_order_index(visual_row))
                event.acceptProposedAction()
                return
            event.ignore()
            return
        if event.source() is self:
            super().dropEvent(event)
            self._on_internal_rows_moved()
            return
        event.ignore()
