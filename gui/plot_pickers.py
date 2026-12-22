#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台信号加载 Worker、导出进度窗与已加载信号快速选择器（``gui/plot_pickers.py``）。

本模块所有类均通过 Qt Signal 与纯值参数通信，不读写主窗口或工作区私有内部状态。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import theme_tokens  # type: ignore
    from plot_format import format_tick_time  # type: ignore
    from signal_search import SignalQuery  # type: ignore
except ImportError:
    from gui import theme_tokens  # type: ignore
    from gui.plot_format import format_tick_time  # type: ignore
    from gui.signal_search import SignalQuery  # type: ignore


class AddSignalsWorker(QThread):
    """在后台线程调用 ``session.add_signals`` / ``stats``，结果通过 Signal 回主线程。"""

    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, session, keys: list[str], parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._keys = list(keys)

    def run(self) -> None:
        try:
            result = self._session.add_signals(self._keys)
            stats = self._session.stats(self._keys)
            if hasattr(self._session, "info_for_keys"):
                info = self._session.info_for_keys(self._keys)
            else:
                info = self._session.info()
            self.done.emit({"result": dict(result), "stats": stats,
                            "info": info, "keys": list(self._keys)})
        except Exception as exc:  # noqa: BLE001 - 后台失败只提示，不影响已有曲线
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class ExportProgressDialog(QDialog):
    """预览导出统一进度与完成确认对话框（支持 PNG / CSV / HTML，完成后可打开文件/目录或确认关闭）。"""

    cancel_requested = Signal()

    def __init__(self, title: str = "导出进度", *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exportProgressDialog")
        self.setWindowTitle(title)
        self.setMinimumWidth(410)
        self.setSizeGripEnabled(True)
        self.setModal(False)
        self._out_path: str = ""
        self._finished: bool = False
        self._cancelled: bool = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        self._lbl_status = QLabel("正在准备导出…", self)
        self._lbl_status.setObjectName("exportDlgStatus")
        self._lbl_status.setWordWrap(True)
        lay.addWidget(self._lbl_status)

        self._bar = QProgressBar(self)
        self._bar.setObjectName("exportProgressBar")
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(True)
        self._bar.setFixedHeight(22)
        lay.addWidget(self._bar)

        self._lbl_detail = QLabel("", self)
        self._lbl_detail.setObjectName("exportDlgDetail")
        self._lbl_detail.setWordWrap(True)
        lay.addWidget(self._lbl_detail)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_open_file = QPushButton("打开文件", self)
        self.btn_open_file.setVisible(False)
        self.btn_open_file.clicked.connect(self._open_file)
        btn_row.addWidget(self.btn_open_file)

        self.btn_open_dir = QPushButton("打开目录", self)
        self.btn_open_dir.setVisible(False)
        self.btn_open_dir.clicked.connect(self._open_dir)
        btn_row.addWidget(self.btn_open_dir)

        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setVisible(False)
        self.btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_ok)

        lay.addLayout(btn_row)
        self.apply_theme()

    def is_cancelled(self) -> bool:
        return bool(self._cancelled)

    def set_busy(self, status: str, detail: str = "") -> None:
        self._lbl_status.setText(status)
        self._lbl_detail.setText(detail)
        self._bar.setRange(0, 0)

    def set_progress(self, percent: int, status: str, detail: str = "") -> None:
        self._bar.setRange(0, 100)
        self._bar.setValue(max(0, min(100, int(percent))))
        self._lbl_status.setText(status)
        if detail:
            self._lbl_detail.setText(detail)

    def mark_done(self, out_path: str, summary: str) -> None:
        self._finished = True
        self._out_path = str(out_path or "")
        self._bar.setRange(0, 100)
        self._bar.setValue(100)
        self._lbl_status.setText(f"✓ {summary}")
        size_hint = ""
        if self._out_path and os.path.exists(self._out_path):
            try:
                sz = os.path.getsize(self._out_path)
                size_hint = f"（{_fmt_byte_size(sz)}）"
            except OSError:
                size_hint = ""
        self._lbl_detail.setText(f"{self._out_path}{size_hint}" if self._out_path else "")
        self.btn_cancel.setVisible(False)
        has_file = bool(self._out_path and os.path.exists(self._out_path))
        self.btn_open_file.setVisible(has_file)
        self.btn_open_dir.setVisible(has_file)
        self.btn_ok.setVisible(True)
        self.btn_ok.setDefault(True)
        self.btn_ok.setFocus()

    def mark_failed(self, message: str) -> None:
        self._finished = True
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._lbl_status.setText(f"✗ 导出失败：{message}")
        self.btn_cancel.setVisible(False)
        self.btn_open_file.setVisible(False)
        self.btn_open_dir.setVisible(False)
        self.btn_ok.setText("关闭")
        self.btn_ok.setVisible(True)
        self.btn_ok.setDefault(True)

    def _on_cancel(self) -> None:
        self._cancelled = True
        self._lbl_status.setText("正在取消导出…")
        self.btn_cancel.setEnabled(False)
        self.cancel_requested.emit()

    def _open_file(self) -> None:
        if self._out_path and os.path.exists(self._out_path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._out_path))

    def _open_dir(self) -> None:
        if self._out_path:
            folder = os.path.dirname(self._out_path)
            if folder and os.path.isdir(folder):
                QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.setStyleSheet(
            f"QDialog#exportProgressDialog {{ background: {pal.surface}; }}"
            f"QLabel#exportDlgStatus {{ color: {pal.text_primary}; font-size: 13px; font-weight: 600; }}"
            f"QLabel#exportDlgDetail {{ color: {pal.text_muted}; font-size: 11px; }}"
            f"QProgressBar#exportProgressBar {{ background: {pal.surface_header}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; "
            f"min-height: 22px; max-height: 22px; text-align: center; "
            f"color: {pal.text_primary}; font-size: 11px; font-weight: 600; }}"
            f"QProgressBar#exportProgressBar::chunk {{ background: {pal.accent}; border-radius: 4px; }}"
        )


