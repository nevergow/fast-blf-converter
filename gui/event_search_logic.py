#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索的纯逻辑层（不依赖 Qt 控件）。

* :class:`SearchQuery`：一次检索的全部条件，可序列化（历史 / 常用条件 / 偏好）；
* 检索范围解析（全量 / 当前视窗 / A/B 区间 / 自定义）——范围在点击「检索」时固化；
* 事件展开、CSV 导出（列名保持与旧版事件检索对话框一致，脚本可继续复用）；
* 事件定位窗口（保留前后上下文）；
* :class:`SearchStore`：检索历史与常用条件。

检索语义仍由 Rust ``PlotSession.v2_detect`` 提供，这里只负责拼规格与整理结果。
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

try:  # 脚本方式运行时 gui/ 已在 sys.path 首位
    import i18n
except ImportError:  # 作为包导入（gui.event_search_logic）
    from gui import i18n


MODE_THRESHOLD = "threshold"
MODE_STATE_CHANGE = "state_change"
MODE_EDGE = "edge"
MODES = (MODE_THRESHOLD, MODE_STATE_CHANGE, MODE_EDGE)

SCOPE_FULL = "full"
SCOPE_VIEW = "view"
SCOPE_AB = "ab"
SCOPE_CUSTOM = "custom"
SCOPES = (SCOPE_FULL, SCOPE_VIEW, SCOPE_AB, SCOPE_CUSTOM)

OPS = (("gt", ">"), ("ge", "≥"), ("lt", "<"), ("le", "≤"), ("eq", "="), ("ne", "≠"))
OP_SYMBOL = dict(OPS)
DIRECTIONS = ("rise", "fall", "either")
DEFAULT_CONTEXT_S = 10.0
MAX_HISTORY = 20
MAX_PRESETS = 50

EVENT_CSV_HEADER = (
    "index", "start_s", "end_s", "duration_s", "peak", "peak_time_s", "peak_unit",
    "samples", "mode", "signal", "from_raw", "to_raw", "from_label", "to_label",
)


# ------------------------------------------------------------------ 事件基础 --
def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def flatten_event(event: dict[str, Any]) -> dict[str, Any]:
    """把 ``v2_detect`` 的 detail 字段提到顶层，方便表格、CSV 与标注复用。"""
    item = dict(event)
    detail = item.get("detail")
    if isinstance(detail, dict):
        for key, value in detail.items():
            item.setdefault(key, value)
    return item


def event_start(event: dict[str, Any]) -> float:
    try:
        return float(event.get("start", 0.0))
    except (TypeError, ValueError):
        return 0.0


def event_end(event: dict[str, Any]) -> float:
    try:
        return float(event.get("end", event.get("start", 0.0)))
    except (TypeError, ValueError):
        return 0.0


def event_duration(event: dict[str, Any]) -> float:
    try:
        return float(event.get("duration", max(0.0, event_end(event) - event_start(event))))
    except (TypeError, ValueError):
        return max(0.0, event_end(event) - event_start(event))


def event_peak(event: dict[str, Any]) -> float | None:
    value = event.get("peak")
    return float(value) if is_number(value) else None


def state_change_text(event: dict[str, Any]) -> str:
    from_label, to_label = event.get("from_label"), event.get("to_label")
    left = str(from_label) if from_label not in (None, "") else str(event.get("from_raw", ""))
    right = str(to_label) if to_label not in (None, "") else str(event.get("to_raw", ""))
    return f"{left} → {right}"


def event_detail_text(event: dict[str, Any]) -> str:
    """把一条事件的可读摘要限制在单行，不依赖具体模式。"""
    event = flatten_event(event)
    mode = str(event.get("mode") or "")
    if mode == MODE_STATE_CHANGE:
        return state_change_text(event)
    parts: list[str] = []
    if mode:
        parts.append(mode)
    samples = event.get("samples")
    if isinstance(samples, (int, float)) and not isinstance(samples, bool):
        parts.append(i18n.tr("{n} 个采样点").format(n=int(samples)))
    return " · ".join(parts)


def annotation_default_label(event: dict[str, Any]) -> str:
    event = flatten_event(event)
    if str(event.get("mode") or "") == MODE_STATE_CHANGE:
        if event.get("from_label") not in (None, "") and event.get("to_label") not in (None, ""):
            return f"{event.get('from_label')} → {event.get('to_label')}"
    return ""


