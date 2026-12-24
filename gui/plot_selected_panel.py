#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""右侧 CANalyzer 风格交互图例面板（``gui/plot_selected_panel.py``）。

包含 :class:`SelectedSignalsPanel`，负责已选信号显示/隐藏、拖拽排序、A/B 游标读数展示、
同轴分组管理与按需样式入口。所有交互均通过 Qt Signal 发出，不直接访问画布或主窗口私有状态。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
    import palettes as color_palettes  # type: ignore
    import theme_tokens  # type: ignore
    from plot_dialogs import CurveColorPickerDialog  # type: ignore
    from plot_enum import active_tags, cursor_parts, payload_reading, tooltip_text  # type: ignore
    from plot_format import (  # type: ignore
        LINE_STYLE_LABELS,
        SIGNAL_DRAG_MIME,
        _fmt_legend_val,
        _format_delta_time,
        format_axis_time,
        format_tick_time,
        series_color,
    )
    from plot_selected_list import (  # type: ignore
        _SEL_BASE_TIP_ROLE,
        _SEL_COLOR_ROLE,
        _SEL_COMPUTED_ROLE,
        _SEL_CTX_ROLE,
        _SEL_GROUP_COLOR_ROLE,
        _SEL_GROUP_COLLAPSED_ROLE,
        _SEL_GROUP_COUNT_ROLE,
        _SEL_GROUP_HEADER_ROLE,
        _SEL_GROUP_ROLE,
        _SEL_KEY_ROLE,
        _SEL_LINE_STYLE_ROLE,
        _SEL_LOADING_ROLE,
        _SEL_MISSING_REASON_ROLE,
        _SEL_NAME_ROLE,
        _SEL_PENDING_ROLE,
        _SEL_UNIT_ROLE,
        _SEL_VAL_ROLE,
        _SEL_VIS_ROLE,
        _SelectedSignalDelegate,
        _SelectedSignalList,
    )
    from plot_signal_panel import TriStateCheckBox  # type: ignore
except ImportError:
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore
    from gui import palettes as color_palettes  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_dialogs import CurveColorPickerDialog  # type: ignore
    from gui.plot_enum import active_tags, cursor_parts, payload_reading, tooltip_text  # type: ignore
    from gui.plot_format import (  # type: ignore
        LINE_STYLE_LABELS,
        SIGNAL_DRAG_MIME,
        _fmt_legend_val,
        _format_delta_time,
        format_axis_time,
        format_tick_time,
        series_color,
    )
    from gui.plot_selected_list import (  # type: ignore
        _SEL_BASE_TIP_ROLE,
        _SEL_COLOR_ROLE,
        _SEL_COMPUTED_ROLE,
        _SEL_CTX_ROLE,
        _SEL_GROUP_COLOR_ROLE,
        _SEL_GROUP_COLLAPSED_ROLE,
        _SEL_GROUP_COUNT_ROLE,
        _SEL_GROUP_HEADER_ROLE,
        _SEL_GROUP_ROLE,
        _SEL_KEY_ROLE,
        _SEL_LINE_STYLE_ROLE,
        _SEL_LOADING_ROLE,
        _SEL_MISSING_REASON_ROLE,
        _SEL_NAME_ROLE,
        _SEL_PENDING_ROLE,
        _SEL_UNIT_ROLE,
        _SEL_VAL_ROLE,
        _SEL_VIS_ROLE,
        _SelectedSignalDelegate,
        _SelectedSignalList,
    )
    from gui.plot_signal_panel import TriStateCheckBox  # type: ignore


class _LegendColResizeHandle(QWidget):
    """图例表头「信号名 / Y 值」列间可拖拽调宽分隔句柄（双击复位默认列宽）。"""

    drag_started = Signal()
    drag_moved = Signal(int)
    drag_finished = Signal()
    double_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("legendColSplitterHandle")
        self.setFixedWidth(10)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setToolTip(i18n.tr("左右拖动调节「信号名」与「Y 值」列宽（双击恢复默认）"))
        self._hovered = False
        self._dragging = False
        self._press_global_x = 0

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._press_global_x = int(round(event.globalPosition().x()))
            self.drag_started.emit()
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            dx = int(round(event.globalPosition().x())) - self._press_global_x
            self.drag_moved.emit(dx)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.drag_finished.emit()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        pal = theme_tokens.current()
        painter = QPainter(self)
        cx = self.width() // 2
        if self._dragging or self._hovered:
            pen = QPen(QColor(pal.accent), 2.0)
            painter.setPen(pen)
            painter.drawLine(cx, 3, cx, self.height() - 4)
        else:
            pen = QPen(QColor(pal.border_hover), 1.0)
            painter.setPen(pen)
            painter.drawLine(cx, 4, cx, self.height() - 5)
        painter.end()


