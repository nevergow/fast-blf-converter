#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索：后台执行器与结果表模型。

* :class:`EventSearchRunner` 把 ``PlotSession.v2_detect``（Rust 侧已释放 GIL）放进
  ``QThreadPool``，用递增令牌丢弃过期结果，旧结果不会覆盖新结果。核心调用本身
  无法被中途打断，「取消」表示立即放弃该次结果并解除界面等待。
* :class:`EventResultModel` / :class:`EventSortProxy`：虚拟化结果表，完整结果都能
  显示与排序，不再截断为前 500 条。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from PySide6.QtCore import (
    QAbstractTableModel, QModelIndex, QObject, QRunnable, QSortFilterProxyModel,
    Qt, QThreadPool, Signal, Slot,
)

try:
    import event_search_logic as logic
    import i18n
except ImportError:
    from gui import event_search_logic as logic, i18n


# ---------------------------------------------------------------- 后台执行 --
class _DetectJob(QRunnable):
    def __init__(self, token: int, session: Any, spec_json: str, reply: Signal) -> None:
        super().__init__()
        self.token, self.session, self.spec_json, self.reply = token, session, spec_json, reply

    def run(self) -> None:
        events: list[dict[str, Any]] | None = None
        error: str | None = None
        try:
            raw = self.session.v2_detect(self.spec_json)
            events = [logic.flatten_event(item) for item in (raw or []) if isinstance(item, dict)]
        except Exception as exc:  # noqa: BLE001 - 核心/JSON 错误统一回到界面提示
            error = str(exc)
        try:
            self.reply.emit((self.token, events, error))
        except RuntimeError:  # 窗口已销毁时静默丢弃
            pass


class EventSearchRunner(QObject):
    """每次 :meth:`start` 返回新令牌；只有最新且未取消的令牌会发出结果信号。"""

    finished = Signal(int, object)   # token, 已排序事件列表
    failed = Signal(int, str)        # token, 错误文案
    _reply = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._token = 0
        self._active: int | None = None
        self.discarded = 0
        self._reply.connect(self._accept, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._active is not None

    @property
    def token(self) -> int:
        return self._token

    def start(self, session: Any, spec: dict[str, Any]) -> int:
        self._token += 1
        self._active = self._token
        spec_json = json.dumps(spec, ensure_ascii=False)
        QThreadPool.globalInstance().start(_DetectJob(self._token, session, spec_json, self._reply))
        return self._token

    def cancel(self) -> None:
        """放弃当前检索：即使后台随后完成，结果也会被丢弃。"""
        self._active = None

    @Slot(object)
    def _accept(self, reply: Any) -> None:
        token, events, error = reply
        if token != self._active:
            self.discarded += 1
            return
        self._active = None
        if error is not None:
            self.failed.emit(token, error)
        else:
            self.finished.emit(token, logic.sort_events(events or []))


# ---------------------------------------------------------------- 结果模型 --
COL_INDEX, COL_START, COL_END, COL_DURATION = "index", "start", "end", "duration"
COL_PEAK, COL_PEAK_TIME, COL_SAMPLES = "peak", "peak_time", "samples"
COL_CHANGE, COL_NOTE = "change", "note"

_HEADERS = {
    COL_INDEX: "#", COL_START: "开始 (s)", COL_END: "结束 (s)", COL_DURATION: "持续 (s)",
    COL_PEAK: "峰值 / 数值", COL_PEAK_TIME: "峰值时刻 (s)", COL_SAMPLES: "采样点",
    COL_CHANGE: "状态变化", COL_NOTE: "标注",
}


def columns_for(mode: str) -> tuple[str, ...]:
    if mode == logic.MODE_STATE_CHANGE:
        return (COL_INDEX, COL_START, COL_DURATION, COL_CHANGE, COL_NOTE)
    return (COL_INDEX, COL_START, COL_END, COL_DURATION, COL_PEAK, COL_PEAK_TIME,
            COL_SAMPLES, COL_NOTE)


class EventResultModel(QAbstractTableModel):
    SORT_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._events: list[dict[str, Any]] = []
        self._columns: tuple[str, ...] = columns_for(logic.MODE_THRESHOLD)
        self._annotated: Callable[[dict[str, Any]], bool] | None = None

    # -- 数据 --
    def set_events(self, events: list[dict[str, Any]], mode: str) -> None:
        self.beginResetModel()
        self._events = list(events)
        self._columns = columns_for(mode)
        self.endResetModel()

    def set_annotation_checker(self, checker: Callable[[dict[str, Any]], bool] | None) -> None:
        self._annotated = checker

    def refresh_annotations(self) -> None:
        if self._events and COL_NOTE in self._columns:
            col = self._columns.index(COL_NOTE)
            self.dataChanged.emit(self.index(0, col), self.index(len(self._events) - 1, col))

    def events(self) -> list[dict[str, Any]]:
        return self._events

    def event_at(self, row: int) -> dict[str, Any] | None:
        return self._events[row] if 0 <= row < len(self._events) else None

    def column_key(self, column: int) -> str:
        return self._columns[column] if 0 <= column < len(self._columns) else ""

    # -- Qt 接口 --
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._events)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation != Qt.Orientation.Horizontal or not (0 <= section < len(self._columns)):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return i18n.tr(_HEADERS[self._columns[section]])
        return None

    def _value(self, event: dict[str, Any], row: int, key: str) -> Any:
        if key == COL_INDEX:
            return row + 1
        if key == COL_START:
            return logic.event_start(event)
        if key == COL_END:
            return logic.event_end(event)
        if key == COL_DURATION:
            return logic.event_duration(event)
        if key == COL_PEAK:
            return logic.event_peak(event)
        if key == COL_PEAK_TIME:
            value = event.get("peak_time")
            return float(value) if logic.is_number(value) else None
        if key == COL_SAMPLES:
            value = event.get("samples")
            return int(value) if logic.is_number(value) else None
        if key == COL_CHANGE:
            return logic.state_change_text(event)
        if key == COL_NOTE:
            return bool(self._annotated(event)) if self._annotated else False
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._events)):
            return None
        key = self._columns[index.column()]
        value = self._value(self._events[index.row()], index.row(), key)
        if role == self.SORT_ROLE:
            return (value is None, value if value is not None else 0)
        if role == Qt.ItemDataRole.DisplayRole:
            if value is None:
                return ""
            if key in (COL_START, COL_END, COL_DURATION, COL_PEAK_TIME):
                return f"{value:.3f}"
            if key == COL_PEAK:
                return f"{value:.6g}"
            if key == COL_NOTE:
                return "✓" if value else ""
            return str(value)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key in (COL_CHANGE,):
                return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if key == COL_NOTE:
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None


class EventSortProxy(QSortFilterProxyModel):
    """按数值而不是字符串排序；原始行号在 ``mapToSource`` 后即时间序号。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setSortRole(EventResultModel.SORT_ROLE)

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:  # noqa: N802
        a = left.data(EventResultModel.SORT_ROLE)
        b = right.data(EventResultModel.SORT_ROLE)
        try:
            if a != b:
                return a < b
        except TypeError:
            pass
        return left.row() < right.row()


__all__ = ["EventResultModel", "EventSearchRunner", "EventSortProxy", "columns_for"]
