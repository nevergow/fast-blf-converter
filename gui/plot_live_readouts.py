"""Shared, collapsible readout table for every preview mode."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QMenu, QSizePolicy, QTableView, QToolButton, QVBoxLayout)

try:
    import i18n
    import plot_enum
    import theme_tokens
    from plot_format import _finite, _fmt_legend_val, _format_delta_time, format_tick_time
except ImportError:
    from gui import i18n, plot_enum, theme_tokens
    from gui.plot_format import _finite, _fmt_legend_val, _format_delta_time, format_tick_time


class LiveReadoutModel(QAbstractTableModel):
    HEADERS = ("信号", "单位", "当前值", "C", "A", "B", "ΔY")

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
            return i18n.tr(self.HEADERS[section])
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return QColor(str(row.get("color") or theme_tokens.current().accent))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int((Qt.AlignmentFlag.AlignLeft if col < 2 else Qt.AlignmentFlag.AlignRight)
                       | Qt.AlignmentFlag.AlignVCenter)
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        if col == 0:
            text = str(row.get("name") or row.get("key") or "")
            if role == Qt.ItemDataRole.ToolTipRole:
                text = str(row.get("key") or text)
        elif col == 1:
            text = str(row.get("unit") or "")
        elif col == 6:
            text = _fmt_legend_val(row.get("delta"), signed=True, decimals=row.get("decimals"))
        else:
            tag = ("hover", "c", "a", "b")[col - 2]
            text = plot_enum.payload_reading(row, tag).legend(row.get("decimals"))
        return plot_enum.tooltip_text(text) if role == Qt.ItemDataRole.ToolTipRole else text

    def row_key(self, row_index: int) -> str:
        if 0 <= row_index < len(self._rows):
            return str(self._rows[row_index].get("key") or "")
        return ""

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
    """A fixed bottom readout area, independent of the waveform and legend panes."""

    expanded_changed = Signal(bool)
    capture_requested = Signal(str, float)
    color_requested = Signal(str)
    menu_requested = Signal(str, QPoint)
    computed_edit_requested = Signal(str)
    computed_delete_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("liveReadoutPanel")
        self._payload = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        bar = QFrame(self)
        bar.setObjectName("liveReadoutBar")
        bar.setFixedHeight(30)
        header = QHBoxLayout(bar)
        header.setContentsMargins(8, 0, 8, 0)
        header.setSpacing(8)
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
        outer.addWidget(bar)

        self.model = LiveReadoutModel(self)
        self.table = QTableView(self)
        self.table.setObjectName("liveReadoutTable")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((180, 65, 135, 120, 120, 120, 100)):
            self.table.setColumnWidth(column, width)
        self.table.setFixedHeight(126)
        self.table.setMinimumWidth(0)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.clicked.connect(self._on_table_clicked)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        outer.addWidget(self.table)
        self.set_expanded(False)
        self.apply_theme()

    def is_expanded(self) -> bool:
        return self.toggle.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self.toggle.isChecked() != expanded:
            self.toggle.setChecked(expanded)
            return
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.table.setVisible(expanded)
        self.capture_a.setVisible(expanded)
        self.capture_b.setVisible(expanded)
        if expanded:
            self.model.update_rows(self._payload.get("rows") or [])
        self.expanded_changed.emit(expanded)

    def _capture(self, tag: str) -> None:
        time = self._payload.get("hover_t")
        if _finite(time):
            self.capture_requested.emit(tag, float(time))

    def _on_table_clicked(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() != 0:
            return
        key = self.model.row_key(index.row())
        if not key:
            return
        cell_rect = self.table.visualRect(index)
        local_pos = self.table.viewport().mapFromGlobal(QCursor.pos())
        if cell_rect.isValid() and cell_rect.left() <= local_pos.x() <= cell_rect.left() + 26:
            self.color_requested.emit(key)

    def _on_table_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() != 0:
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
            self.model.update_rows(self._payload.get("rows") or [])

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        i18n.set_text(self.toggle, "实时读数")
        self.capture_a.setText(i18n.tr("设为 A"))
        self.capture_b.setText(i18n.tr("设为 B"))
        for button in (self.capture_a, self.capture_b):
            button.setToolTip(i18n.tr("将最近一次定位的时间设为游标"))
        self.setStyleSheet(
            f"QFrame#liveReadoutPanel, QFrame#liveReadoutBar {{ background:{pal.surface_header}; }}"
            f"QFrame#liveReadoutBar {{ border-top:1px solid {pal.border}; }}"
            f"QToolButton#liveReadoutToggle, QToolButton#liveReadoutCapture {{ border:0; padding:3px 6px; "
            f"background:transparent; color:{pal.text_primary}; font-size:11px; }}"
            f"QToolButton#liveReadoutToggle:hover, QToolButton#liveReadoutCapture:hover {{ background:{pal.hover}; }}"
            f"QToolButton#liveReadoutCapture:disabled {{ color:{pal.text_muted}; }}"
            f"QLabel {{ color:{pal.text_secondary}; font-size:11px; }}"
            f"QTableView#liveReadoutTable {{ border:0; gridline-color:{pal.border}; background:{pal.surface}; "
            f"alternate-background-color:{pal.surface_header}; color:{pal.text_primary}; }}"
            f"QHeaderView::section {{ padding:3px 5px; border:0; border-bottom:1px solid {pal.border}; "
            f"background:{pal.surface_header}; color:{pal.text_secondary}; }}"
        )
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.model.HEADERS) - 1)
        self.update_payload(self._payload)
