#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出页公式列表面板（``gui/export_formula_panel.py``）。

独立、轻量的展示组件：只接收主窗口提供的普通快照字典，不读取
``MainWindow`` / ``PreviewWorkspace`` 的任何私有状态；编辑与新建均通过
Qt Signal 发回主窗口，由主窗口复用真实 ``ComputedSignalDialog`` 与
``register_computed_signal`` 链路处理。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:  # 脚本启动（python gui/main.py）与包导入（from gui import main）双模式
    import computed_expr  # type: ignore
    import i18n  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:  # pragma: no cover - 包导入路径
    from gui import computed_expr  # type: ignore
    from gui import i18n  # type: ignore
    from gui import theme_tokens  # type: ignore

_KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 41


@dataclass(frozen=True)
class ExportFormulaRow:
    """单条公式的纯展示快照。"""

    key: str
    name: str
    expr: str
    unit: str = ""
    exported: bool = False
    error: str = ""


@dataclass(frozen=True)
class ExportFormulaSnapshot:
    """导出公式列表快照（rows + 全局导出开关只读状态）。"""

    rows: tuple[ExportFormulaRow, ...] = ()
    export_enabled: bool = True


def normalize_snapshot(raw: Any) -> ExportFormulaSnapshot:
    """把普通字典/数据类快照规范化为不可变值对象；按 key 去重并保持原顺序。"""
    if isinstance(raw, ExportFormulaSnapshot):
        return raw
    if raw is None:
        return ExportFormulaSnapshot()
    if isinstance(raw, (list, tuple)):
        rows_raw = raw
        export_enabled = True
    elif isinstance(raw, dict):
        rows_raw = raw.get("rows")
        if not isinstance(rows_raw, (list, tuple)):
            rows_raw = []
        export_enabled = bool(raw.get("export_enabled", True))
    else:
        return ExportFormulaSnapshot()
    rows: list[ExportFormulaRow] = []
    seen: set[str] = set()
    for item in rows_raw:
        if isinstance(item, ExportFormulaRow):
            key = item.key.strip()
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append(item)
            continue
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        rows.append(
            ExportFormulaRow(
                key=key,
                name=str(item.get("name") or key).strip() or key,
                expr=str(item.get("expr") or "").strip(),
                unit=str(item.get("unit") or "").strip(),
                exported=bool(item.get("exported", False)),
                error=str(item.get("error") or "").strip(),
            )
        )
    return ExportFormulaSnapshot(rows=tuple(rows), export_enabled=export_enabled)


def collect_export_computed_entries(
    specs: list[Any] | tuple[Any, ...],
    catalog_keys: list[str] | tuple[str, ...],
    *,
    export_enabled: bool,
    log_errors: bool = True,
    log_warning: Any = None,
) -> list[tuple[Any, str]]:
    """Validate and serialize exportable formula specs without accessing GUI state."""
    if not export_enabled:
        return []
    entries: list[tuple[Any, str]] = []
    for spec in specs:
        try:
            spec_json, _refs, _missing = computed_expr.build_rust_spec_json(
                spec, catalog_keys=catalog_keys
            )
            entries.append((spec, spec_json))
        except Exception as exc:  # noqa: BLE001
            if log_errors and log_warning is not None:
                log_warning("导出时跳过无效计算信号 %s：%s", spec.name, exc)
    return entries


def build_export_formula_snapshot(
    specs: list[Any] | tuple[Any, ...],
    *,
    export_enabled: bool,
    catalog_keys: list[str] | tuple[str, ...],
    error_for_key: Any = None,
    log_warning: Any = None,
) -> dict:
    """Build the plain-data snapshot consumed by :class:`ExportFormulaPanel`."""
    exported_keys = {
        spec.key
        for spec, _payload in collect_export_computed_entries(
            specs,
            catalog_keys,
            export_enabled=export_enabled,
            log_errors=False,
        )
    }
    rows: list[dict[str, str | bool]] = []
    seen: set[str] = set()
    for spec in specs:
        key = str(spec.key)
        if not key or key in seen:
            continue
        seen.add(key)
        error = ""
        if error_for_key is not None:
            error = str(error_for_key(key) or "")
        rows.append({
            "key": key,
            "name": str(spec.name or ""),
            "expr": str(spec.expr or ""),
            "unit": str(spec.unit or ""),
            "exported": key in exported_keys,
            "error": error,
        })
    return {"rows": rows, "export_enabled": bool(export_enabled)}