class SelectedSignalsPanel(QFrame):
    """右侧 CANalyzer 风格交互图例：正方形色块 + 信号名 + Y 值列 + 按需展开样式设置。"""

    MIN_VAL_COL_WIDTH = 44
    DEFAULT_VAL_COL_WIDTH = 86
    MAX_VAL_COL_WIDTH = 360

    visibility_toggled = Signal(str, bool)
    all_visibility_toggled = Signal(bool)
    remove_requested = Signal(list)
    clear_all_requested = Signal()
    color_changed = Signal(str, str)
    style_requested = Signal(str)
    style_requested_at = Signal(str, QPoint)
    style_toggle_requested = Signal()
    show_units_toggled = Signal(bool)
    display_settings_requested = Signal(str)
    val_col_width_changed = Signal(object)
    set_xy_x_requested = Signal(str)
    set_xy_y_requested = Signal(str)
    quick_add_loaded_requested = Signal()
    computed_add_requested = Signal()
    computed_edit_requested = Signal(str)
    computed_delete_requested = Signal(str)
    group_create_requested = Signal(list)
    group_ungroup_requested = Signal(list)
    group_rename_requested = Signal(str)
    signal_selected = Signal(str)
    signal_hovered = Signal(str)
    signal_double_clicked = Signal(str)
    signals_dropped = Signal(list, int)
    order_changed = Signal(list)
    locate_requested = Signal(str)
    collapse_toggled = Signal(bool)
    popout_requested = Signal()
    pin_toggled = Signal(bool)
    y_range_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("selectedSignalsPanel")
        self.setAcceptDrops(True)
        self._items_by_key: dict[str, QListWidgetItem] = {}
        self._order: list[str] = []
        self._session_active: bool = False
        self._collapsed: bool = False
        self._pinned: bool = True
        self._guard: bool = False
        # 图例共轴分组折叠态（仅图例展示，不影响信号显隐/读数）
        self._collapsed_groups: set[str] = set()
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._last_cursor_payload: dict | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("sidebarSectionHeader")
        header.setFixedHeight(34)
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(8, 0, 6, 0)
        h_row.setSpacing(4)

        self.btn_collapse = QToolButton(header)
        self.btn_collapse.setObjectName("sectionCollapseBtn")
        self.btn_collapse.setText("图例 · 已选信号")
        self.btn_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_collapse.setIconSize(QSize(15, 15))
        self.btn_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setToolTip("折叠或展开已选信号图例列表")
        self.btn_collapse.clicked.connect(lambda: self.set_collapsed(not self._collapsed, emit=True))
        h_row.addWidget(self.btn_collapse, 0)

        self.lbl_count = QLabel("0", header)
        self.lbl_count.setObjectName("panelSubtleBadge")
        h_row.addWidget(self.lbl_count, 0)

        h_row.addStretch(1)

        self.chk_all_visible = TriStateCheckBox("全显", header)
        self.chk_all_visible.setObjectName("selectedAllVisibleChk")
        self.chk_all_visible.setToolTip("一键在画布显示或隐藏全部已选信号（不取消导出勾选）")
        self.chk_all_visible.clicked.connect(self._on_all_visible_clicked)
        h_row.addWidget(self.chk_all_visible, 0)

        self.btn_style_toggle = QToolButton(header)
        self.btn_style_toggle.setObjectName("panelActionBtn")
        self.btn_style_toggle.setCheckable(True)
        self.btn_style_toggle.setIcon(ui_icons.icon("gear", size=15))
        self.btn_style_toggle.setIconSize(QSize(15, 15))
        self.btn_style_toggle.setFixedSize(26, 26)
        self.btn_style_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_style_toggle.setToolTip("展开或折叠下方「坐标轴与视图」设置栏")
        self.btn_style_toggle.clicked.connect(self.style_toggle_requested.emit)
        h_row.addWidget(self.btn_style_toggle, 0)

        self.btn_clear = QToolButton(header)
        self.btn_clear.setObjectName("panelActionBtn")
        self.btn_clear.setIcon(ui_icons.icon("trash", size=15))
        self.btn_clear.setIconSize(QSize(15, 15))
        self.btn_clear.setFixedSize(26, 26)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setToolTip("清空全部已选信号")
        self.btn_clear.clicked.connect(self.clear_all_requested.emit)
        h_row.addWidget(self.btn_clear, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_popout = QToolButton(header)
        self.btn_popout.setObjectName("panelActionBtn")
        self.btn_popout.setIcon(ui_icons.icon("popout", size=14))
        self.btn_popout.setIconSize(QSize(14, 14))
        self.btn_popout.setFixedSize(24, 24)
        self.btn_popout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_popout.setToolTip(i18n.tr("弹出为独立悬浮窗（关闭后自动回到右侧栏）"))
        self.btn_popout.clicked.connect(self.popout_requested.emit)
        h_row.addWidget(self.btn_popout, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_pin = QToolButton(header)
        self.btn_pin.setObjectName("pinDrawerBtn")
        self.btn_pin.setCheckable(True)
        self.btn_pin.setChecked(True)
        self.btn_pin.setText("")
        self.btn_pin.setIcon(ui_icons.icon("pin-filled", size=14))
        self.btn_pin.setIconSize(QSize(14, 14))
        self.btn_pin.setFixedSize(26, 26)
        self.btn_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pin.setToolTip(i18n.tr("固定右侧栏（取消固定后点击波形区自动收起）"))
        self.btn_pin.toggled.connect(self._on_pin_toggled)
        h_row.addWidget(self.btn_pin, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addWidget(header, 0)

        # 游标 X 时间摘要条（仅开启单游尺 C 或 A/B 双游标时自动出现）
        self._cursor_bar = QFrame(self)
        self._cursor_bar.setObjectName("legendCursorBar")
        cb_lay = QVBoxLayout(self._cursor_bar)
        cb_lay.setContentsMargins(8, 5, 8, 5)
        cb_lay.setSpacing(2)
        self._lbl_cursor_x = QLabel("", self._cursor_bar)
        self._lbl_cursor_x.setObjectName("legendCursorText")
        self._lbl_cursor_x.setWordWrap(True)
        cb_lay.addWidget(self._lbl_cursor_x)
        self._cursor_bar.setVisible(False)
        outer.addWidget(self._cursor_bar, 0)

        # CANalyzer 风格紧凑双列表头：信号名 | 可拖拽分隔线 | Y 值
        self._col_header = QFrame(self)
        self._col_header.setObjectName("legendColHeader")
        self._col_header.setFixedHeight(22)
        ch_row = QHBoxLayout(self._col_header)
        ch_row.setContentsMargins(10, 0, 44, 0)
        ch_row.setSpacing(2)
        self._lbl_name_col = QLabel("信号名", self._col_header)
        self._lbl_name_col.setObjectName("legendColLabel")
        ch_row.addWidget(self._lbl_name_col, 1)
        self._col_resize_handle = _LegendColResizeHandle(self._col_header)
        self._col_resize_handle.drag_started.connect(self._on_col_drag_started)
        self._col_resize_handle.drag_moved.connect(self._on_col_drag_moved)
        self._col_resize_handle.drag_finished.connect(self._on_col_drag_finished)
        self._col_resize_handle.double_clicked.connect(self.reset_val_col_width)
        ch_row.addWidget(self._col_resize_handle, 0)
        self._lbl_val_col = QLabel("Y 值", self._col_header)
        self._lbl_val_col.setObjectName("legendColLabel")
        self._lbl_val_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ch_row.addWidget(self._lbl_val_col, 0)
        self._col_header.installEventFilter(self)
        outer.addWidget(self._col_header, 0)

        self._val_col_width: int | None = self._load_saved_val_col_width()
        self._drag_start_val_w: int = self.DEFAULT_VAL_COL_WIDTH

        self.list = _SelectedSignalList(self)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.visibility_toggled.connect(self.visibility_toggled.emit)
        self.list.color_pick_requested.connect(self._pick_color)
        self.list.style_requested.connect(self.style_requested.emit)
        self.list.style_requested_at.connect(self.style_requested_at.emit)
        self.list.menu_requested_at.connect(self._on_row_more_clicked)
        self.list.remove_requested.connect(self.remove_requested.emit)
        self.list.signal_selected.connect(self.signal_selected.emit)
        self.list.signal_hovered.connect(self.signal_hovered.emit)
        self.list.signal_double_clicked.connect(self.signal_double_clicked.emit)
        self.list.signals_dropped.connect(self.signals_dropped.emit)
        self.list.order_changed.connect(self._on_order_changed)
        self.list.group_collapse_changed.connect(self._on_group_collapse_changed)
        outer.addWidget(self.list, 1)

        # 空态提示浮层（透传鼠标事件，拖拽到任意位置均可命中 dropEvent）
        self._empty_label = QLabel(
            "在左侧双击、勾选或拖拽 DBC 信号至此\n右键可新建计算信号 (ƒ) 或从已加载信号快速添加",
            self.list.viewport(),
        )
        self._empty_label.setObjectName("selectedEmptyHint")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.list.viewport().installEventFilter(self)

        self._sync_val_col_layout()
        self._sync_header()
        self.apply_theme()

    @classmethod
    def _load_saved_val_col_width(cls) -> int | None:
        raw = theme_tokens.load_ui_prefs().get("legend_val_col_width")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            val = int(round(raw))
            if cls.MIN_VAL_COL_WIDTH <= val <= cls.MAX_VAL_COL_WIDTH:
                return val
        return None

    def _max_val_col_width_for_header(self) -> int:
        # 扣除左右边距（10 + 44）、分隔句柄（10）与信号名最小可视宽度（52）
        avail = self._col_header.width() - 10 - 44 - 10 - 52
        if avail < self.MIN_VAL_COL_WIDTH:
            return self.MAX_VAL_COL_WIDTH
        return max(self.MIN_VAL_COL_WIDTH, min(self.MAX_VAL_COL_WIDTH, avail))

    def _effective_val_col_width(self) -> int:
        if self._val_col_width is not None:
            return max(self.MIN_VAL_COL_WIDTH, min(self._val_col_width, self._max_val_col_width_for_header()))
        return min(self.DEFAULT_VAL_COL_WIDTH, self._max_val_col_width_for_header())

    def _sync_val_col_layout(self) -> None:
        eff_w = self._effective_val_col_width()
        self._lbl_val_col.setFixedWidth(eff_w)
        self.list.set_val_col_width(self._val_col_width)

    def val_col_width(self) -> int | None:
        """返回用户手动调节后的 Y 值列宽（px）；``None`` 表示自动宽度。"""
        return self._val_col_width

    def set_val_col_width(self, width: int | None, *, persist: bool = False) -> None:
        """设置图例 Y 值列宽（``None`` 恢复默认自动列宽），并即时同步列表委托重绘。"""
        if width is None:
            normalized: int | None = None
        else:
            normalized = max(self.MIN_VAL_COL_WIDTH, min(int(width), self._max_val_col_width_for_header()))
        changed = normalized != self._val_col_width
        self._val_col_width = normalized
        self._sync_val_col_layout()
        if persist:
            theme_tokens.save_ui_prefs({"legend_val_col_width": normalized})
        if changed:
            self.val_col_width_changed.emit(normalized)

    def reset_val_col_width(self) -> None:
        """双击分隔线恢复「信号名 / Y 值」默认列宽。"""
        self.set_val_col_width(None, persist=True)

    def _on_col_drag_started(self) -> None:
        self._drag_start_val_w = self._effective_val_col_width()

    def _on_col_drag_moved(self, dx: int) -> None:
        # 向左拖（dx < 0）加宽右侧「Y 值」列、缩窄「信号名」列；向右拖则相反
        self.set_val_col_width(self._drag_start_val_w - int(dx), persist=False)

    def _on_col_drag_finished(self) -> None:
        if self._val_col_width is not None:
            theme_tokens.save_ui_prefs({"legend_val_col_width": self._val_col_width})

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.list.viewport() and event.type() == QEvent.Type.Resize:
            self._empty_label.setGeometry(self.list.viewport().rect().adjusted(10, 8, -10, -8))
        elif watched is self._col_header and event.type() == QEvent.Type.Resize:
            self._sync_val_col_layout()
        return super().eventFilter(watched, event)

    def keys(self) -> list[str]:
        return list(self._order)

    def count(self) -> int:
        return len(self._order)

    def set_items(self, items: list[dict], *, session_active: bool = False) -> None:
        """全量同步已选信号条目：每项含 key/name/unit/channel/message/color/visible/pending。"""
        self._session_active = bool(session_active)
        self._guard = True
        try:
            selected_keys = {
                str(it.data(_SEL_KEY_ROLE) or "")
                for it in self.list.selectedItems()
                if it is not None
            }
            self.list.setUpdatesEnabled(False)
            try:
                self.list.clear()
                self._items_by_key.clear()
                self._order = []
                built: list[tuple[str, QListWidgetItem, str]] = []
                for entry in items:
                    key = str(entry.get("key") or "")
                    if not key or key in self._items_by_key:
                        continue
                    name = str(entry.get("signal") or entry.get("name") or key)
                    unit = str(entry.get("unit") or "").strip()
                    ch = entry.get("channel")
                    msg = str(entry.get("message") or "").strip()
                    ctx = f"Ch{ch} · {msg}" if (ch is not None and msg) else (msg or (f"Ch{ch}" if ch is not None else ""))
                    color = str(entry.get("color") or "")
                    visible = bool(entry.get("visible", True))
                    pending = bool(entry.get("pending", False))
                    loading = bool(entry.get("loading", False))
                    line_style = str(entry.get("line_style") or "line")
                    group_name = str(entry.get("group_name") or "")
                    group_color = str(entry.get("group_color") or "")
                    is_computed = bool(entry.get("computed", False) or key.startswith("calc/"))
                    missing_reason = str(entry.get("missing_reason") or "")
                    expr_text = str(entry.get("expr") or "")
                    # 先不挂到列表：等统计完真实共轴组后再按“组头 + 成员”的层级加入
                    li = QListWidgetItem()
                    li.setData(_SEL_KEY_ROLE, key)
                    li.setData(_SEL_NAME_ROLE, name)
                    li.setData(_SEL_UNIT_ROLE, unit)
                    li.setData(_SEL_CTX_ROLE, ctx)
                    li.setData(_SEL_COLOR_ROLE, color)
                    li.setData(_SEL_VIS_ROLE, visible)
                    li.setData(_SEL_PENDING_ROLE, pending)
                    li.setData(_SEL_LOADING_ROLE, loading)
                    li.setData(_SEL_LINE_STYLE_ROLE, line_style)
                    li.setData(_SEL_GROUP_ROLE, group_name)
                    li.setData(_SEL_GROUP_COLOR_ROLE, group_color)
                    li.setData(_SEL_COMPUTED_ROLE, is_computed)
                    li.setData(_SEL_MISSING_REASON_ROLE, missing_reason)
                    ls_label = LINE_STYLE_LABELS.get(line_style, "折线")
                    tip = f"{'ƒ ' if is_computed else ''}{name} [{unit}] · {ls_label}" if unit else f"{'ƒ ' if is_computed else ''}{name} · {ls_label}"
                    if is_computed and expr_text:
                        tip += f"\n公式：{expr_text}"
                    if missing_reason:
                        tip += f"\n⚠ 无法计算：{missing_reason}"
                    if group_name:
                        tip += f"\n共轴组：{group_name}"
                    if ctx:
                        tip += f"\n{ctx}"
                    if loading:
                        tip += "\n后台正在从 BLF 补采该报文，完成后自动显示曲线"
                    elif pending:
                        tip += "\n尚未载入当前波形会话，点击「开始预览 / 刷新」加载"
                    else:
                        tip += "\n点击勾选框显隐 · 点击线型色标改色 · 点击 ⚙ 调曲线样式 · 双击独奏 · 多选右键可合并共轴组"
                    li.setData(_SEL_BASE_TIP_ROLE, tip)
                    li.setToolTip(tip)
                    li.setSizeHint(QSize(0, _SelectedSignalDelegate.ROW_H))
                    self._items_by_key[key] = li
                    self._order.append(key)
                    built.append((key, li, group_name))
                # 只有 >=2 条信号的真实共轴组生成分组栏；单成员不算组（避免空组/伪组）
                counts: dict[str, int] = {}
                colors: dict[str, str] = {}
                for _key, _li, gname in built:
                    if gname:
                        counts[gname] = counts.get(gname, 0) + 1
                        if gname not in colors:
                            colors[gname] = str(_li.data(_SEL_GROUP_COLOR_ROLE) or "")
                valid_groups = {g for g, n in counts.items() if n >= 2}
                self._collapsed_groups &= valid_groups
                # 先清理失效组的角色，避免成员残留组色条
                for _key, _li, gname in built:
                    if gname not in valid_groups:
                        _li.setData(_SEL_GROUP_ROLE, "")
                        _li.setData(_SEL_GROUP_COLOR_ROLE, "")
                placed_groups: set[str] = set()
                for _key, _li, gname in built:
                    if gname in valid_groups:
                        if gname in placed_groups:
                            continue
                        placed_groups.add(gname)
                        gcolor = colors.get(gname, "")
                        header = QListWidgetItem()
                        header.setData(_SEL_GROUP_HEADER_ROLE, gname)
                        header.setData(_SEL_GROUP_COUNT_ROLE, int(counts[gname]))
                        header.setData(_SEL_GROUP_COLOR_ROLE, gcolor)
                        collapsed = gname in self._collapsed_groups
                        header.setData(_SEL_GROUP_COLLAPSED_ROLE, collapsed)
                        header.setFlags(Qt.ItemFlag.ItemIsEnabled)
                        header.setSizeHint(QSize(0, _SelectedSignalDelegate.HEADER_H))
                        header.setToolTip(f"{gname} · {counts[gname]} 条信号（点击折叠 / 展开）")
                        self.list.addItem(header)
                        for _k2, member, g2 in built:
                            if g2 != gname:
                                continue
                            self.list.addItem(member)
                            if _k2 in selected_keys:
                                member.setSelected(True)
                            member.setHidden(collapsed)
                    else:
                        self.list.addItem(_li)
                        if _key in selected_keys:
                            _li.setSelected(True)
            finally:
                self.list.setUpdatesEnabled(True)
        finally:
            self._guard = False
        if self._last_cursor_payload is not None:
            self.update_cursor_readout(self._last_cursor_payload)
        self._sync_header()
        self.list.viewport().update()

    def update_cursor_readout(self, payload: dict) -> None:
        """零重建 O(N) 刷新右侧图例 Y 值列与顶部游标 X 时间摘要条。"""
        if not isinstance(payload, dict):
            return
        self._last_cursor_payload = payload
        single_on = bool(payload.get("single_enabled")) and payload.get("cursor_c") is not None
        cc = payload.get("cursor_c")
        ca = payload.get("cursor_a")
        cb = payload.get("cursor_b")
        ab_on = bool(payload.get("ab_enabled")) and (ca is not None or cb is not None)
        dt = payload.get("dt")
        freq_hz = payload.get("freq_hz")
        tf = str(payload.get("time_format") or "relative_s")
        t_min_str = str(payload.get("t_min_str") or "") or None
        raw_min = float(payload.get("raw_min") or 0.0)
        cross_day = bool(payload.get("cross_day"))

        def _fmt_x(t_val: float | None) -> str:
            if t_val is None:
                return "—"
            if tf == "absolute" and t_min_str:
                return format_tick_time(
                    t_val, tf, t_min_str, decimals=3, raw_min=raw_min,
                    include_year=not cross_day, include_date=True,
                )
            return format_axis_time(t_val, tf, t_min_str, raw_min=raw_min)

        # 1) 顶部游标 X 时间条
        lines: list[str] = []
        if single_on:
            lines.append(f"C: {_fmt_x(cc)}")
        if ab_on:
            if ca is not None and cb is not None:
                dt_str = _format_delta_time(float(dt)) if dt is not None else "—"
                freq_str = f"  ({freq_hz:.2f} Hz)" if (freq_hz is not None and freq_hz < 1e6) else ""
                lines.append(f"A: {_fmt_x(ca)}")
                lines.append(f"B: {_fmt_x(cb)}")
                lines.append(f"Δt: {dt_str}{freq_str}")
            elif ca is not None:
                lines.append(f"A: {_fmt_x(ca)}")
            elif cb is not None:
                lines.append(f"B: {_fmt_x(cb)}")
        if lines:
            self._lbl_cursor_x.setText("\n".join(lines))
            self._cursor_bar.setVisible(not self._collapsed)
        else:
            self._cursor_bar.setVisible(False)

        # 2) 动态列头
        if single_on and ab_on:
            self._lbl_val_col.setText("Y(C) · ΔY")
        elif single_on:
            self._lbl_val_col.setText("Y (C)")
        elif ab_on:
            self._lbl_val_col.setText("ΔY (A→B)" if (ca is not None and cb is not None) else "Y (A/B)")
        else:
            self._lbl_val_col.setText("Y 值")

        # 3) 更新各信号行 Y 值列
        row_map = {str(r.get("key") or ""): r for r in (payload.get("rows") or []) if r.get("key")}
        tags = active_tags(payload)
        has_enum = any(row.get("has_enum") for row in row_map.values())
        if ab_on and has_enum:
            self._lbl_val_col.setText("Y(C/A/B) · ΔY" if single_on else "Y(A/B) · ΔY")
        for key, li in self._items_by_key.items():
            row = row_map.get(key)
            base_tip = str(li.data(_SEL_BASE_TIP_ROLE) or "")
            if row is None:
                li.setData(_SEL_VAL_ROLE, "")
                li.setToolTip(base_tip)
                continue
            unit = str(row.get("unit") or "").strip()
            dec = row.get("decimals")
            dec_i = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None
            li.setData(_SEL_UNIT_ROLE, unit)
            if row.get("has_enum"):
                hover = payload_reading(row, "hover")
                if tags:
                    val_str = " · ".join(cursor_parts(row, tags, limit=16, compact=True))
                    extra = cursor_parts(row, tags, unit=unit)
                else:
                    val_str = hover.legend(dec_i, limit=16)
                    extra = [hover.legend(dec_i, unit=unit)] if hover.label else []
                li.setData(_SEL_VAL_ROLE, val_str)
                li.setToolTip(tooltip_text("\n".join(filter(None, (base_tip, " · ".join(extra))))) if extra else base_tip)
                continue
            u_sfx = f" {unit}" if unit else ""
            vc = row.get("val_c")
            va = row.get("val_a")
            vb = row.get("val_b")
            dv = row.get("delta")
            hv = row.get("hover_val")
            ec = row.get("enum_c")
            ea = row.get("enum_a")
            eb = row.get("enum_b")
            eh = row.get("hover_enum")
            if single_on and ab_on and dv is not None:
                val_str = f"{_fmt_legend_val(vc, decimals=dec_i, enum_label=ec, max_enum_chars=12)} ({_fmt_legend_val(dv, signed=True, decimals=dec_i)})"
            elif single_on:
                val_str = _fmt_legend_val(vc, decimals=dec_i, enum_label=ec, max_enum_chars=16)
            elif ab_on:
                if dv is not None:
                    val_str = _fmt_legend_val(dv, signed=True, decimals=dec_i)
                elif va is not None:
                    val_str = _fmt_legend_val(va, decimals=dec_i, enum_label=ea, max_enum_chars=16)
                elif vb is not None:
                    val_str = _fmt_legend_val(vb, decimals=dec_i, enum_label=eb, max_enum_chars=16)
                else:
                    val_str = "—"
            else:
                val_str = _fmt_legend_val(hv, decimals=dec_i, enum_label=eh, max_enum_chars=16)
            li.setData(_SEL_VAL_ROLE, val_str)
            # Tooltip 展示完整 C / A / B / ΔY 数值与 DBC 状态枚举文本
            extra: list[str] = []
            if single_on:
                extra.append(f"C: {_fmt_legend_val(vc, decimals=dec_i, enum_label=ec)}{u_sfx}")
            if ab_on:
                if va is not None:
                    extra.append(f"A: {_fmt_legend_val(va, decimals=dec_i, enum_label=ea)}{u_sfx}")
                if vb is not None:
                    extra.append(f"B: {_fmt_legend_val(vb, decimals=dec_i, enum_label=eb)}{u_sfx}")
                if dv is not None:
                    extra.append(f"ΔY: {_fmt_legend_val(dv, signed=True, decimals=dec_i)}{u_sfx}")
            elif not single_on and eh:
                extra.append(f"状态: {_fmt_legend_val(hv, decimals=dec_i, enum_label=eh)}")
            if extra and base_tip:
                li.setToolTip(f"{base_tip}\n" + " · ".join(extra))
            elif base_tip:
                li.setToolTip(base_tip)
        self.list.viewport().update()

    def set_style_open_state(self, is_open: bool) -> None:
        self.btn_style_toggle.blockSignals(True)
        try:
            self.btn_style_toggle.setChecked(bool(is_open))
        finally:
            self.btn_style_toggle.blockSignals(False)

    def show_units(self) -> bool:
        return bool(self.list._show_units)  # noqa: SLF001

    def set_show_units(self, show: bool, *, emit: bool = False) -> None:
        flag = bool(show)
        if bool(self.list._show_units) == flag:  # noqa: SLF001
            return
        self.list._show_units = flag  # noqa: SLF001
        self.list.viewport().update()
        if emit:
            self.show_units_toggled.emit(flag)

    def update_visuals(self, visible_keys: set[str], color_map: dict[str, str], *,
                       session_active: bool, session_known_keys: set[str] | None = None,
                       line_style_map: dict[str, str] | None = None,
                       loading_keys: set[str] | None = None,
                       group_map: dict[str, tuple[str, str]] | None = None,
                       unit_map: dict[str, str] | None = None) -> None:
        """轻量更新显隐态、配色、线型、单位、共轴组与加载状态（不重建列表，不丢滚动位置）。"""
        self._session_active = bool(session_active)
        known = session_known_keys if session_known_keys is not None else set(color_map.keys())
        loading_set = set(loading_keys or ())
        for key, li in self._items_by_key.items():
            if session_active:
                in_session = key in known
                li.setData(_SEL_VIS_ROLE, key in visible_keys)
                li.setData(_SEL_COLOR_ROLE, color_map.get(key, ""))
                li.setData(_SEL_PENDING_ROLE, not in_session)
                li.setData(_SEL_LOADING_ROLE, key in loading_set)
            else:
                li.setData(_SEL_VIS_ROLE, key in visible_keys)
                li.setData(_SEL_COLOR_ROLE, color_map.get(key, ""))
                li.setData(_SEL_PENDING_ROLE, False)
                li.setData(_SEL_LOADING_ROLE, False)
            if line_style_map is not None and key in line_style_map:
                li.setData(_SEL_LINE_STYLE_ROLE, str(line_style_map[key] or "line"))
            if unit_map is not None and key in unit_map:
                li.setData(_SEL_UNIT_ROLE, str(unit_map[key] or ""))
            if group_map is not None:
                grp = group_map.get(key)
                li.setData(_SEL_GROUP_ROLE, grp[0] if grp else "")
                li.setData(_SEL_GROUP_COLOR_ROLE, grp[1] if grp else "")
        self._sync_header()
        self.list.viewport().update()

    def _sync_header(self) -> None:
        total = len(self._order)
        vis = sum(
            1 for li in self._items_by_key.values()
            if bool(li.data(_SEL_VIS_ROLE))
        )
        if total == 0:
            self.lbl_count.setText("0")
            self.lbl_count.setObjectName("panelSubtleBadge")
        elif self._session_active:
            self.lbl_count.setText(f"{vis}/{total}")
            self.lbl_count.setObjectName("panelBadge")
        else:
            self.lbl_count.setText(str(total))
            self.lbl_count.setObjectName("panelBadge")
        self.lbl_count.style().unpolish(self.lbl_count)
        self.lbl_count.style().polish(self.lbl_count)

        if total == 0:
            state = Qt.CheckState.Unchecked
        elif vis == total:
            state = Qt.CheckState.Checked
        elif vis == 0:
            state = Qt.CheckState.Unchecked
        else:
            state = Qt.CheckState.PartiallyChecked
        self.chk_all_visible.blockSignals(True)
        try:
            self.chk_all_visible.setTristate(True)
            self.chk_all_visible.setCheckState(state)
            self.chk_all_visible.setEnabled(total > 0)
        finally:
            self.chk_all_visible.blockSignals(False)
        self.btn_clear.setEnabled(total > 0)
        self._empty_label.setVisible(total == 0)
        if total == 0:
            self._empty_label.setGeometry(self.list.viewport().rect().adjusted(10, 8, -10, -8))

    def _on_all_visible_clicked(self, checked: bool) -> None:
        if self._guard or not self._order:
            return
        self.all_visibility_toggled.emit(bool(checked))

    def _on_order_changed(self, new_order: list[str]) -> None:
        if self._guard:
            return
        self._order = list(new_order)
        self.order_changed.emit(list(new_order))

    def _on_group_collapse_changed(self, group_name: str, collapsed: bool) -> None:
        # 折叠态只属于图例展示层：不改 _order、不改信号显隐、不触发重绘画布
        name = str(group_name or "").strip()
        if not name:
            return
        if collapsed:
            self._collapsed_groups.add(name)
        else:
            self._collapsed_groups.discard(name)

    def collapsed_groups(self) -> set[str]:
        return set(self._collapsed_groups)

    def set_palette_id(self, palette_id: str | None) -> None:
        self._palette_id = color_palettes.get_palette(palette_id).id

    def set_item_color(self, key: str, color: str) -> None:
        """同步外部修改的曲线颜色至已选信号列表色块。"""
        li = self._items_by_key.get(key)
        if li is not None and color and QColor(color).isValid():
            li.setData(_SEL_COLOR_ROLE, str(color).upper())
            self.list.viewport().update()

    def _pick_color(self, key: str) -> None:
        li = self._items_by_key.get(key)
        cur_hex = str(li.data(_SEL_COLOR_ROLE) or "") if li is not None else ""
        current = (
            QColor(cur_hex)
            if (cur_hex and QColor(cur_hex).isValid())
            else QColor(series_color(0, self._palette_id))
        )
        chosen = CurveColorPickerDialog.pick_color(
            current,
            palette_id=self._palette_id,
            title="选择曲线颜色",
            initial_tab=0,
            parent=self,
        )
        if chosen is not None and chosen.isValid():
            hex_col = chosen.name().upper()
            if li is not None:
                li.setData(_SEL_COLOR_ROLE, hex_col)
                self.list.viewport().update()
            self.color_changed.emit(key, hex_col)

    def _on_row_more_clicked(self, key: str, global_pos: QPoint) -> None:
        """点击图例行内 ···：弹出与右键一致的完整信号设置菜单。"""
        item = self._items_by_key.get(key)
        if item is None:
            return
        self.list.setCurrentItem(item)
        local_pos = self.list.viewport().mapFromGlobal(global_pos)
        self._on_context_menu(local_pos)

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        act_units = menu.addAction("Y 值后显示单位")
        act_units.setCheckable(True)
        act_units.setChecked(self.show_units())
        if self.list.is_group_header(item):
            # 组级右键菜单：管理真实共轴组（折叠只影响图例展示）
            header_group = str(item.data(_SEL_GROUP_HEADER_ROLE) or "").strip() if item is not None else ""
            if header_group:
                member_keys = [
                    str(it.data(_SEL_KEY_ROLE) or "")
                    for it in self.list._group_member_items(item)  # noqa: SLF001
                    if it.data(_SEL_KEY_ROLE)
                ]
                collapsed = bool(item.data(_SEL_GROUP_COLLAPSED_ROLE))
                menu.addSeparator()
                act_toggle = menu.addAction(
                    ui_icons.icon("chevron-right" if collapsed else "chevron-down", size=14),
                    "展开分组" if collapsed else "折叠分组",
                )
                act_rename_grp = menu.addAction(
                    ui_icons.icon("sliders-h", size=14), f"重命名共轴组「{header_group}」…"
                )
                act_ungroup = menu.addAction(
                    ui_icons.icon("remove", size=14), f"解除共轴组「{header_group}」"
                )
                try:
                    chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
                finally:
                    menu.setParent(None)
                    menu.deleteLater()
                if chosen is act_units:
                    self.set_show_units(not self.show_units(), emit=True)
                elif chosen is act_toggle:
                    self.list.toggle_group(item)
                elif chosen is act_rename_grp:
                    self.group_rename_requested.emit(header_group)
                elif chosen is act_ungroup:
                    self.group_ungroup_requested.emit(list(member_keys))
                return
        if item is not None:
            menu.addSeparator()
            key = str(item.data(_SEL_KEY_ROLE) or "")
            vis = bool(item.data(_SEL_VIS_ROLE))
            grp_name = str(item.data(_SEL_GROUP_ROLE) or "")
            sel_keys = [
                str(it.data(_SEL_KEY_ROLE) or "")
                for it in self.list.selectedItems()
                if it is not None and it.data(_SEL_KEY_ROLE)
            ]
            if key and key not in sel_keys:
                sel_keys = [key]
            act_vis = menu.addAction(
                ui_icons.icon("eye-off" if vis else "eye", size=14),
                "在画布中隐藏" if vis else "在画布中显示",
            )
            act_solo = None
            act_color = None
            act_style = None
            act_yrange = None
            act_group = None
            act_ungroup = None
            act_rename_grp = None
            if self._session_active:
                act_solo = menu.addAction(ui_icons.icon("waveform", size=14), "仅看此曲线（独奏）")
                act_style = menu.addAction(ui_icons.icon("gear", size=14), "曲线样式 / Y 轴 / 异常值剔除…")
                act_yrange = menu.addAction(ui_icons.icon("fit-y", size=14), i18n.tr("设置 Y 轴范围…"))
            if key:
                act_color = menu.addAction(ui_icons.icon("sliders-h", size=14), "快速修改颜色…")
            act_display = menu.addAction(ui_icons.icon("sliders-h", size=14), "显示设置（自定义单位 / 小数位）…")
            act_set_x = None
            act_set_y = None
            if self._session_active:
                act_set_x = menu.addAction(ui_icons.icon("waveform", size=14), "设为 X-Y 横轴 (X)")
                act_set_y = menu.addAction(ui_icons.icon("waveform", size=14), "设为 X-Y 纵轴 (Y)")
            is_comp_item = bool(item.data(_SEL_COMPUTED_ROLE))
            act_edit_comp = None
            act_del_comp = None
            if is_comp_item:
                act_edit_comp = menu.addAction(ui_icons.icon("gear", size=14), "编辑计算公式 (ƒ)…")
                act_del_comp = menu.addAction(ui_icons.icon("trash", size=14), "删除计算信号")
            act_new_comp = menu.addAction(ui_icons.icon("plus-circle", size=14), "新建计算信号 (ƒ)…")
            act_quick_loaded = (
                menu.addAction(ui_icons.icon("waveform", size=14), "从已加载信号快速添加…")
                if self._session_active else None
            )
            if len(sel_keys) >= 2:
                act_group = menu.addAction(
                    ui_icons.icon("sliders-h", size=14),
                    f"合并为共轴组 (Common Axis，{len(sel_keys)} 条)…",
                )
            grouped_sel = [
                k for k in sel_keys
                if (li := self._items_by_key.get(k)) is not None and str(li.data(_SEL_GROUP_ROLE) or "")
            ]
            if grp_name:
                act_rename_grp = menu.addAction(
                    ui_icons.icon("sliders-h", size=14), f"重命名共轴组「{grp_name}」…"
                )
            if grouped_sel:
                act_ungroup = menu.addAction(
                    ui_icons.icon("remove", size=14), "移出共轴组"
                )
            act_locate = menu.addAction(ui_icons.icon("search", size=14), "在 DBC 树中定位")
            menu.addSeparator()
            act_rm = menu.addAction(ui_icons.icon("remove", size=14), "移出已选信号")
            hidden_keys = [
                k for k in self._order
                if (li := self._items_by_key.get(k)) is not None and not bool(li.data(_SEL_VIS_ROLE))
            ]
            act_rm_hidden = (
                menu.addAction(ui_icons.icon("eye-off", size=14), f"移出所有隐藏信号（{len(hidden_keys)}）")
                if hidden_keys else None
            )
            act_clear = menu.addAction(ui_icons.icon("trash", size=14), "清空全部已选")
            gpos = self.list.viewport().mapToGlobal(pos)
            chosen = menu.exec(gpos)
            if chosen is act_units:
                self.set_show_units(not self.show_units(), emit=True)
            elif chosen is act_vis and key:
                self.visibility_toggled.emit(key, not vis)
            elif act_solo is not None and chosen is act_solo and key:
                self.signal_double_clicked.emit(key)
            elif act_style is not None and chosen is act_style and key:
                self.signal_selected.emit(key)
                self.style_requested_at.emit(key, gpos)
                self.style_requested.emit(key)
            elif act_yrange is not None and chosen is act_yrange and key:
                self.signal_selected.emit(key)
                self.y_range_requested.emit(key)
            elif act_color is not None and chosen is act_color and key:
                self._pick_color(key)
            elif chosen is act_display and key:
                self.display_settings_requested.emit(key)
            elif act_set_x is not None and chosen is act_set_x and key:
                self.set_xy_x_requested.emit(key)
            elif act_set_y is not None and chosen is act_set_y and key:
                self.set_xy_y_requested.emit(key)
            elif act_edit_comp is not None and chosen is act_edit_comp and key:
                self.computed_edit_requested.emit(key)
            elif act_del_comp is not None and chosen is act_del_comp and key:
                self.computed_delete_requested.emit(key)
            elif chosen is act_new_comp:
                self.computed_add_requested.emit()
            elif act_quick_loaded is not None and chosen is act_quick_loaded:
                self.quick_add_loaded_requested.emit()
            elif act_group is not None and chosen is act_group:
                self.group_create_requested.emit(sel_keys)
            elif act_rename_grp is not None and chosen is act_rename_grp and grp_name:
                self.group_rename_requested.emit(grp_name)
            elif act_ungroup is not None and chosen is act_ungroup:
                self.group_ungroup_requested.emit(grouped_sel)
            elif chosen is act_locate and key:
                self.locate_requested.emit(key)
            elif chosen is act_rm and key:
                self.remove_requested.emit(sel_keys if len(sel_keys) > 1 else [key])
            elif act_rm_hidden is not None and chosen is act_rm_hidden:
                self.remove_requested.emit(hidden_keys)
            elif chosen is act_clear:
                self.clear_all_requested.emit()
        elif self._order:
            menu.addSeparator()
            act_new_comp = menu.addAction(ui_icons.icon("plus-circle", size=14), "新建计算信号 (ƒ)…")
            act_quick_loaded = (
                menu.addAction(ui_icons.icon("waveform", size=14), "从已加载信号快速添加…")
                if self._session_active else None
            )
            menu.addSeparator()
            hidden_keys = [
                k for k in self._order
                if (li := self._items_by_key.get(k)) is not None and not bool(li.data(_SEL_VIS_ROLE))
            ]
            act_rm_hidden = (
                menu.addAction(ui_icons.icon("eye-off", size=14), f"移出所有隐藏信号（{len(hidden_keys)}）")
                if hidden_keys else None
            )
            act_clear = menu.addAction(ui_icons.icon("trash", size=14), "清空全部已选")
            try:
                chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
            finally:
                menu.setParent(None)
                menu.deleteLater()
            if chosen is act_units:
                self.set_show_units(not self.show_units(), emit=True)
            elif chosen is act_new_comp:
                self.computed_add_requested.emit()
            elif act_quick_loaded is not None and chosen is act_quick_loaded:
                self.quick_add_loaded_requested.emit()
            elif act_rm_hidden is not None and chosen is act_rm_hidden:
                self.remove_requested.emit(hidden_keys)
            elif chosen is act_clear:
                self.clear_all_requested.emit()
        else:
            menu.addSeparator()
            act_new_comp = menu.addAction(ui_icons.icon("plus-circle", size=14), "新建计算信号 (ƒ)…")
            act_quick_loaded = (
                menu.addAction(ui_icons.icon("waveform", size=14), "从已加载信号快速添加…")
                if self._session_active else None
            )
            try:
                chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
            finally:
                menu.setParent(None)
                menu.deleteLater()
            if chosen is act_units:
                self.set_show_units(not self.show_units(), emit=True)
            elif chosen is act_new_comp:
                self.computed_add_requested.emit()
            elif act_quick_loaded is not None and chosen is act_quick_loaded:
                self.quick_add_loaded_requested.emit()

    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def set_collapsed(self, collapsed: bool, *, emit: bool = False) -> None:
        flag = bool(collapsed)
        if flag == self._collapsed:
            return
        self._collapsed = flag
        self._col_header.setVisible(not flag)
        self.list.setVisible(not flag)
        if flag:
            self._cursor_bar.setVisible(False)
        elif self._last_cursor_payload is not None:
            self.update_cursor_readout(self._last_cursor_payload)
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if flag else "chevron-down", size=15)
        )
        if emit:
            self.collapse_toggled.emit(flag)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            if self._collapsed:
                self.set_collapsed(False, emit=True)
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            keys = _SelectedSignalList._decode_signal_mime(event.mimeData())  # noqa: SLF001
            if keys:
                self.signals_dropped.emit(keys, len(self._order))
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def set_popout_button_visible(self, visible: bool) -> None:
        self.btn_popout.setVisible(bool(visible))

    def set_pin_visible(self, visible: bool) -> None:
        self.btn_pin.setVisible(bool(visible))

    def is_pinned(self) -> bool:
        return bool(self._pinned)

    def set_pinned(self, pinned: bool, *, emit: bool = False) -> None:
        flag = bool(pinned)
        self._pinned = flag
        if self.btn_pin.isChecked() != flag:
            self.btn_pin.blockSignals(True)
            try:
                self.btn_pin.setChecked(flag)
            finally:
                self.btn_pin.blockSignals(False)
        self._sync_pin_icon()
        if emit:
            self.pin_toggled.emit(flag)

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = bool(checked)
        self._sync_pin_icon()
        self.pin_toggled.emit(self._pinned)

    def _sync_pin_icon(self) -> None:
        pal = theme_tokens.current()
        self.btn_pin.setIcon(
            ui_icons.icon(
                "pin-filled" if self._pinned else "pin",
                size=14,
                color=pal.accent_soft_text if self._pinned else None,
            )
        )
        self.btn_pin.setToolTip(
            i18n.tr("右侧栏已固定（点击取消固定，点击画布将自动收起）")
            if self._pinned
            else i18n.tr("固定右侧栏（当前取消固定：点击画布自动收起）")
        )

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._collapsed else "chevron-down", size=15)
        )
        self.btn_style_toggle.setIcon(ui_icons.icon("gear", size=15))
        self.btn_clear.setIcon(ui_icons.icon("trash", size=15))
        self.btn_popout.setIcon(ui_icons.icon("popout", size=14))
        self.btn_popout.setToolTip(i18n.tr("弹出为独立悬浮窗（关闭后自动回到右侧栏）"))
        self._sync_pin_icon()
        self._cursor_bar.setStyleSheet(
            f"QFrame#legendCursorBar {{ background: {pal.accent_soft_bg}; "
            f"border-bottom: 1px solid {pal.accent_soft_border}; }}"
            f"QLabel#legendCursorText {{ color: {pal.text_primary}; font-family: {mono}; "
            f"font-size: 10.5px; font-weight: 500; }}"
        )
        self._col_header.setStyleSheet(
            f"QFrame#legendColHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#legendColLabel {{ color: {pal.text_muted}; font-size: 10px; font-weight: 600; }}"
        )
        self._col_resize_handle.update()
        self.list.viewport().update()
