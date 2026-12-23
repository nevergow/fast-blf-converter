"""Shared, collapsible readout table for every preview mode."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QMenu, QSizePolicy, QTableView, QToolButton, QVBoxLayout)

try:
    import i18n
    import icons as ui_icons
    import plot_enum
    import theme_tokens
    from plot_format import _finite, _fmt_legend_val, _format_delta_time, format_tick_time
except ImportError:
    from gui import i18n, icons as ui_icons, plot_enum, theme_tokens
    from gui.plot_format import _finite, _fmt_legend_val, _format_delta_time, format_tick_time


class LiveReadoutModel(QAbstractTableModel):
    HEADERS = ("", "信号", "单位", "当前值", "C", "A", "B", "ΔY")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []
        self._keys = ()

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return i18n.tr(self.HEADERS[section]) if section > 0 else ""
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        visible = bool(row.get("visible", True))
        if role == Qt.ItemDataRole.DecorationRole:
            if col == 0:
                return ui_icons.icon("eye" if visible else "eye-off", size=14)
            if col == 1:
                return QColor(str(row.get("color") or theme_tokens.current().accent))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col == 0:
                return int(Qt.AlignmentFlag.AlignCenter)
            return int((Qt.AlignmentFlag.AlignLeft if col < 3 else Qt.AlignmentFlag.AlignRight)
                       | Qt.AlignmentFlag.AlignVCenter)
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        if col == 0:
            text = i18n.tr("隐藏此曲线") if visible else i18n.tr("显示此曲线")
            if role == Qt.ItemDataRole.DisplayRole:
                return ""
            return plot_enum.tooltip_text(text)
        if col == 1:
            text = str(row.get("name") or row.get("key") or "")
            if role == Qt.ItemDataRole.ToolTipRole:
                text = str(row.get("key") or text)
        elif col == 2:
            text = str(row.get("unit") or "")
        elif col == 7:
            text = _fmt_legend_val(row.get("delta"), signed=True, decimals=row.get("decimals"))
        else:
            tag = ("hover", "c", "a", "b")[col - 3]
            text = plot_enum.payload_reading(row, tag).legend(row.get("decimals"))
        return plot_enum.tooltip_text(text) if role == Qt.ItemDataRole.ToolTipRole else text

    def row_key(self, row_index: int) -> str:
        if 0 <= row_index < len(self._rows):
            return str(self._rows[row_index].get("key") or "")
        return ""

    def row_visible(self, row_index: int) -> bool:
        if 0 <= row_index < len(self._rows):
            return bool(self._rows[row_index].get("visible", True))
        return True

    def update_rows(self, rows):
        keys = tuple(row.get("key") for row in rows)
        if keys != self._keys:
            self.beginResetModel()
            self._keys, self._rows = keys, list(rows)
            self.endResetModel()
        elif rows != self._rows:
            self._rows = list(rows)
            if self._rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self.HEADERS) - 1))


class LiveReadoutPanel(QFrame):
    """A collapsible readout table that can also pop out into a resizable floating window."""

    DEFAULT_COLUMN_WIDTHS = (30, 180, 68, 135, 118, 118, 118, 102)
    MIN_COLUMN_WIDTH = 44
    EYE_COLUMN_MIN_WIDTH = 22
    DOCKED_TABLE_HEIGHT = 126
    PREF_KEY_COL_WIDTHS = "live_readout_col_widths"

    expanded_changed = Signal(bool)
    popout_requested = Signal()
    capture_requested = Signal(str, float)
    color_requested = Signal(str)
    menu_requested = Signal(str, QPoint)
    computed_edit_requested = Signal(str)
    computed_delete_requested = Signal(str)
    visibility_toggled = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("liveReadoutPanel")
        self._payload = {}
        self._floating: bool = False
        self._restoring_widths: bool = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        bar = QFrame(self)
        bar.setObjectName("liveReadoutBar")
        bar.setFixedHeight(30)
        header = QHBoxLayout(bar)
        header.setContentsMargins(8, 0, 8, 0)
        header.setSpacing(6)
        self.toggle = QToolButton(bar)
        self.toggle.setObjectName("liveReadoutToggle")
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.toggled.connect(self.set_expanded)
        header.addWidget(self.toggle)
        self.summary = QLabel(bar)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        header.addWidget(self.summary, 1)
        self.capture_a = QToolButton(bar)
        self.capture_b = QToolButton(bar)
        for tag, button in (("a", self.capture_a), ("b", self.capture_b)):
            button.setObjectName("liveReadoutCapture")
            button.clicked.connect(lambda _checked=False, tag=tag: self._capture(tag))
            header.addWidget(button)
        self.btn_popout = QToolButton(bar)
        self.btn_popout.setObjectName("liveReadoutPopout")
        self.btn_popout.setIcon(ui_icons.icon("popout", size=14))
        self.btn_popout.setIconSize(QSize(14, 14))
        self.btn_popout.setFixedSize(24, 24)
        self.btn_popout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_popout.setToolTip(i18n.tr("弹出为独立悬浮窗（关闭后自动回到底部）"))
        self.btn_popout.clicked.connect(self.popout_requested.emit)
        header.addWidget(self.btn_popout, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(bar)

        self.model = LiveReadoutModel(self)
        self.table = QTableView(self)
        self.table.setObjectName("liveReadoutTable")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.setIconSize(QSize(14, 14))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)
        h_hdr = self.table.horizontalHeader()
        h_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        h_hdr.setStretchLastSection(False)
        h_hdr.setMinimumSectionSize(self.EYE_COLUMN_MIN_WIDTH)
        h_hdr.setCascadingSectionResizes(False)
        h_hdr.sectionResized.connect(self._on_section_resized)
        h_hdr.sectionHandleDoubleClicked.connect(self.table.resizeColumnToContents)
        self._load_saved_column_widths()
        self.table.setFixedHeight(self.DOCKED_TABLE_HEIGHT)
        self.table.setMinimumWidth(0)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.clicked.connect(self._on_table_clicked)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        outer.addWidget(self.table, 1)
        self.set_expanded(False)
        self.apply_theme()

    def _load_saved_column_widths(self) -> None:
        widths = list(self.DEFAULT_COLUMN_WIDTHS)
        try:
            saved = theme_tokens.load_ui_prefs().get(self.PREF_KEY_COL_WIDTHS)
            if isinstance(saved, list) and len(saved) == len(self.DEFAULT_COLUMN_WIDTHS):
                widths = [self._clamp_width(col, w) for col, w in enumerate(saved)]
        except Exception:
            widths = list(self.DEFAULT_COLUMN_WIDTHS)
        self.set_column_widths(widths, persist=False)

    @classmethod
    def _clamp_width(cls, col: int, width) -> int:
        low = cls.EYE_COLUMN_MIN_WIDTH if col == 0 else cls.MIN_COLUMN_WIDTH
        return max(low, min(900, int(width)))

    def column_widths(self) -> list[int]:
        return [int(self.table.columnWidth(c)) for c in range(len(self.model.HEADERS))]

    def set_column_widths(self, widths, *, persist: bool = False) -> None:
        self._restoring_widths = True
        try:
            for col, w in enumerate(widths):
                if col >= len(self.model.HEADERS):
                    break
                clamped = self._clamp_width(col, w)
                self.table.setColumnWidth(col, clamped)
        finally:
            self._restoring_widths = False
        if persist:
            self._persist_column_widths()

    def reset_column_widths(self, *, persist: bool = True) -> None:
        self.set_column_widths(self.DEFAULT_COLUMN_WIDTHS, persist=persist)

    def _persist_column_widths(self) -> None:
        try:
            prefs = theme_tokens.load_ui_prefs()
            prefs[self.PREF_KEY_COL_WIDTHS] = self.column_widths()
            theme_tokens.save_ui_prefs(prefs)
        except Exception:
            pass

    def _on_section_resized(self, _logical_index: int, _old_size: int, _new_size: int) -> None:
        if self._restoring_widths:
            return
        low = self.EYE_COLUMN_MIN_WIDTH if _logical_index == 0 else self.MIN_COLUMN_WIDTH
        if _new_size < low:
            self._restoring_widths = True
            try:
                self.table.setColumnWidth(_logical_index, low)
            finally:
                self._restoring_widths = False
            return
        self._persist_column_widths()

    def is_floating(self) -> bool:
        return bool(self._floating)

    def set_popout_button_visible(self, visible: bool) -> None:
        self.btn_popout.setVisible(bool(visible))

    def set_floating_mode(self, floating: bool) -> None:
        flag = bool(floating)
        self._floating = flag
        self.btn_popout.setVisible(not flag)
        if flag:
            self.table.setMinimumHeight(100)
            self.table.setMaximumHeight(16777215)
            self.set_expanded(True)
        else:
            self.table.setFixedHeight(self.DOCKED_TABLE_HEIGHT)

    def is_collapsed(self) -> bool:
        return not self.is_expanded()

    def is_expanded(self) -> bool:
        return self.toggle.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self._floating and not expanded:
            expanded = True
        if self.toggle.isChecked() != expanded:
            self.toggle.setChecked(expanded)
            return
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.table.setVisible(expanded)
        self.capture_a.setVisible(expanded)
        self.capture_b.setVisible(expanded)
        if expanded:
            self.model.update_rows(self._display_rows())
        self.expanded_changed.emit(expanded)

    def _display_rows(self):
        rows = self._payload.get("live_rows")
        if rows is None:
            rows = self._payload.get("rows") or []
        return rows

    def _capture(self, tag: str) -> None:
        time = self._payload.get("hover_t")
        if _finite(time):
            self.capture_requested.emit(tag, float(time))

    def _on_table_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        key = self.model.row_key(index.row())
        if not key:
            return
        if index.column() == 0:
            self.visibility_toggled.emit(key, not self.model.row_visible(index.row()))
            return
        if index.column() != 1:
            return
        cell_rect = self.table.visualRect(index)
        local_pos = self.table.viewport().mapFromGlobal(QCursor.pos())
        if cell_rect.isValid() and cell_rect.left() <= local_pos.x() <= cell_rect.left() + 26:
            self.color_requested.emit(key)

    def _on_table_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() != 1:
            return
        key = self.model.row_key(index.row())
        if key:
            self.color_requested.emit(key)

    def _on_table_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        key = self.model.row_key(index.row())
        if not key:
            return
        gpos = self.table.viewport().mapToGlobal(pos)
        if self.receivers("2menu_requested(QString,QPoint)") > 0:
            self.menu_requested.emit(key, gpos)
            return
        menu = QMenu(self.table)
        act_color = menu.addAction(i18n.tr("修改曲线颜色") + "…")
        act_edit = None
        act_del = None
        if key.startswith("calc/"):
            menu.addSeparator()
            act_edit = menu.addAction(i18n.tr("编辑计算公式 (ƒ)…"))
            act_del = menu.addAction(i18n.tr("删除计算信号"))
        chosen = menu.exec(gpos)
        if chosen is act_color:
            self.color_requested.emit(key)
        elif act_edit is not None and chosen is act_edit:
            self.computed_edit_requested.emit(key)
        elif act_del is not None and chosen is act_del:
            self.computed_delete_requested.emit(key)

    def update_payload(self, payload: dict) -> None:
        self._payload = payload or {}
        fields = []
        for tag, key in ((i18n.tr("当前"), "hover_t"), ("C", "cursor_c"), ("A", "cursor_a"), ("B", "cursor_b")):
            value = self._payload.get(key)
            if _finite(value):
                text = format_tick_time(value, str(self._payload.get("time_format") or "relative_s"),
                                        self._payload.get("t_min_str"), raw_min=self._payload.get("raw_min", 0.0),
                                        include_date=bool(self._payload.get("cross_day")))
                fields.append(f"{tag} {text}")
        delta = self._payload.get("dt")
        if _finite(delta):
            fields.append(f"Δt {_format_delta_time(float(delta))}")
        text = "   ·   ".join(fields) or i18n.tr("移动光标查看各信号数值")
        if self.summary.text() != text:
            self.summary.setText(text)
            self.summary.setToolTip(text)
        can_capture = _finite(self._payload.get("hover_t"))
        self.capture_a.setEnabled(can_capture)
        self.capture_b.setEnabled(can_capture)
        if self.is_expanded():
            self.model.update_rows(self._display_rows())

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        i18n.set_text(self.toggle, "实时读数")
        self.capture_a.setText(i18n.tr("设为 A"))
        self.capture_b.setText(i18n.tr("设为 B"))
        for button in (self.capture_a, self.capture_b):
            button.setToolTip(i18n.tr("将最近一次定位的时间设为游标"))
        self.btn_popout.setIcon(ui_icons.icon("popout", size=14))
        self.btn_popout.setToolTip(i18n.tr("弹出为独立悬浮窗（关闭后自动回到底部）"))
        self.setStyleSheet(
            f"QFrame#liveReadoutPanel, QFrame#liveReadoutBar {{ background:{pal.surface_header}; }}"
            f"QFrame#liveReadoutBar {{ border-top:1px solid {pal.border}; }}"
            f"QToolButton#liveReadoutToggle, QToolButton#liveReadoutCapture, QToolButton#liveReadoutPopout "
            f"{{ border:0; border-radius:4px; padding:3px 6px; "
            f"background:transparent; color:{pal.text_primary}; font-size:11px; }}"
            f"QToolButton#liveReadoutToggle:hover, QToolButton#liveReadoutCapture:hover, "
            f"QToolButton#liveReadoutPopout:hover {{ background:{pal.hover}; }}"
            f"QToolButton#liveReadoutCapture:disabled {{ color:{pal.text_muted}; }}"
            f"QLabel {{ color:{pal.text_secondary}; font-size:11px; }}"
            f"QTableView#liveReadoutTable {{ border:0; gridline-color:{pal.border}; background:{pal.surface}; "
            f"alternate-background-color:{pal.surface_header}; color:{pal.text_primary}; }}"
            f"QHeaderView::section {{ padding:3px 6px; border:0; border-right:1px solid {pal.border}; "
            f"border-bottom:1px solid {pal.border}; "
            f"background:{pal.surface_header}; color:{pal.text_secondary}; }}"
        )
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.model.HEADERS) - 1)
        self.update_payload(self._payload)