class ExportFormulaPanel(QFrame):
    """紧凑的导出公式列表：显示名称/表达式/单位/导出状态，支持选中后编辑或新建。"""

    edit_requested = Signal(str)
    new_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exportFormulaPanel")
        self._snapshot = ExportFormulaSnapshot()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 8)
        outer.setSpacing(5)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(5)
        self.lbl_title = QLabel("导出公式列表", self)
        self.lbl_title.setObjectName("exportFormulaTitle")
        header.addWidget(self.lbl_title, 0)
        self.lbl_count = QLabel("0", self)
        self.lbl_count.setObjectName("exportFormulaCount")
        header.addWidget(self.lbl_count, 0)
        header.addStretch(1)

        self.btn_edit = QToolButton(self)
        self.btn_edit.setObjectName("exportFormulaActionBtn")
        self.btn_edit.setFixedHeight(22)
        self.btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_edit.setEnabled(False)
        self.btn_edit.clicked.connect(self._emit_edit_selected)
        header.addWidget(self.btn_edit, 0)

        self.btn_new = QToolButton(self)
        self.btn_new.setObjectName("exportFormulaActionBtn")
        self.btn_new.setFixedHeight(22)
        self.btn_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new.clicked.connect(self._emit_new)
        header.addWidget(self.btn_new, 0)
        outer.addLayout(header)

        self.list = QListWidget(self)
        self.list.setObjectName("exportFormulaList")
        self.list.setWordWrap(True)
        self.list.setMinimumHeight(40)
        self.list.setMaximumHeight(132)
        self.list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.list.itemSelectionChanged.connect(self._sync_edit_enabled)
        self.list.itemDoubleClicked.connect(self._on_item_double_clicked)
        outer.addWidget(self.list)

        self.lbl_empty = QLabel("", self)
        self.lbl_empty.setObjectName("exportFormulaEmpty")
        self.lbl_empty.setWordWrap(True)
        outer.addWidget(self.lbl_empty)

        self._apply_static_texts()
        self.apply_theme()
        self._render_rows()

    # ------------------------------------------------------------ 公共接口 --
    def set_snapshot(self, snapshot: Any) -> None:
        """接收主窗口快照并刷新展示；内容未变化时不重建列表，避免闪烁。"""
        normalized = normalize_snapshot(snapshot)
        if normalized == self._snapshot and self.list.count() == len(normalized.rows):
            return
        selected = self.selected_key()
        self._snapshot = normalized
        self._render_rows(preserve_key=selected)

    def snapshot(self) -> ExportFormulaSnapshot:
        return self._snapshot

    def rows(self) -> list[ExportFormulaRow]:
        return list(self._snapshot.rows)

    def row_keys(self) -> list[str]:
        return [row.key for row in self._snapshot.rows]

    def row_texts(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def selected_key(self) -> str | None:
        item = self.list.currentItem()
        if item is None or not item.isSelected():
            return None
        key = str(item.data(_KEY_ROLE) or "")
        return key or None

    def select_key(self, key: str) -> bool:
        target = str(key or "")
        for i in range(self.list.count()):
            item = self.list.item(i)
            if str(item.data(_KEY_ROLE) or "") == target:
                self.list.setCurrentItem(item)
                item.setSelected(True)
                return True
        return False

    def apply_language(self) -> None:
        self._apply_static_texts()
        self._render_rows(preserve_key=self.selected_key())

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.setStyleSheet(
            f"QFrame#exportFormulaPanel {{ background: {pal.surface_header}; "
            f"border: 1px solid {pal.border}; border-radius: 6px; }}"
            f"QLabel#exportFormulaTitle {{ color: {pal.text_secondary}; "
            f"font-size: 11px; font-weight: 600; }}"
            f"QLabel#exportFormulaCount {{ color: {pal.text_muted}; "
            f"font-size: 10.5px; font-weight: 600; }}"
            f"QLabel#exportFormulaEmpty {{ color: {pal.text_muted}; font-size: 11px; }}"
            f"QListWidget#exportFormulaList {{ background: transparent; border: none; "
            f"color: {pal.text_primary}; font-family: {mono}; font-size: 10.5px; outline: 0; }}"
            f"QListWidget#exportFormulaList::item {{ padding: 3px 5px; border-radius: 4px; "
            f"color: {pal.text_primary}; }}"
            f"QListWidget#exportFormulaList::item:hover {{ background: {pal.row_hover}; }}"
            f"QListWidget#exportFormulaList::item:selected {{ background: {pal.row_selected}; "
            f"color: {pal.text_primary}; }}"
            f"QToolButton#exportFormulaActionBtn {{ padding: 0 6px; border: 1px solid {pal.border}; "
            f"border-radius: 4px; background: {pal.control}; color: {pal.text_primary}; "
            f"font-size: 10.5px; }}"
            f"QToolButton#exportFormulaActionBtn:hover {{ background: {pal.hover}; "
            f"border-color: {pal.border_hover}; }}"
            f"QToolButton#exportFormulaActionBtn:disabled {{ color: {pal.text_muted}; "
            f"background: transparent; }}"
        )

    # -------------------------------------------------------------- 内部实现 --
    def _apply_static_texts(self) -> None:
        i18n.set_text(self.lbl_title, "导出公式列表")
        i18n.set_text(self.btn_edit, "编辑")
        i18n.set_text(self.btn_new, "+ 新建")
        i18n.set_text(self.lbl_empty, "暂无导出公式 · 点击「ƒ 编辑公式」新建")
        self.btn_edit.setToolTip(i18n.tr("编辑列表中选中的公式（保留原 key 与绑定的输入信号）"))
        self.btn_new.setToolTip(i18n.tr("新建计算信号公式"))
        self.list.setToolTip(i18n.tr("单击选中公式，双击或点击「编辑」打开真实公式编辑器"))

    def _status_text(self, row: ExportFormulaRow) -> str:
        if not self._snapshot.export_enabled:
            return i18n.tr("未导出（全局开关已关闭）")
        if row.exported:
            return i18n.tr("将随导出写入")
        if row.error:
            return i18n.tr("公式无效，导出时跳过")
        return i18n.tr("未包含在导出中")

    def _render_rows(self, *, preserve_key: str | None = None) -> None:
        rows = self._snapshot.rows
        self.lbl_count.setText(str(len(rows)))
        self.list.blockSignals(True)
        try:
            self.list.clear()
            for row in rows:
                unit_part = f"  [{row.unit}]" if row.unit else ""
                status = self._status_text(row)
                item = QListWidgetItem(
                    f"ƒ {row.name}{unit_part}\n{row.expr}   ·   {status}"
                )
                item.setData(_KEY_ROLE, row.key)
                tip_lines = [f"ƒ {row.name}", f"表达式：{row.expr}"]
                if row.unit:
                    tip_lines.append(f"单位：{row.unit}")
                tip_lines.append(f"状态：{status}")
                if row.error:
                    tip_lines.append(f"提示：{row.error}")
                item.setToolTip("\n".join(tip_lines))
                self.list.addItem(item)
            if preserve_key:
                for i in range(self.list.count()):
                    if str(self.list.item(i).data(_KEY_ROLE) or "") == preserve_key:
                        self.list.setCurrentRow(i)
                        break
        finally:
            self.list.blockSignals(False)
        has_rows = bool(rows)
        self.list.setVisible(has_rows)
        self.lbl_empty.setVisible(not has_rows)
        self._sync_edit_enabled()

    def _sync_edit_enabled(self) -> None:
        self.btn_edit.setEnabled(self.selected_key() is not None)

    def _emit_edit_selected(self) -> None:
        key = self.selected_key()
        if key:
            self.edit_requested.emit(key)

    def _emit_new(self) -> None:
        self.new_requested.emit()

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        key = str(item.data(_KEY_ROLE) or "")
        if key:
            self.edit_requested.emit(key)


__all__ = [
    "ExportFormulaPanel",
    "ExportFormulaRow",
    "ExportFormulaSnapshot",
    "build_export_formula_snapshot",
    "collect_export_computed_entries",
    "normalize_snapshot",
]
