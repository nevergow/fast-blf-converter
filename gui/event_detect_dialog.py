#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索对话框。

把 Rust 侧的 ``PlotSession.v2_detect`` 条件检索能力接到图形界面：
阈值比较、状态变化、边沿/斜率三种模式，可选时间窗与最短持续时间。
结果是一张可筛选的列表，双击或点击按钮可跳转并高亮，也能导出 CSV、
或者把某条事件直接存成事件标注。

本模块只依赖 Qt、i18n 与 event_annotations，不直接引用主窗口。
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:  # 脚本方式运行时 gui/ 已在 sys.path 首位
    import i18n
    from event_annotations import AnnotationEditDialog
except ImportError:  # 作为包导入（gui.event_detect_dialog）
    from gui import i18n
    from gui.event_annotations import AnnotationEditDialog


MAX_VISIBLE_EVENTS = 500
EVENT_CSV_HEADER = (
    "index",
    "start_s",
    "end_s",
    "duration_s",
    "peak",
    "peak_time_s",
    "peak_unit",
    "samples",
    "mode",
    "signal",
    "from_raw",
    "to_raw",
    "from_label",
    "to_label",
)
_OP_CHOICES = (
    (">", "gt"),
    ("≥", "ge"),
    ("<", "lt"),
    ("≤", "le"),
    ("=", "eq"),
    ("≠", "ne"),
)
_DIRECTION_CHOICES = (
    ("上升沿", "rise"),
    ("下降沿", "fall"),
    ("任一方向", "either"),
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _event_start(event: dict[str, Any]) -> float:
    try:
        return float(event.get("start", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _event_end(event: dict[str, Any]) -> float:
    try:
        return float(event.get("end", event.get("start", 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _flatten_event(event: dict[str, Any]) -> dict[str, Any]:
    """把 ``v2_detect`` 的 detail 字段提到顶层，方便表格、CSV 与标注复用。"""
    item = dict(event)
    detail = item.get("detail")
    if isinstance(detail, dict):
        for key, value in detail.items():
            item.setdefault(key, value)
    return item


def event_detail_text(event: dict[str, Any]) -> str:
    """把一条事件的可读摘要限制在单行，不依赖具体模式。"""
    event = _flatten_event(event)
    mode = str(event.get("mode") or "")
    if mode == "state_change":
        from_label = event.get("from_label")
        to_label = event.get("to_label")
        from_text = str(from_label) if from_label not in (None, "") else str(event.get("from_raw", ""))
        to_text = str(to_label) if to_label not in (None, "") else str(event.get("to_raw", ""))
        return f"{from_text} → {to_text}"
    parts: list[str] = []
    if mode:
        parts.append(mode)
    samples = event.get("samples")
    if isinstance(samples, (int, float)) and not isinstance(samples, bool):
        parts.append(i18n.tr("{n} 个采样点").format(n=int(samples)))
    return " · ".join(parts)


def _event_peak(event: dict[str, Any]) -> float | None:
    value = event.get("peak")
    return float(value) if _is_number(value) else None


def _format_peak(event: dict[str, Any]) -> str:
    peak = _event_peak(event)
    return "" if peak is None else f"{peak:.6g}"


def _event_csv_row(event: dict[str, Any], index: int) -> dict[str, Any]:
    flat = _flatten_event(event)
    start = _event_start(flat)
    end = _event_end(flat)
    try:
        duration = float(flat.get("duration", max(0.0, end - start)))
    except (TypeError, ValueError):
        duration = max(0.0, end - start)
    return {
        "index": index,
        "start_s": start,
        "end_s": end,
        "duration_s": duration,
        "peak": flat.get("peak", ""),
        "peak_time_s": flat.get("peak_time", ""),
        "peak_unit": flat.get("peak_unit", ""),
        "samples": flat.get("samples", ""),
        "mode": flat.get("mode", ""),
        "signal": flat.get("signal", ""),
        "from_raw": flat.get("from_raw", ""),
        "to_raw": flat.get("to_raw", ""),
        "from_label": flat.get("from_label", ""),
        "to_label": flat.get("to_label", ""),
    }


def write_events_csv(path: str | Path, events: Iterable[dict[str, Any]]) -> Path:
    """把事件列表写为 UTF-8-SIG CSV；列名固定，便于脚本复用。"""
    target = Path(path)
    if target.suffix.lower() != ".csv":
        target = target.with_name(target.name + ".csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(EVENT_CSV_HEADER), extrasaction="ignore")
        writer.writeheader()
        for index, event in enumerate(events, start=1):
            writer.writerow(_event_csv_row(event, index))
    return target


class EventSearchDialog(QDialog):
    """条件事件检索窗口。

    ``chosen_action`` 在关闭后为 ``"jump"``（用户要求跳转）或 ``None``；
    ``chosen_event`` 是对应的 v2_detect 返回字典。添加标注会直接写入传入的
    ``annotation_store``，无需关闭窗口。
    """

    def __init__(
        self,
        session: Any,
        parent: QWidget | None = None,
        *,
        annotation_store: Any = None,
        current_window: tuple[float, float] | None = None,
        preferred_signal: str | None = None,
        quiet_dialogs: bool = False,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._annotation_store = annotation_store
        self._quiet_dialogs = quiet_dialogs
        self._events: list[dict[str, Any]] = []
        self._signals: list[dict[str, Any]] = []
        self._bounds = self._read_bounds()
        self.chosen_event: dict[str, Any] | None = None
        self.chosen_action: str | None = None
        self.last_export_path: Path | None = None
        self.setWindowTitle(i18n.tr("事件检索"))
        self.setMinimumWidth(820)
        self.resize(980, 640)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.signal_combo = QComboBox()
        self.signal_combo.setMinimumWidth(360)
        self.signal_combo.currentIndexChanged.connect(self._sync_unit_hint)
        form.addRow(i18n.tr("信号"), self.signal_combo)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem(i18n.tr("阈值 / 比较"), "threshold")
        self.mode_combo.addItem(i18n.tr("状态变化"), "state_change")
        self.mode_combo.addItem(i18n.tr("边沿 / 斜率"), "edge")
        self.mode_combo.currentIndexChanged.connect(self._sync_mode_fields)
        form.addRow(i18n.tr("检索模式"), self.mode_combo)
        layout.addLayout(form)

        self.mode_stack = QStackedWidget()
        self.mode_stack.addWidget(self._build_threshold_page())
        self.mode_stack.addWidget(self._build_state_change_page())
        self.mode_stack.addWidget(self._build_edge_page())
        layout.addWidget(self.mode_stack)

        options = QFormLayout()
        self.duration_spin = _seconds_spin(0.0)
        self.duration_spin.setToolTip(
            i18n.tr("阈值/边沿模式：满足条件的持续时间至少要达到该值。\n状态变化模式：新状态至少保持该时长才计入。")
        )
        options.addRow(i18n.tr("最短持续时间 (s)"), self.duration_spin)
        layout.addLayout(options)

        window_row = QHBoxLayout()
        self.window_check = QCheckBox(i18n.tr("限定时间范围"))
        self.window_check.toggled.connect(self._sync_window_fields)
        window_row.addWidget(self.window_check)
        window_row.addWidget(QLabel(i18n.tr("从")))
        self.window_start_spin = _seconds_spin(0.0)
        self.window_start_spin.setMinimumWidth(150)
        window_row.addWidget(self.window_start_spin)
        window_row.addWidget(QLabel(i18n.tr("到")))
        self.window_end_spin = _seconds_spin(1.0)
        self.window_end_spin.setMinimumWidth(150)
        window_row.addWidget(self.window_end_spin)
        window_row.addWidget(QLabel(i18n.tr("秒（使用数据自身时间）")))
        window_row.addStretch(1)
        layout.addLayout(window_row)
        if current_window and len(current_window) == 2:
            try:
                w0, w1 = sorted((float(current_window[0]), float(current_window[1])))
                self.window_start_spin.setValue(w0)
                self.window_end_spin.setValue(w1)
            except (TypeError, ValueError):
                pass
        elif self._bounds is not None:
            self.window_start_spin.setValue(self._bounds[0])
            self.window_end_spin.setValue(self._bounds[1])

        action_row = QHBoxLayout()
        self.search_btn = QPushButton(i18n.tr("开始检索"))
        self.search_btn.setDefault(True)
        self.search_btn.clicked.connect(self.run_search)
        action_row.addWidget(self.search_btn)
        action_row.addStretch(1)
        self.export_btn = QPushButton(i18n.tr("导出 CSV…"))
        self.export_btn.clicked.connect(self._export_csv)
        self.export_btn.setEnabled(False)
        action_row.addWidget(self.export_btn)
        layout.addLayout(action_row)

        self.status_label = QLabel(i18n.tr("选择信号和条件，然后点击「开始检索」。"))
        self.status_label.setObjectName("eventSearchStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.result_table = QTableWidget(0, 6)
        self.result_table.setObjectName("eventSearchTable")
        self.result_table.setHorizontalHeaderLabels(
            [
                "#",
                i18n.tr("开始 (s)"),
                i18n.tr("结束 (s)"),
                i18n.tr("持续 (s)"),
                i18n.tr("峰值 / 数值"),
                i18n.tr("详情"),
            ]
        )
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.result_table.setAlternatingRowColors(True)
        self.result_table.verticalHeader().setVisible(False)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.result_table.itemSelectionChanged.connect(self._sync_buttons)
        self.result_table.cellDoubleClicked.connect(lambda *_: self._accept_selected())
        layout.addWidget(self.result_table, 1)

        footer = QHBoxLayout()
        self.annotate_btn = QPushButton(i18n.tr("为所选添加标注…"))
        self.annotate_btn.clicked.connect(self._annotate_selected)
        self.annotate_btn.setEnabled(False)
        self.jump_btn = QPushButton(i18n.tr("跳转并高亮"))
        self.jump_btn.clicked.connect(self._accept_selected)
        self.jump_btn.setEnabled(False)
        close_btn = QPushButton(i18n.tr("关闭"))
        close_btn.clicked.connect(self.reject)
        footer.addWidget(self.annotate_btn)
        footer.addWidget(self.jump_btn)
        footer.addStretch(1)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

        self._load_signals(preferred_signal)
        self._sync_mode_fields()
        self._sync_window_fields()
        self._sync_buttons()

    # ---- 构建 ----
    def _build_threshold_page(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.op_combo = QComboBox()
        for label, value in _OP_CHOICES:
            self.op_combo.addItem(label, value)
        row.addWidget(self.op_combo)
        self.threshold_spin = _value_spin()
        self.threshold_spin.setMinimumWidth(180)
        row.addWidget(self.threshold_spin)
        self.threshold_unit_label = QLabel("")
        row.addWidget(self.threshold_unit_label)
        row.addStretch(1)
        form.addRow(i18n.tr("条件"), row)
        hint = QLabel(i18n.tr("连续满足条件的一段采样记为一条事件。可设置最短持续时间过滤抖动。"))
        hint.setWordWrap(True)
        form.addRow("", hint)
        return page

    def _build_state_change_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(
            i18n.tr("记录信号的值或枚举状态发生变化的时刻；每条事件给出变化前后的值。")
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return page

    def _build_edge_page(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.direction_combo = QComboBox()
        for label, value in _DIRECTION_CHOICES:
            self.direction_combo.addItem(i18n.tr(label), value)
        form.addRow(i18n.tr("方向"), self.direction_combo)
        slope_row = QHBoxLayout()
        self.slope_spin = _value_spin()
        self.slope_spin.setMinimum(0.0)
        self.slope_spin.setValue(1.0)
        self.slope_spin.setMinimumWidth(180)
        slope_row.addWidget(self.slope_spin)
        self.slope_unit_label = QLabel("")
        slope_row.addWidget(self.slope_unit_label)
        slope_row.addStretch(1)
        form.addRow(i18n.tr("斜率阈值"), slope_row)
        hint = QLabel(i18n.tr("斜率单位：信号单位 / 秒。相邻采样间隔超过阈值的区段记为一条事件。"))
        hint.setWordWrap(True)
        form.addRow("", hint)
        return page

    def _load_signals(self, preferred_signal: str | None) -> None:
        try:
            info = self._session.info()
        except Exception:
            info = {}
        signals = info.get("signals") if isinstance(info, dict) else None
        seen: set[str] = set()
        for item in signals or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            self._signals.append(item)
            label = self._signal_label(item)
            self.signal_combo.addItem(label, key)
        if not self._signals:
            self.status_label.setText(i18n.tr("当前没有可检索的信号，请先加载日志并选择信号。"))
            self.search_btn.setEnabled(False)
            return
        target = preferred_signal
        if not target:
            target = str(self.signal_combo.currentData() or "")
        index = self.signal_combo.findData(target)
        if index >= 0:
            self.signal_combo.setCurrentIndex(index)
        self._sync_unit_hint()

    @staticmethod
    def _signal_label(item: dict[str, Any]) -> str:
        channel = str(item.get("channel") or "")
        message = str(item.get("message") or "")
        signal = str(item.get("signal") or item.get("key") or "")
        parts = [part for part in (channel, message, signal) if part]
        return " / ".join(parts) if parts else str(item.get("key") or "")

    def _current_signal(self) -> dict[str, Any] | None:
        index = self.signal_combo.currentIndex()
        if 0 <= index < len(self._signals):
            return self._signals[index]
        return None

    def _sync_unit_hint(self, *_args: Any) -> None:
        item = self._current_signal()
        unit = str(item.get("unit") or "") if item else ""
        self.threshold_unit_label.setText(unit)
        self.slope_unit_label.setText((unit + " / s") if unit else i18n.tr("单位 / 秒"))

    def _sync_mode_fields(self, *_args: Any) -> None:
        mode = str(self.mode_combo.currentData() or "threshold")
        index = {"threshold": 0, "state_change": 1, "edge": 2}.get(mode, 0)
        self.mode_stack.setCurrentIndex(index)

    def _sync_window_fields(self, *_args: Any) -> None:
        enabled = self.window_check.isChecked()
        self.window_start_spin.setEnabled(enabled)
        self.window_end_spin.setEnabled(enabled)

    def _sync_buttons(self) -> None:
        has_events = bool(self._events)
        has_selection = self.selected_event() is not None
        self.export_btn.setEnabled(has_events)
        self.jump_btn.setEnabled(has_selection)
        self.annotate_btn.setEnabled(has_selection and self._annotation_store is not None)

    # ---- 检索 ----
    def _read_bounds(self) -> tuple[float, float] | None:
        try:
            bounds = self._session.time_bounds()
            if isinstance(bounds, dict):
                a = float(bounds.get("t_min", 0.0))
                b = float(bounds.get("t_max", a))
                if math.isfinite(a) and math.isfinite(b):
                    return (a, b) if b >= a else (b, a)
        except Exception:
            pass
        return None

    def build_spec(self) -> dict[str, Any]:
        """按当前控件值生成 v2_detect 的 JSON 规格（不含序列化）。"""
        key = str(self.signal_combo.currentData() or "")
        if not key:
            raise ValueError(i18n.tr("请先选择一个信号。"))
        mode = str(self.mode_combo.currentData() or "threshold")
        spec: dict[str, Any] = {
            "signal": key,
            "mode": mode,
            "min_duration": float(self.duration_spin.value()),
        }
        if mode == "threshold":
            spec["op"] = str(self.op_combo.currentData() or "gt")
            spec["threshold"] = float(self.threshold_spin.value())
        elif mode == "edge":
            spec["direction"] = str(self.direction_combo.currentData() or "rise")
            slope = float(self.slope_spin.value())
            if not slope > 0:
                raise ValueError(i18n.tr("斜率阈值必须大于 0。"))
            spec["slope_threshold"] = slope
        if self.window_check.isChecked():
            start = float(self.window_start_spin.value())
            end = float(self.window_end_spin.value())
            if end < start:
                raise ValueError(i18n.tr("时间范围的结束时间不能早于开始时间。"))
            origin = self._bounds[0] if self._bounds is not None else 0.0
            # v2_detect 的 window_*_rel 相对数据起点（meta.t_min）。
            spec["window_start_rel"] = start - origin
            spec["window_end_rel"] = end - origin
        return spec

    def _show_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setProperty("error", bool(error))
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.status_label.setToolTip(text)

    def run_search(self) -> list[dict[str, Any]]:
        """执行检索并刷新表格；返回完整事件列表（可被后续导出复用）。"""
        try:
            spec = self.build_spec()
        except ValueError as exc:
            self._events = []
            self._populate_table()
            self._show_status(str(exc), error=True)
            return []
        self._show_status(i18n.tr("正在检索…"))
        QApplication.processEvents()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self._session.v2_detect(json.dumps(spec, ensure_ascii=False))
            events = [_flatten_event(item) for item in (result or []) if isinstance(item, dict)]
        except Exception as exc:  # noqa: BLE001 - 任何核心/JSON 错误都转为界面提示
            self._events = []
            self._populate_table()
            self._show_status(i18n.tr("事件检索失败：{detail}").format(detail=exc), error=True)
            return []
        finally:
            QApplication.restoreOverrideCursor()
        events.sort(key=lambda item: (_event_start(item), _event_end(item)))
        self._events = events
        self._populate_table()
        if events:
            total = len(events)
            if total > MAX_VISIBLE_EVENTS:
                self._show_status(
                    i18n.tr("共 {total} 条事件，表格显示前 {shown} 条；导出 CSV 包含全部。").format(
                        total=total, shown=MAX_VISIBLE_EVENTS
                    )
                )
            else:
                self._show_status(i18n.tr("共 {total} 条事件。").format(total=total))
        else:
            self._show_status(i18n.tr("没有符合条件的事件。"))
        return events

    def _populate_table(self) -> None:
        visible = self._events[:MAX_VISIBLE_EVENTS]
        self.result_table.blockSignals(True)
        self.result_table.clearContents()
        self.result_table.setRowCount(len(visible))
        for row, event in enumerate(visible):
            start = _event_start(event)
            end = _event_end(event)
            duration = float(event.get("duration", max(0.0, end - start)) or 0.0)
            values = [
                str(row + 1),
                f"{start:.3f}",
                f"{end:.3f}",
                f"{duration:.3f}",
                _format_peak(event),
                event_detail_text(event),
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column in (1, 2, 3, 4):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.result_table.setItem(row, column, item)
        self.result_table.blockSignals(False)
        if visible:
            self.result_table.selectRow(0)
        self._sync_buttons()

    def selected_event(self) -> dict[str, Any] | None:
        rows = self.result_table.selectionModel().selectedRows()
        if not rows:
            current = self.result_table.currentRow()
            row = current if current >= 0 else -1
        else:
            row = rows[0].row()
        if 0 <= row < min(len(self._events), MAX_VISIBLE_EVENTS):
            return self._events[row]
        return None

    # ---- 动作 ----
    def _accept_selected(self) -> None:
        event = self.selected_event()
        if event is None:
            return
        self.chosen_event = event
        self.chosen_action = "jump"
        self.accept()

    def _annotate_selected(self) -> None:
        event = self.selected_event()
        store = self._annotation_store
        if event is None or store is None:
            return
        default_label = ""
        if str(event.get("mode") or "") == "state_change":
            from_label = event.get("from_label")
            to_label = event.get("to_label")
            if from_label not in (None, "") and to_label not in (None, ""):
                default_label = f"{from_label} → {to_label}"
        dialog = AnnotationEditDialog(
            self,
            start=_event_start(event),
            end=max(_event_start(event), _event_end(event)),
            label=default_label,
            peak=_event_peak(event),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        annotation = dialog.annotation()
        if annotation is None:
            return
        try:
            store.add(annotation)
        except ValueError as exc:
            self._show_status(str(exc), error=True)
            return
        self._show_status(
            i18n.tr("已添加事件标注：{label}").format(label=annotation.display_label)
        )

    def _export_csv(self) -> None:
        if not self._events:
            return
        default_path = "events.csv"
        path, _ = QFileDialog.getSaveFileName(
            self,
            i18n.tr("导出事件检索结果"),
            default_path,
            i18n.tr("CSV 文件 (*.csv)"),
        )
        if not path:
            return
        try:
            saved = write_events_csv(path, self._events)
        except OSError as exc:
            self._show_status(i18n.tr("导出失败：{detail}").format(detail=exc), error=True)
            return
        self.last_export_path = saved
        self._show_status(i18n.tr("已导出 {n} 条事件到：{path}").format(n=len(self._events), path=saved))


def _seconds_spin(value: float) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setDecimals(3)
    spin.setRange(-1.0e12, 1.0e12)
    spin.setSingleStep(0.1)
    spin.setSuffix(" s")
    spin.setKeyboardTracking(False)
    spin.setValue(float(value))
    return spin


def _value_spin() -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setDecimals(4)
    spin.setRange(-1.0e15, 1.0e15)
    spin.setSingleStep(0.1)
    spin.setKeyboardTracking(False)
    return spin


__all__ = [
    "EVENT_CSV_HEADER",
    "EventSearchDialog",
    "MAX_VISIBLE_EVENTS",
    "event_detail_text",
    "write_events_csv",
]