def _fmt_byte_size(nbytes: int) -> str:
    n = float(max(0, int(nbytes)))
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024.0 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def _format_csv_timestamp(t: float, time_format: str, raw_min: float, t_min_str: str | None) -> str | float:
    """将画布内部时间值按当前 X 轴时间口径格式化为导出 CSV 的时间戳列。"""
    if time_format == "absolute" and t_min_str:
        return format_tick_time(
            t, "absolute", t_min_str, decimals=3, raw_min=raw_min,
            include_year=True, include_date=True,
        )
    if time_format == "unix_s":
        return t + raw_min
    if time_format == "relative_ms":
        return t * 1000.0
    return t


def _csv_timestamp_header(time_format: str, t_min_str: str | None) -> str:
    if time_format == "absolute" and t_min_str:
        return "timestamp_abs"
    if time_format == "unix_s":
        return "timestamp_unix_s"
    if time_format == "relative_ms":
        return "timestamp_ms"
    return "timestamp_s"


class LoadedSignalsQuickPicker(QWidget):
    """快速从当前会话已加载/已缓存的信号中批量挑选并加入当前视图（新建空白标签页内联 / 右键弹窗共用）。"""

    signals_chosen = Signal(list)        # list[str] 选中的 signal keys
    copy_tab_requested = Signal(int)     # int 源标签页索引

    def __init__(self, parent: QWidget | None = None, *, embedded: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("loadedSignalsQuickPicker")
        self._embedded = bool(embedded)
        self._all_items: list[dict] = []
        self._checked_keys: set[str] = set()
        self._guard: bool = False

        outer = QVBoxLayout(self)
        if embedded:
            outer.setContentsMargins(28, 24, 28, 24)
            outer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        else:
            outer.setContentsMargins(0, 0, 0, 0)

        card = QFrame(self)
        card.setObjectName("quickPickerCard" if embedded else "quickPickerPlain")
        if embedded:
            card.setMaximumWidth(640)
            card.setMinimumWidth(420)
            card.setMaximumHeight(520)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18 if embedded else 0, 16 if embedded else 0,
                              18 if embedded else 0, 14 if embedded else 0)
        cl.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.lbl_title = QLabel("从已加载信号快速添加到当前视图", card)
        self.lbl_title.setObjectName("plotEmptyText")
        hdr.addWidget(self.lbl_title, 1)
        self.lbl_badge = QLabel("", card)
        self.lbl_badge.setObjectName("panelSubtleBadge")
        hdr.addWidget(self.lbl_badge, 0)
        cl.addLayout(hdr)

        # 快速从已有标签页复制信号的行（仅当存在其他有信号的标签页时显示）
        self._tab_copy_wrap = QWidget(card)
        tc_lay = QHBoxLayout(self._tab_copy_wrap)
        tc_lay.setContentsMargins(0, 0, 0, 0)
        tc_lay.setSpacing(6)
        lbl_copy = QLabel("从已有视图复制：", self._tab_copy_wrap)
        lbl_copy.setObjectName("hintLabel")
        tc_lay.addWidget(lbl_copy, 0)
        self._tab_btns_lay = QHBoxLayout()
        self._tab_btns_lay.setContentsMargins(0, 0, 0, 0)
        self._tab_btns_lay.setSpacing(5)
        tc_lay.addLayout(self._tab_btns_lay, 0)
        tc_lay.addStretch(1)
        self._tab_copy_wrap.setVisible(False)
        cl.addWidget(self._tab_copy_wrap)

        # 搜索 + 全选/清空
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.edit_search = QLineEdit(card)
        self.edit_search.setPlaceholderText("搜索已加载信号名、报文或单位…")
        self.edit_search.setClearButtonEnabled(True)
        self.edit_search.textChanged.connect(self._rebuild_list)
        search_row.addWidget(self.edit_search, 1)

        self.btn_sel_all = QToolButton(card)
        self.btn_sel_all.setObjectName("axisRefActionBtn")
        self.btn_sel_all.setText("全选当前")
        self.btn_sel_all.setFixedHeight(26)
        self.btn_sel_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sel_all.clicked.connect(self._check_all_visible)
        search_row.addWidget(self.btn_sel_all, 0)

        self.btn_sel_none = QToolButton(card)
        self.btn_sel_none.setObjectName("axisRefActionBtn")
        self.btn_sel_none.setText("清空勾选")
        self.btn_sel_none.setFixedHeight(26)
        self.btn_sel_none.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sel_none.clicked.connect(self._uncheck_all)
        search_row.addWidget(self.btn_sel_none, 0)
        cl.addLayout(search_row)

        self.list_widget = QListWidget(card)
        self.list_widget.setMinimumHeight(200)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        cl.addWidget(self.list_widget, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.lbl_hint = QLabel("已缓存信号零重解析秒开 · 双击单条立即可添，也可从左侧 DBC 树勾选新信号", card)
        self.lbl_hint.setObjectName("hintLabel")
        self.lbl_hint.setWordWrap(True)
        footer.addWidget(self.lbl_hint, 1)

        self.btn_add = QPushButton("添加到当前视图", card)
        self.btn_add.setObjectName("primaryButton")
        self.btn_add.setFixedHeight(30)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.setEnabled(False)
        self.btn_add.clicked.connect(self._emit_selected)
        footer.addWidget(self.btn_add, 0)
        cl.addLayout(footer)

        outer.addWidget(card)

    def set_candidates(
        self,
        items: list[dict],
        *,
        other_tabs: list[tuple[int, str, int]] | None = None,
    ) -> None:
        """填充已加载信号列表与已有视图快捷复制按钮。

        ``items`` 每项含 ``{"key", "signal", "message", "unit", "in_other_tabs", "cached"}``；
        ``other_tabs`` 每项为 ``(tab_index, title, signal_count)``。
        """
        self._all_items = list(items or [])
        self._checked_keys.clear()
        self.edit_search.blockSignals(True)
        try:
            self.edit_search.clear()
        finally:
            self.edit_search.blockSignals(False)
        self.lbl_badge.setText(f"{len(self._all_items)} 个已加载")

        # 刷新已有视图复制按钮
        while self._tab_btns_lay.count() > 0:
            it = self._tab_btns_lay.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.deleteLater()
        tabs_list = [t for t in (other_tabs or []) if t[2] > 0]
        for tidx, title, cnt in tabs_list[:6]:
            btn = QToolButton(self._tab_copy_wrap)
            btn.setObjectName("frequentChip")
            btn.setText(f"{title} ({cnt})")
            btn.setFixedHeight(22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"把「{title}」中的 {cnt} 个信号一键复制到当前视图")
            btn.clicked.connect(lambda _c=False, idx=tidx: self.copy_tab_requested.emit(idx))
            self._tab_btns_lay.addWidget(btn)
        self._tab_copy_wrap.setVisible(bool(tabs_list))
        self._rebuild_list("")

    def _rebuild_list(self, query: str) -> None:
        parsed = SignalQuery(query)
        self._guard = True
        try:
            self.list_widget.clear()
            for entry in self._all_items:
                key = str(entry.get("key") or "")
                sig = str(entry.get("signal") or key)
                msg = str(entry.get("message") or "")
                unit = str(entry.get("unit") or "").strip()
                in_other = bool(entry.get("in_other_tabs"))
                hay = f"{sig} {msg} {unit} {key}"
                if parsed and not parsed.matches(hay):
                    continue
                unit_txt = f" [{unit}]" if unit else ""
                meta_parts = [p for p in (msg, "已在其他视图" if in_other else "已缓存") if p]
                label = f"{sig}{unit_txt}   ·   {' · '.join(meta_parts)}" if meta_parts else f"{sig}{unit_txt}"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if key in self._checked_keys else Qt.CheckState.Unchecked
                )
                item.setToolTip(f"{key}（双击立即添加，或勾选多个后点下方按钮）")
                self.list_widget.addItem(item)
        finally:
            self._guard = False
        self._sync_add_button()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        if self._guard or item is None:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not key:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_keys.add(key)
        else:
            self._checked_keys.discard(key)
        self._sync_add_button()

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        if item is None:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if key:
            self.signals_chosen.emit([key])

    def _check_all_visible(self) -> None:
        self._guard = True
        try:
            for row in range(self.list_widget.count()):
                it = self.list_widget.item(row)
                if it is None:
                    continue
                key = str(it.data(Qt.ItemDataRole.UserRole) or "")
                it.setCheckState(Qt.CheckState.Checked)
                if key:
                    self._checked_keys.add(key)
        finally:
            self._guard = False
        self._sync_add_button()

    def _uncheck_all(self) -> None:
        self._checked_keys.clear()
        self._guard = True
        try:
            for row in range(self.list_widget.count()):
                it = self.list_widget.item(row)
                if it is not None:
                    it.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._guard = False
        self._sync_add_button()

    def _sync_add_button(self) -> None:
        n = len(self._checked_keys)
        self.btn_add.setEnabled(n > 0)
        self.btn_add.setText(f"添加到当前视图 ({n})" if n > 0 else "添加到当前视图")

    def _emit_selected(self) -> None:
        ordered = [
            str(e["key"]) for e in self._all_items
            if str(e.get("key") or "") in self._checked_keys
        ]
        if ordered:
            self.signals_chosen.emit(ordered)


class LoadedSignalsPickerDialog(QDialog):
    """右键「从已加载信号快速添加…」弹出的轻量选择框。"""

    def __init__(
        self,
        items: list[dict],
        *,
        other_tabs: list[tuple[int, str, int]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("从已加载信号快速添加")
        self.resize(540, 440)
        self.setMinimumSize(420, 340)
        self.chosen_keys: list[str] = []
        self.copy_tab_index: int | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        self.picker = LoadedSignalsQuickPicker(self, embedded=False)
        self.picker.set_candidates(items, other_tabs=other_tabs)
        self.picker.signals_chosen.connect(self._on_chosen)
        self.picker.copy_tab_requested.connect(self._on_copy_tab)
        lay.addWidget(self.picker, 1)

    def _on_chosen(self, keys: list[str]) -> None:
        self.chosen_keys = list(keys)
        self.accept()

    def _on_copy_tab(self, tab_idx: int) -> None:
        self.copy_tab_index = int(tab_idx)
        self.accept()
