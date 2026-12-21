#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立预览窗信号勾选面板（``gui/plot_signal_panel.py``）。

包含 :class:`TriStateCheckBox`、:class:`SignalRow` 与 :class:`SignalPanel`。
所有交互均通过 Qt Signal 向外发出，不直接访问窗口或会话私有状态。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
    from signal_search import SignalQuery  # type: ignore
    from plot_format import (  # type: ignore
        LINE_STYLES,
        LINE_STYLE_LABELS,
        SeriesStyle,
        series_color,
    )
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.signal_search import SignalQuery  # type: ignore
    from gui.plot_format import (  # type: ignore
        LINE_STYLES,
        LINE_STYLE_LABELS,
        SeriesStyle,
        series_color,
    )


class TriStateCheckBox(QCheckBox):
    """三态全选框：Checked → 全不选；Partially/Unchecked → 全选。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setTristate(True)

    def nextCheckState(self) -> None:  # noqa: N802 - Qt 命名
        # 禁止 Qt 默认的 Checked→Partially→Unchecked 三态循环：用户只要两态动作。
        if self.checkState() == Qt.CheckState.Checked:
            self.setCheckState(Qt.CheckState.Unchecked)
        else:
            self.setCheckState(Qt.CheckState.Checked)


class SignalRow(QWidget):
    """一行：可见性勾选框 + 颜色色块 + 名字 / 单位 / 缓存状态；支持悬停高亮与双击独奏。"""

    toggled = Signal(str, bool)
    color_clicked = Signal(str)
    context_requested = Signal(str, object)
    hovered = Signal(str)
    solo_requested = Signal(str)

    def __init__(self, signal: dict, style: SeriesStyle, visible: bool,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = str(signal.get("key") or "")
        self._signal = dict(signal)
        self._guard = False
        self.setObjectName("signalRow")
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 5, 6, 5)
        row.setSpacing(8)

        self.check = QCheckBox(self)
        self.check.setObjectName("signalVisible")
        self.check.setChecked(bool(visible))
        self.check.toggled.connect(self._on_toggled)
        row.addWidget(self.check, 0)

        self.color_button = QPushButton(self)
        self.color_button.setObjectName("colorSwatch")
        self.color_button.setFixedSize(16, 16)
        self.color_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_button.setToolTip("点击修改曲线颜色")
        self.color_button.clicked.connect(lambda: self.color_clicked.emit(self.key))
        row.addWidget(self.color_button, 0)

        self.name_label = QLabel(self)
        self.name_label.setObjectName("signalName")
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.name_label, 1)
        self._line_style = style.line_style
        self.set_color(style.color)
        self.set_signal(signal, style)
        self.setToolTip(self._tooltip())
        for child in (self.check, self.color_button, self.name_label):
            child.installEventFilter(self)
            child.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        etype = event.type()
        if etype == QEvent.Type.ContextMenu:
            self.context_requested.emit(self.key, event.globalPos())
            return True
        if etype == QEvent.Type.MouseButtonDblClick and watched is self.name_label:
            self.solo_requested.emit(self.key)
            return True
        return super().eventFilter(watched, event)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit(self.key)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit("")
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.solo_requested.emit(self.key)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.context_requested.emit(self.key, event.globalPos())

    def _tooltip(self) -> str:
        item = self._signal
        unit = (item.get("unit") or "").strip() or "无量纲"
        return f"通道 Ch{item.get('channel', '?')} · 单位：{unit}"

    def set_color(self, color: str) -> None:
        is_light = theme_tokens.get_mode() == theme_tokens.LIGHT_MODE
        ring = "rgba(0, 0, 0, 0.18)" if is_light else "rgba(255, 255, 255, 0.24)"
        hover_ring = "#181715" if is_light else "#FFFFFF"
        self.color_button.setStyleSheet(
            f"QPushButton#colorSwatch {{ background-color: {color}; "
            f"border: 1px solid {ring}; border-radius: 4px; "
            f"min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px; padding: 0px; }}"
            f"QPushButton#colorSwatch:hover {{ border-color: {hover_ring}; }}")
        self._color = color

    def set_signal(self, signal: dict, style: SeriesStyle,
                   normalized: bool = False) -> None:
        self._signal = dict(signal)
        self._line_style = style.line_style
        unit = (signal.get("unit") or "").strip()
        name = str(signal.get("signal") or "?")
        suffix = f"  [{unit}]" if unit else ""
        if normalized:
            suffix += "  （归一化）"
        self.name_label.setText(f"{name}{suffix}")
        marker = "" if signal.get("cached") else " · 未缓存"
        self.name_label.setToolTip(
            f"{signal.get('message', '?')} · {LINE_STYLE_LABELS.get(style.line_style, '折线')}"
            f"{marker}\n" + self._tooltip())
        self.setToolTip(self._tooltip())

    def set_visible(self, visible: bool) -> None:
        self._guard = True
        try:
            self.check.setChecked(bool(visible))
        finally:
            self._guard = False

    def is_visible(self) -> bool:
        return self.check.isChecked()

    def _on_toggled(self, checked: bool) -> None:
        if not self._guard:
            self.toggled.emit(self.key, bool(checked))


class SignalPanel(QWidget):
    """信号面板（同时承担图例职责：颜色、线型、可见性、归一化标注、拖拽排序、悬停高亮与双击独奏）。"""

    all_toggled = Signal(bool)
    visibility_toggled = Signal(str, bool)
    color_changed = Signal(str, str)
    line_style_changed = Signal(str, str)
    hovered_changed = Signal(str)
    solo_requested = Signal(str)
    order_changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("signalPanel")
        self.setMinimumWidth(280)
        self.setMaximumWidth(420)
        self._rows: dict[str, SignalRow] = {}
        self._items: dict[str, QListWidgetItem] = {}
        self._order: list[str] = []
        self._normalized: set[str] = set()
        self._guard = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("panelHeader")
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(12, 9, 10, 9)
        h_row.setSpacing(8)
        title = QLabel("信号列表", header)
        title.setObjectName("panelTitle")
        h_row.addWidget(title)
        h_row.addStretch(1)
        self.chk_all = TriStateCheckBox("全选（0/0）", header)
        self.chk_all.setObjectName("plotSelectAll")
        self.chk_all.clicked.connect(self._on_all_clicked)
        h_row.addWidget(self.chk_all)
        outer.addWidget(header)

        search_bar = QFrame(self)
        search_bar.setObjectName("panelSubBar")
        s_row = QHBoxLayout(search_bar)
        s_row.setContentsMargins(10, 8, 10, 8)
        self.filter_edit = QLineEdit(search_bar)
        self.filter_edit.setObjectName("plotFilter")
        self.filter_edit.setPlaceholderText("按信号 / 报文名过滤…")
        self.filter_edit.setClearButtonEnabled(True)
        self._filter_action = self.filter_edit.addAction(
            ui_icons.icon("search", size=14, color=theme_tokens.current().icon_search),
            QLineEdit.ActionPosition.LeadingPosition)
        self.filter_edit.textChanged.connect(self._apply_filter)
        s_row.addWidget(self.filter_edit)
        outer.addWidget(search_bar)

        self.list = QListWidget(self)
        self.list.setObjectName("plotSignals")
        self.list.setAlternatingRowColors(True)
        self.list.setUniformItemSizes(False)
        self.list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.list.model().rowsMoved.connect(self._on_rows_moved)
        outer.addWidget(self.list, 1)

    def refresh_theme(self) -> None:
        pal = theme_tokens.current()
        self._filter_action.setIcon(ui_icons.icon("search", size=14, color=pal.icon_search))
        for row in self._rows.values():
            row.set_color(row._color)

    # ----------------------------------------------------------- 构建 ----
    def set_signals(self, signals: list[dict], styles: dict[str, SeriesStyle],
                    visible: dict[str, bool], normalized: set[str] | None = None) -> None:
        """重建列表（只在打开会话 / 恢复预设时调用，不参与交互热路径）。"""
        self._normalized = set(normalized or ())
        self._guard = True
        try:
            self.list.clear()
            self._rows.clear()
            self._items.clear()
            self._order = [str(item.get("key")) for item in signals]
            for item in signals:
                key = str(item.get("key"))
                style = styles.get(key) or SeriesStyle(series_color(len(self._rows)))
                row = SignalRow(item, style, bool(visible.get(key, False)), self)
                row.toggled.connect(self._on_row_toggled)
                row.color_clicked.connect(self._pick_color)
                row.context_requested.connect(self._show_context_menu)
                row.hovered.connect(self.hovered_changed.emit)
                row.solo_requested.connect(self.solo_requested.emit)
                row.set_signal(item, style, key in self._normalized)
                list_item = QListWidgetItem(self.list)
                list_item.setData(Qt.ItemDataRole.UserRole, key)
                list_item.setSizeHint(row.sizeHint())
                self.list.addItem(list_item)
                self.list.setItemWidget(list_item, row)
                self._rows[key] = row
                self._items[key] = list_item
        finally:
            self._guard = False
        self._sync_tristate()
        self._apply_filter(self.filter_edit.text())

    def _on_rows_moved(self, *_args) -> None:
        if self._guard:
            return
        new_order: list[str] = []
        for idx in range(self.list.count()):
            item = self.list.item(idx)
            if item is not None:
                key = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if key:
                    new_order.append(key)
        if new_order and new_order != self._order:
            self._order = new_order
            self.order_changed.emit(list(new_order))

    def set_visible(self, key: str, visible: bool) -> None:
        row = self._rows.get(key)
        if row is None:
            return
        self._guard = True
        try:
            row.set_visible(visible)
        finally:
            self._guard = False
        self._sync_tristate()
        self.visibility_toggled.emit(key, bool(visible))

    def select_all(self) -> None:
        self._set_all(True)

    def select_none(self) -> None:
        self._set_all(False)

    def _set_all(self, visible: bool) -> None:
        if not self._rows:
            self._sync_tristate()
            return
        self._guard = True
        try:
            for row in self._rows.values():
                row.set_visible(visible)
        finally:
            self._guard = False
        self._sync_tristate()
        self.all_toggled.emit(bool(visible))

    def _on_all_clicked(self, checked: bool) -> None:
        if self._guard:
            return
        # 用户点击后 Qt 已按 nextCheckState 把状态设好：True=全选，False=全不选。
        self._set_all(bool(checked))

    def _on_row_toggled(self, key: str, checked: bool) -> None:
        if self._guard:
            return
        self._sync_tristate()
        self.visibility_toggled.emit(key, bool(checked))

    def _sync_tristate(self) -> None:
        total = len(self._rows)
        checked = sum(1 for row in self._rows.values() if row.is_visible())
        if total and checked == total:
            state = Qt.CheckState.Checked
        elif checked == 0:
            state = Qt.CheckState.Unchecked
        else:
            state = Qt.CheckState.PartiallyChecked
        self.chk_all.blockSignals(True)
        try:
            self.chk_all.setTristate(True)
            self.chk_all.setCheckState(state)
            self.chk_all.setText(f"全选（{checked}/{total}）")
        finally:
            self.chk_all.blockSignals(False)

    def checked_count(self) -> int:
        return sum(1 for row in self._rows.values() if row.is_visible())

    def total_count(self) -> int:
        return len(self._rows)

    def check_state(self) -> Qt.CheckState:
        return self.chk_all.checkState()

    def set_color(self, key: str, color: str) -> None:
        row = self._rows.get(key)
        if row is not None:
            row.set_color(color)

    def set_line_style(self, key: str, style: str) -> None:
        row = self._rows.get(key)
        if row is not None:
            row.set_signal(row._signal, SeriesStyle(row._color, style),
                           key in self._normalized)

    def set_normalized(self, keys: set[str]) -> None:
        self._normalized = set(keys or ())
        for key, row in self._rows.items():
            row.set_signal(row._signal, SeriesStyle(row._color, row._line_style),
                           key in self._normalized)

    def update_cache(self, signals: list[dict]) -> None:
        for item in signals:
            key = str(item.get("key"))
            row = self._rows.get(key)
            if row is None:
                continue
            row.set_signal(item, SeriesStyle(row._color, row._line_style),
                           key in self._normalized)

    def _apply_filter(self, text: str) -> None:
        query = SignalQuery(text)
        for key, item in self._items.items():
            signal = self._rows[key]._signal
            haystack = " ".join(str(signal.get(name) or "") for name in
                                ("signal", "message", "unit", "channel"))
            item.setHidden(bool(query) and not query.matches(haystack))

    def _pick_color(self, key: str) -> None:
        row = self._rows.get(key)
        current = QColor(row._color if row is not None else series_color(0))
        chosen = QColorDialog.getColor(current, self, "选择曲线颜色")
        if chosen.isValid():
            self.set_color(key, chosen.name())
            self.color_changed.emit(key, chosen.name())

    def _context_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        self._show_context_menu(str(item.data(Qt.ItemDataRole.UserRole)),
                                self.list.viewport().mapToGlobal(pos))

    def _show_context_menu(self, key: str, global_pos) -> None:
        row = self._rows.get(key)
        if row is None:
            return
        menu = QMenu(self)
        current = row._line_style
        for label, value in LINE_STYLES:
            action = menu.addAction(("✓ " if value == current else "   ") + label)
            action.setData(value)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        value = str(chosen.data())
        if value:
            self.set_line_style(key, value)
            self.line_style_changed.emit(key, value)