def _csv_row(event: dict[str, Any], index: int) -> dict[str, Any]:
    flat = flatten_event(event)
    return {
        "index": index,
        "start_s": event_start(flat),
        "end_s": event_end(flat),
        "duration_s": event_duration(flat),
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
    """把事件列表写为 UTF-8-SIG CSV（始终为完整结果，与表格排序/筛选无关）。"""
    target = Path(path)
    if target.suffix.lower() != ".csv":
        target = target.with_name(target.name + ".csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(EVENT_CSV_HEADER), extrasaction="ignore")
        writer.writeheader()
        for index, event in enumerate(events, start=1):
            writer.writerow(_csv_row(event, index))
    return target


def sort_events(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(events, key=lambda item: (event_start(item), event_end(item)))


# ------------------------------------------------------------------ 检索范围 --
def resolve_scope(
    scope: str,
    *,
    bounds: tuple[float, float] | None,
    view: tuple[float, float] | None,
    ab: tuple[float, float] | None,
    custom: tuple[float, float] | None = None,
) -> tuple[float, float] | None:
    """返回实际检索起止时间；全量返回数据边界（可能为 None）；无法解析返回 None。"""
    def _norm(pair: tuple[float, float] | None) -> tuple[float, float] | None:
        if pair is None:
            return None
        try:
            a, b = float(pair[0]), float(pair[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (math.isfinite(a) and math.isfinite(b)):
            return None
        return (a, b) if a <= b else (b, a)

    if scope == SCOPE_VIEW:
        return _norm(view)
    if scope == SCOPE_AB:
        return _norm(ab)
    if scope == SCOPE_CUSTOM:
        return _norm(custom)
    return _norm(bounds)


def context_window(
    start: float, end: float, context_s: float, bounds: tuple[float, float] | None
) -> tuple[float, float]:
    """事件前后各保留 ``context_s`` 秒（并夹在数据边界内）。"""
    a, b = (start, end) if start <= end else (end, start)
    pad = max(0.0, float(context_s))
    lo, hi = a - pad, b + pad
    if bounds is not None:
        lo, hi = max(bounds[0], lo), min(bounds[1], hi)
        if hi <= lo:
            lo, hi = bounds
    if hi <= lo:
        hi = lo + 1e-9
    return lo, hi


# ------------------------------------------------------------------ 检索条件 --
@dataclass(frozen=True)
class SearchQuery:
    signal: str = ""
    mode: str = MODE_THRESHOLD
    op: str = "gt"
    threshold: float = 0.0
    direction: str = "rise"
    slope: float = 1.0
    min_duration: float = 0.0
    scope: str = SCOPE_FULL
    # 实际范围；自定义范围为用户输入，视窗/AB 在选择或刷新时固化
    range: tuple[float, float] | None = None

    def validate(self) -> None:
        if not self.signal:
            raise ValueError(i18n.tr("请先选择一个信号。"))
        if self.mode not in MODES:
            raise ValueError(i18n.tr("未知的检索类型。"))
        if self.mode == MODE_EDGE and not self.slope > 0:
            raise ValueError(i18n.tr("斜率阈值必须大于 0。"))
        if self.scope != SCOPE_FULL:
            if self.range is None:
                raise ValueError(
                    i18n.tr("A/B 游标尚未放置，无法确定检索范围。")
                    if self.scope == SCOPE_AB
                    else i18n.tr("无法确定检索范围。")
                )
            if self.range[1] < self.range[0]:
                raise ValueError(i18n.tr("时间范围的结束时间不能早于开始时间。"))

    def to_spec(self, origin: float = 0.0) -> dict[str, Any]:
        """生成 ``v2_detect`` 规格；``window_*_rel`` 相对数据起点。"""
        self.validate()
        spec: dict[str, Any] = {
            "signal": self.signal,
            "mode": self.mode,
            "min_duration": float(self.min_duration),
        }
        if self.mode == MODE_THRESHOLD:
            spec["op"] = self.op
            spec["threshold"] = float(self.threshold)
        elif self.mode == MODE_EDGE:
            spec["direction"] = self.direction
            spec["slope_threshold"] = float(self.slope)
        if self.scope != SCOPE_FULL and self.range is not None:
            spec["window_start_rel"] = float(self.range[0]) - origin
            spec["window_end_rel"] = float(self.range[1]) - origin
        return spec

    def condition_key(self) -> tuple:
        """去掉范围固化时间之外的条件指纹，用于判断「条件是否已修改」。"""
        return (
            self.signal, self.mode, self.op, round(self.threshold, 9), self.direction,
            round(self.slope, 9), round(self.min_duration, 9), self.scope,
            None if self.range is None else (round(self.range[0], 9), round(self.range[1], 9)),
        )

    def summary(self, unit: str = "") -> str:
        suffix = f" {unit}" if unit else ""
        if self.mode == MODE_THRESHOLD:
            text = f"{self.signal} {OP_SYMBOL.get(self.op, self.op)} {self.threshold:g}{suffix}"
        elif self.mode == MODE_EDGE:
            names = {"rise": i18n.tr("上升沿"), "fall": i18n.tr("下降沿"), "either": i18n.tr("任一方向")}
            text = f"{self.signal} {names.get(self.direction, self.direction)} ≥ {self.slope:g}{suffix}/s"
        else:
            text = f"{self.signal} {i18n.tr('状态变化')}"
        if self.min_duration > 0:
            text += f" · ≥{self.min_duration:g}s"
        if self.scope != SCOPE_FULL and self.range is not None:
            text += f" · {self.range[0]:.3f}–{self.range[1]:.3f}s"
        return text

    def with_range(self, rng: tuple[float, float] | None) -> "SearchQuery":
        return replace(self, range=rng)

    def to_dict(self, *, with_range: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "signal": self.signal, "mode": self.mode, "op": self.op,
            "threshold": self.threshold, "direction": self.direction,
            "slope": self.slope, "min_duration": self.min_duration, "scope": self.scope,
        }
        if with_range and self.range is not None:
            data["range"] = [self.range[0], self.range[1]]
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "SearchQuery":
        if not isinstance(raw, dict):
            return cls()

        def num(key: str, default: float) -> float:
            value = raw.get(key, default)
            return float(value) if is_number(value) else default

        mode = str(raw.get("mode") or MODE_THRESHOLD)
        scope = str(raw.get("scope") or SCOPE_FULL)
        op = str(raw.get("op") or "gt")
        direction = str(raw.get("direction") or "rise")
        rng = raw.get("range")
        parsed: tuple[float, float] | None = None
        if isinstance(rng, (list, tuple)) and len(rng) == 2 and all(is_number(v) for v in rng):
            parsed = (float(rng[0]), float(rng[1]))
        return cls(
            signal=str(raw.get("signal") or ""),
            mode=mode if mode in MODES else MODE_THRESHOLD,
            op=op if op in OP_SYMBOL else "gt",
            threshold=num("threshold", 0.0),
            direction=direction if direction in DIRECTIONS else "rise",
            slope=max(num("slope", 1.0), 0.0),
            min_duration=max(num("min_duration", 0.0), 0.0),
            scope=scope if scope in SCOPES else SCOPE_FULL,
            range=parsed,
        )


# ------------------------------------------------------------------ 历史/常用 --
@dataclass
class SearchStore:
    """检索历史（最近优先、去重）与按名称保存的常用条件。"""

    history: list[dict[str, Any]] = field(default_factory=list)
    presets: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add_history(self, query: SearchQuery) -> None:
        # 历史只记录条件；视窗/AB 范围随当时画面变化，复用时重新解析，不保存固化时间
        entry = query.to_dict(with_range=query.scope == SCOPE_CUSTOM)
        self.history = [item for item in self.history if item != entry]
        self.history.insert(0, entry)
        del self.history[MAX_HISTORY:]

    def history_queries(self) -> list[SearchQuery]:
        return [SearchQuery.from_dict(item) for item in self.history]

    def save_preset(self, name: str, query: SearchQuery) -> bool:
        key = str(name or "").strip()
        if not key:
            return False
        if key not in self.presets and len(self.presets) >= MAX_PRESETS:
            return False
        self.presets[key] = query.to_dict(with_range=query.scope == SCOPE_CUSTOM)
        return True

    def delete_preset(self, name: str) -> bool:
        return self.presets.pop(name, None) is not None

    def clear_history(self) -> None:
        self.history = []

    def to_payload(self) -> dict[str, Any]:
        return {"history": list(self.history), "presets": dict(self.presets)}

    @classmethod
    def from_payload(cls, raw: Any) -> "SearchStore":
        store = cls()
        if not isinstance(raw, dict):
            return store
        history = raw.get("history")
        if isinstance(history, list):
            store.history = [item for item in history if isinstance(item, dict)][:MAX_HISTORY]
        presets = raw.get("presets")
        if isinstance(presets, dict):
            store.presets = {
                str(name): item for name, item in list(presets.items())[:MAX_PRESETS]
                if isinstance(item, dict)
            }
        return store


__all__ = [
    "DEFAULT_CONTEXT_S", "EVENT_CSV_HEADER", "MODES", "MODE_EDGE", "MODE_STATE_CHANGE",
    "MODE_THRESHOLD", "OPS", "SCOPES", "SCOPE_AB", "SCOPE_CUSTOM", "SCOPE_FULL",
    "SCOPE_VIEW", "SearchQuery", "SearchStore", "annotation_default_label",
    "context_window", "event_detail_text", "event_duration", "event_end", "event_peak",
    "event_start", "flatten_event", "is_number", "resolve_scope", "sort_events",
    "state_change_text", "write_events_csv",
]
