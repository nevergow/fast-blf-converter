#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step 18：基于 ``PlotSession`` 的预览窗口（``gui/plot_view.py``）。

设计要点（与 ``docs/INTERFACE.md`` §1.4 / §5 第 17–20 条一一对应）：

* **唯一数据通道**：窗口持有 ``fast_blf_core.PlotSession``。可见窗口的数据只在
  "窗口变化"时调用一次 ``session.view(t0, t1, width_px)``，返回的数组缓存在
  :class:`PlotCanvas` 里；``paintEvent`` 只读缓存，**绝不访问内核**。
* **恒定绘制量**：``view()`` 每信号最多返回 ``width_px`` 个桶；画布再把桶几何
  缓存成 ``QPainterPath`` / ``QPolygonF``，十字线和图例高亮只触发 ``update()``。
  因此单帧成本是 O(可见信号 × 画布宽度)，与文件里有多少采样点无关。
* **粗粒度交互**：滚轮 / 拖动期间用 ``width_px=400`` 取数，松手 / 停手后用实际
  像素宽度再取一次精化；模式切换和时间口径切换是纯布局 / 纯显示层变化，不取数。
* **三种显示模式**：车道（默认）/ 多 Y 轴叠加 / 单 Y 轴。
* **每信号样式**：颜色（QColorDialog）、线型（折线 / 阶梯 / 散点）、可见性。
* **单复选框全选**：面板顶部只有一个三态 ``QCheckBox``，没有"全选/全不选/反选"
  三个按钮；三态口径 = 全部信号行（与名字过滤无关）。
* **缓存超额**：不弹模态错误框；在窗口内显示红色内联横幅 + 三个动作按钮。

本模块不 import ``fast_blf_core``：会话对象由 ``gui/main.py`` 的 Worker 线程创建
后注入，保证打开会话 / 建缓存都不在 GUI 线程里阻塞。
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath,
    QPen, QPixmap, QPolygonF, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
    QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QToolButton, QVBoxLayout, QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore

#: 时间格式下拉（与 ``gui/main.py`` 的 ``TIME_FORMAT_CHOICES`` 同构；main 会传入权威副本）。
TIME_FORMAT_CHOICES: list[tuple[str, str]] = [
    ("相对时间（秒）", "relative_s"),
    ("相对时间（毫秒）", "relative_ms"),
    ("绝对时间（日期 时间）", "absolute"),
    ("Unix 时间戳（秒）", "unix_s"),
]

#: 三种显示模式（B1/B2/B3）。
DISPLAY_MODES: list[tuple[str, str]] = [
    ("车道（每信号一行）", "lanes"),
    ("多 Y 轴叠加", "multi_axis"),
    ("单 Y 轴", "single_axis"),
]

#: 每信号线型（C2）。
LINE_STYLES: list[tuple[str, str]] = [
    ("折线", "line"),
    ("阶梯（ZOH）", "step"),
    ("散点", "scatter"),
]
LINE_STYLE_LABELS = {value: label for label, value in LINE_STYLES}

#: 兼容常量（实际配色随深/浅主题从 ``theme_tokens.current().series_palette`` 读取）。
PALETTE: list[str] = list(theme_tokens.DARK_PALETTE.series_palette)

#: 几何常量。
AXIS_WIDTH = 66
TICK_COUNT = 5
MEAN_ALPHA = 120
LANE_MIN_HEIGHT = 52.0
LANE_LEFT = 178.0
PLOT_TOP = 32.0
PLOT_BOTTOM = 36.0
COARSE_WIDTH = 400
MIN_SPAN_RATIO = 1e-6
MAX_FETCH_WIDTH = 4000

_ABS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?$")

#: 关闭预览时若后台 ``add_signals`` 还没跑完，先脱离父对象并在这里保活，
#: 避免 QThread 在窗口销毁后被 C++ 析构（等待太久又会卡住关闭按钮）。
_ORPHAN_WORKERS: set = set()


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
#: 历史默认色板（用于把旧版 preview_view.v1 里的默认色平滑升级到当前主题的 Tableau 10 色板，
#: 用户手动挑选的自定义颜色不受影响）。
_LEGACY_DEFAULT_PALETTES: tuple[tuple[str, ...], ...] = (
    ("#4FC3F7", "#FFB74D", "#81C784", "#E57373", "#BA68C8", "#4DD0E1",
     "#FFD54F", "#F06292", "#AED581", "#FF8A65", "#7986CB", "#A1887F"),
    ("#38BDF8", "#FBBF24", "#34D399", "#F87171", "#A78BFA", "#22D3EE",
     "#FB923C", "#F472B6", "#A3E635", "#60A5FA", "#E879F9", "#94A3B8"),
)


def _remap_theme_color(color: str) -> str:
    """若 ``color`` 属于内置默认色板，则映射到当前主题（Light/Dark）的对应 Tableau 10 槽位。"""
    key = str(color or "").strip().lower()
    target = theme_tokens.current().series_palette
    for pal in (theme_tokens.LIGHT_PALETTE.series_palette,
                theme_tokens.DARK_PALETTE.series_palette,
                *_LEGACY_DEFAULT_PALETTES):
        for idx, candidate in enumerate(pal):
            if candidate.lower() == key:
                return target[idx % len(target)]
    return color


def series_color(index: int) -> str:
    """按当前主题（Dark/Light）取高对比曲线色。"""
    palette = theme_tokens.current().series_palette
    return palette[int(index) % len(palette)]


def _fmt_num(value, digits: int = 4) -> str:
    """紧凑数值显示（与报告模块同一口径）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(number) or math.isinf(number):
        return "—"
    if number == 0:
        return "0"
    magnitude = abs(number)
    if magnitude >= 1e7 or magnitude < 1e-4:
        return f"{number:.{max(1, digits)}g}"
    text = f"{number:.{max(1, digits)}f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_readout(value, lo, hi) -> str:
    """读数条数值：按当前 Y 量程给 3~6 位有效数字。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    try:
        span = float(hi) - float(lo)
    except (TypeError, ValueError):
        span = 0.0
    if not (math.isfinite(span) and span > 0):
        return _fmt_num(number, 4)
    decimals = 3 - int(math.floor(math.log10(span)))
    return _fmt_num(number, max(0, min(6, decimals)))


def _nice_step(span: float, count: int) -> float:
    """nice-number 步长：把 ``span`` 分成约 ``count`` 段时"好看"的刻度间隔。"""
    try:
        span = float(span)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(span) or span <= 0:
        return 1.0
    raw = span / max(1, int(count) - 1)
    if not (math.isfinite(raw) and raw > 0):
        return 1.0
    base = 10.0 ** math.floor(math.log10(raw))
    for multiplier in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= multiplier * base * (1.0 + 1e-9):
            return multiplier * base
    return 10.0 * base


def _nice_ticks(lo: float, hi: float, count: int) -> tuple[list[float], int]:
    """按量程自适应的刻度值 + 小数位（span 很小时不再出现 3 个相同标签）。"""
    try:
        lo, hi = float(lo), float(hi)
    except (TypeError, ValueError):
        return [0.0], 0
    count = max(2, int(count))
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return [lo], 0
    step = _nice_step(hi - lo, count)
    decimals = max(0, min(9, -int(math.floor(math.log10(step)))))
    ticks: list[float] = []
    value = math.ceil(lo / step - 1e-9) * step
    guard = 0
    while value <= hi + step * 1e-6 and guard < 64:
        if value >= lo - step * 1e-6:
            ticks.append(0.0 if abs(value) < step * 1e-9 else value)
        value += step
        guard += 1
    if len(ticks) < 2:
        # 量程太窄 / 落在刻度间隙：退回等分，仍然按 span 给精度。
        span = (hi - lo) / (count - 1)
        ticks = [lo + span * index for index in range(count)]
        decimals = max(0, min(9, -int(math.floor(math.log10(abs(span) or 1.0)))))
    return ticks, decimals


def _fmt_points(count: int) -> str:
    """``3.2k`` / ``1.2M`` 这类紧凑点数。"""
    count = int(max(0, count))
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _fmt_mib(value: float) -> str:
    return f"{float(value) / (1024.0 * 1024.0):.0f}"


def _safe_range(lo, hi) -> tuple[float, float]:
    """确保 (lo, hi) 为有限值且 hi > lo（兼容 >= 2^53 的大常值，防止 ZeroDivisionError）。"""
    try:
        a, b = float(lo), float(hi)
    except (TypeError, ValueError):
        return 0.0, 1.0
    if not (math.isfinite(a) and math.isfinite(b)):
        return 0.0, 1.0
    if b < a:
        a, b = b, a
    if b <= a:
        pad = max(1.0, abs(a) * 1e-6, math.ulp(a) * 16.0 if hasattr(math, "ulp") else 1e-6)
        a_out, b_out = a - pad, b + pad
        if not (math.isfinite(a_out) and math.isfinite(b_out)) or b_out <= a_out:
            return 0.0, 1.0
        return a_out, b_out
    return a, b


def _scaled_font(base: QFont, delta_px: float = -1.5, *,
                 weight: QFont.Weight | None = None) -> QFont:
    """安全缩放字体：修复 QSS 设为 px 时 ``pointSizeF() == -1`` 导致字体缩成 7pt 的问题。"""
    font = QFont(base)
    px = font.pixelSize()
    if px > 0:
        font.setPixelSize(max(9, int(round(px + delta_px))))
    else:
        pt = font.pointSizeF()
        base_pt = pt if pt > 0 else 10.0
        font.setPointSizeF(max(8.0, base_pt + delta_px * 0.75))
    if weight is not None:
        font.setWeight(weight)
    return font


def format_axis_time(t: float, time_format: str, t_min_str: str | None,
                     raw_min: float = 0.0) -> str:
    """按当前 ``time_format`` 口径把相对秒 ``t`` 显示成人话（防 OverflowError / NaN）。

    ``absolute`` 用 ``t_min_str``（BLF 头墙钟）加偏移换算；头里没有墙钟或溢出时退回相对秒。
    """
    try:
        val = float(t)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(val):
        return "—"
    if time_format == "absolute" and t_min_str:
        match = _ABS_RE.match(str(t_min_str))
        if match:
            try:
                year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
                frac = match.group(7) or ""
                micro = int((frac + "000000")[:6]) if frac else 0
                base = datetime(year, month, day, hour, minute, second, micro)
                return (base + timedelta(seconds=val)).strftime("%Y-%m-%d %H:%M:%S.%f")
            except (OverflowError, ValueError):
                pass
    if time_format == "relative_ms":
        return f"{val * 1000.0:.3f} ms"
    if time_format == "unix_s":
        return f"{val + float(raw_min or 0.0):.6f} s (unix)"
    return f"{val:.3f} s"


def format_tick_time(t: float, time_format: str, t_min_str: str | None,
                     decimals: int = 3, raw_min: float = 0.0) -> str:
    """刻度标签：绝对时间只显示时分秒；相对/Unix 按窗口跨度自适应小数位数。"""
    try:
        val = float(t)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(val):
        return "—"
    d = max(0, min(6, int(decimals)))
    if time_format == "absolute" and t_min_str:
        text = format_axis_time(val, time_format, t_min_str, raw_min=raw_min)
        if len(text) >= 26:
            return text[11:20 + min(6, max(1, d))] if d > 0 else text[11:19]
        return text[11:23] if len(text) >= 23 else text
    if time_format == "relative_ms":
        ms_d = max(0, min(4, d - 3 if d > 3 else (1 if d >= 1 else 0)))
        return f"{val * 1000.0:.{ms_d}f}"
    if time_format == "unix_s":
        return f"{val + float(raw_min or 0.0):.{max(2, d)}f}"
    return f"{val:.{d}f}"


def _finite(values) -> bool:
    try:
        return math.isfinite(float(values))
    except (TypeError, ValueError):
        return False


def _series_key(item: dict) -> str:
    """为 ``series_for_plot`` 的返回项构造与 PlotSession 一致的 key。"""
    key = item.get("key")
    if key:
        return str(key)
    return (f"ch{item.get('channel', '?')}/{item.get('message', '?')}/"
            f"{item.get('signal', '?')}")


def _allowed_keys_from_selection(selection: dict | None, info: dict) -> list[str]:
    """把 ``selected`` 展开成 key 列表；空 dict = 全部。"""
    info_keys = [str(item.get("key")) for item in (info.get("signals") or [])
                 if item.get("key")]
    if not selection:
        return info_keys
    wanted: set[str] = set()
    for channel, messages in (selection or {}).items():
        if not isinstance(messages, dict):
            continue
        for message, signals in messages.items():
            for signal in (signals or []):
                wanted.add(f"ch{channel}/{message}/{signal}")
    ordered = [key for key in info_keys if key in wanted]
    # 选择里的 key 可能不在 info（理论上不应发生）：保留 info 里全部 key，避免白屏。
    return ordered or info_keys


def _settings_path() -> Path | None:
    """预览偏好的旁路存储（不污染 ``*.json`` 预设扫描）。"""
    try:
        try:
            import presets as preset_store  # type: ignore
        except ImportError:
            from gui import presets as preset_store  # type: ignore
        return Path(preset_store.config_dir()) / "preview_view.v1"
    except Exception:  # noqa: BLE001 - 偏好存储失败绝不能影响预览
        return None


def load_view_settings() -> dict:
    """读取上次的显示模式 / 颜色 / 线型 / 可见性（跨进程）。坏文件静默忽略。"""
    path = _settings_path()
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_view_settings(settings: dict) -> None:
    """保存预览偏好；失败静默（预览功能不受影响）。"""
    path = _settings_path()
    if path is None:
        return
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 会话数据缓存
# ---------------------------------------------------------------------------
@dataclass
class SeriesCache:
    """一个信号在当前窗口的抽稀数组（引用同一份 ``times`` 时零拷贝）。"""

    key: str
    times: list
    mins: list
    maxs: list
    means: list


@dataclass
class SeriesStyle:
    color: str
    line_style: str = "line"


# ---------------------------------------------------------------------------
# 控件：三态复选框（点击语义 = 用户要的"一个框搞定"）
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# 右侧信号面板：一个三态复选框 + 名字过滤 + 每行色块 / 线型 / 可见性
# ---------------------------------------------------------------------------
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
        keyword = (text or "").strip().lower()
        for key, item in self._items.items():
            signal = self._rows[key]._signal
            haystack = " ".join(str(signal.get(name) or "") for name in
                                ("signal", "message", "unit", "channel")).lower()
            item.setHidden(bool(keyword) and keyword not in haystack)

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


# ---------------------------------------------------------------------------
# 画布：纯自绘、只读缓存
# ---------------------------------------------------------------------------
class PlotCanvas(QWidget):
    """min/max 包络自绘控件（三种模式 / 滚轮缩放 / 拖动平移 / 框选放大 / 双击 FIT ALL）。"""

    view_refreshed = Signal()
    #: 固定读数条：光标处的 ``t`` 与各轴数值（只读缓存，不取数）。
    readout_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None, *,
                 time_format: str = "relative_s") -> None:
        super().__init__(parent)
        self.setObjectName("plotCanvas")
        self.setMouseTracking(True)
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAutoFillBackground(True)

        self._session = None
        self._info: dict = {}
        self._config: dict = {}
        self._static_data: dict | None = None
        self._signal_meta: dict[str, dict] = {}
        self._keys: list[str] = []
        self._stats: dict[str, dict] = {}
        self._styles: dict[str, SeriesStyle] = {}
        self._visible: dict[str, bool] = {}
        self._active_keys: set[str] = set()
        self._cache: dict[str, SeriesCache] = {}

        self._time_format = time_format or "relative_s"
        self._time_choices = list(TIME_FORMAT_CHOICES)
        self._t_min_str: str | None = None
        self._t_max_str: str | None = None
        self._raw_min = 0.0
        self._raw_max = 1.0
        self._full: list[float] = [0.0, 1.0]
        self._view: list[float] = [0.0, 1.0]
        self._mode = "lanes"
        self._show_mean = True

        self._hover_t: float | None = None
        self._hover_pos: QPointF | None = None
        self._drag_anchor: QPointF | None = None
        self._drag_view = [0.0, 1.0]
        self._plot_rect = QRectF()
        # B：框选状态（与平移 anchor 互斥；框选期间绝不动 _view）。
        self._select_anchor: QPointF | None = None
        self._select_pos: QPointF | None = None
        # A / D：Y 轴覆盖范围（key = series key）。只影响布局，不触发取数。
        self._y_override: dict[str, tuple[float, float]] = {}
        # E：读数条最后一次光标时间（鼠标离开后保留）。
        self._readout_t: float | None = None
        # F：高亮曲线、A/B 双游标、撤销/重做历史栈与离屏静态缓存。
        self._highlight_key: str = ""
        self._ab_enabled: bool = False
        self._cursor_a: float | None = None
        self._cursor_b: float | None = None
        self._ab_next_is_a: bool = True
        self._zoom_undo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []
        self._zoom_redo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []

        self._geometry: dict[str, dict] = {}
        self._multi_axes_cache: tuple[int, list[dict], dict[str, int]] | None = None
        self._lane_rects_cache: tuple[int, list[tuple[str, QRectF]]] | None = None
        self._backing_pixmap: QPixmap | None = None
        self._backing_key: tuple | None = None
        self._data_version = 0
        self._layout_version = 0
        self._last_width = -1
        self._last_window_size: tuple[int, int] | None = None
        self._last_fetch_width = 0
        self._view_call_count = 0
        self._last_error: str | None = None

        self._refine_timer = QTimer(self)
        self._refine_timer.setSingleShot(True)
        self._refine_timer.timeout.connect(self._refine_now)
        self._coarse = False

        # 16ms 帧对齐节流：高频滚轮/拖拽期间合并为单次粗粒度 view()
        self._pan_timer = QTimer(self)
        self._pan_timer.setSingleShot(True)
        self._pan_timer.setInterval(16)
        self._pan_timer.timeout.connect(self._flush_pending_coarse_fetch)
        self._pending_coarse_fetch = False

    # ----------------------------------------------------------- 属性 ----
    @property
    def view_call_count(self) -> int:
        """``session.view()`` 调用次数（自检用来证明切模式 / 切口径不取数）。"""
        return self._view_call_count

    @property
    def session(self):
        return self._session

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def time_format(self) -> str:
        return self._time_format

    def keys(self) -> list[str]:
        return list(self._keys)

    def visible_keys(self) -> list[str]:
        return [key for key in self._keys if self._visible.get(key)]

    def active_keys(self) -> list[str]:
        return [key for key in self._keys if key in self._active_keys]

    def visible_count(self) -> int:
        return len(self.visible_keys())

    def all_visible(self) -> bool:
        return bool(self._keys) and all(self._visible.get(key) for key in self._keys)

    def any_visible(self) -> bool:
        return any(self._visible.get(key) for key in self._keys)

    def style(self, key: str) -> SeriesStyle:
        return self._styles.get(key) or SeriesStyle(series_color(self._keys.index(key)
                                                                 if key in self._keys else 0))

    def stats(self, key: str) -> dict:
        return self._stats.get(key) or {}

    # ---------------------------------------------- 会话 / 静态数据注入 ----
    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    *, allowed_keys: list[str] | None = None,
                    initial_keys: list[str] | None = None,
                    format_meta: dict | None = None,
                    styles: dict[str, SeriesStyle] | None = None,
                    settings: dict | None = None) -> None:
        """注入 ``PlotSession`` 并完成首次取数（只在打开会话时调用）。"""
        self._session = session
        self._static_data = None
        self._info = dict(info or {})
        self._signal_meta = {str(item.get("key")): dict(item)
                             for item in (self._info.get("signals") or [])
                             if item.get("key")}
        allowed = list(allowed_keys or self._signal_meta.keys())
        allowed_set = set(allowed)
        info_order = [key for key in self._signal_meta if key in allowed_set]
        first = [str(key) for key in (initial_keys or []) if str(key) in allowed_set]
        first_set = set(first)
        self._keys = first + [key for key in info_order if key not in first_set]
        if not self._keys:
            self._keys = info_order
        self._stats = {str(item.get("key")): dict(item)
                       for item in (stats or []) if item.get("key")}
        self._styles = dict(styles or {})
        for index, key in enumerate(self._keys):
            self._styles.setdefault(key, SeriesStyle(series_color(index)))
        self._visible = {key: False for key in self._keys}
        self._active_keys = set(first)
        self._apply_format_meta(format_meta)
        self._apply_session_range(self._info)
        self._set_initial_visible(initial_keys or self._keys)
        self._y_override.clear()
        self._readout_t = None
        self._select_anchor = None
        self._select_pos = None
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._apply_settings_to_style(settings or {})
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)

    def set_static_data(self, data: dict | None, time_format: str | None = None,
                        settings: dict | None = None) -> None:
        """静态回退通道（"不建缓存继续"）：一份一次性抽稀数据，不持有会话。"""
        self._session = None
        self._static_data = dict(data or {})
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._config = {}
        series = list(self._static_data.get("series") or [])
        self._signal_meta = {}
        self._keys = []
        for item in series:
            key = _series_key(item)
            self._keys.append(key)
            self._signal_meta[key] = {
                "key": key,
                "channel": item.get("channel"),
                "message": item.get("message"),
                "signal": item.get("signal"),
                "unit": item.get("unit"),
                "cached": True,
            }
        self._stats = {}
        for key, item in zip(self._keys, series):
            self._stats[key] = {
                "key": key, "count": int(item.get("count") or 0),
                "vmin": item.get("vmin"), "vmax": item.get("vmax"),
                "mean": item.get("mean_all"), "first": item.get("first"),
                "last": item.get("last"),
            }
        self._styles = {}
        for index, key in enumerate(self._keys):
            self._styles[key] = SeriesStyle(series_color(index))
        self._visible = {key: False for key in self._keys}
        self._active_keys = set(self._keys)
        self._t_min_str = self._static_data.get("t_min_str")
        self._t_max_str = self._static_data.get("t_max_str")
        # 静态数据没有 session 的"unix 偏移"语义：t 数组已经是当前口径坐标。
        self._raw_min = 0.0
        self._raw_max = float(self._static_data.get("t_max") or 0.0)
        self._full = [float(self._static_data.get("t_min") or 0.0),
                      float(self._static_data.get("t_max") or 0.0)]
        if self._full[1] <= self._full[0]:
            self._full[1] = self._full[0] + 1.0
        self._set_initial_window()
        self._set_initial_visible(self._keys)
        self._y_override.clear()
        self._readout_t = None
        self._select_anchor = None
        self._select_pos = None
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._apply_settings_to_style(settings or {})
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)
        self.update()

    def close_session(self) -> None:
        """关闭会话句柄（缓存文件保留，供下次 ``open_plot_session`` 命中）。"""
        session = self._session
        self._session = None
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - 关闭阶段不允许把异常抛给 UI
                pass

    # ----------------------------------------------------------- 数据范围 ----
    def _apply_format_meta(self, meta: dict | None) -> None:
        meta = meta or {}
        self._raw_min = float(meta.get("raw_min") or 0.0)
        self._raw_max = float(meta.get("raw_max") or (self._raw_min + 1.0))
        self._t_min_str = meta.get("abs_min_str") or meta.get("t_min_str")
        self._t_max_str = meta.get("abs_max_str") or meta.get("t_max_str")

    def _apply_session_range(self, info: dict) -> None:
        t_min = float(info.get("t_min") or 0.0)
        t_max = float(info.get("t_max") or 0.0)
        if not (math.isfinite(t_min) and math.isfinite(t_max)):
            t_min, t_max = 0.0, 1.0
        if self._time_format == "unix_s":
            self._raw_min = t_min
            self._raw_max = t_max if t_max > t_min else t_min + 1.0
            self._full = [0.0, self._raw_max - self._raw_min]
            if info.get("t_min_str"):
                self._t_min_str = info.get("t_min_str")
                self._t_max_str = info.get("t_max_str")
        else:
            span = (t_max - t_min) if t_max > t_min else 1.0
            self._full = [0.0, span]
            if info.get("t_min_str"):
                self._t_min_str = info.get("t_min_str")
                self._t_max_str = info.get("t_max_str")
        if self._full[1] <= self._full[0]:
            self._full[1] = self._full[0] + 1.0
        self._zoom_undo.clear()
        self._zoom_redo.clear()
        self._cursor_a = None
        self._cursor_b = None
        self._set_initial_window()

    def _set_initial_window(self) -> None:
        """E3：初始窗口 = 最前 2 秒（或全量 2%，取小者），绝不是全域。"""
        span = max(1e-12, self._full[1] - self._full[0])
        initial = min(2.0, span * 0.02)
        if not (initial > 0):
            initial = span
        self._view = [self._full[0], min(self._full[1], self._full[0] + initial)]
        if self._view[1] <= self._view[0]:
            self._view = [self._full[0], self._full[1]]

    def _set_initial_visible(self, ordered_keys: list[str]) -> None:
        """E4：初始最多 3 条，按传入的勾选顺序取前 3。"""
        chosen: list[str] = []
        for key in ordered_keys:
            if key in self._keys and key not in chosen:
                chosen.append(key)
            if len(chosen) >= 3:
                break
        for key in self._keys:
            self._visible[key] = key in chosen

    def _apply_settings_to_style(self, settings: dict) -> None:
        if not isinstance(settings, dict):
            return
        mode = settings.get("mode")
        if isinstance(mode, str) and mode in {value for _label, value in DISPLAY_MODES}:
            self._mode = mode
        styles = settings.get("styles")
        if isinstance(styles, dict):
            for key, value in styles.items():
                if key not in self._styles or not isinstance(value, dict):
                    continue
                color = value.get("color")
                line = value.get("line") or value.get("line_style")
                if isinstance(color, str) and QColor(color).isValid():
                    self._styles[key].color = _remap_theme_color(color)
                if isinstance(line, str) and line in LINE_STYLE_LABELS:
                    self._styles[key].line_style = line
        visible = settings.get("visible")
        order = settings.get("order")
        if isinstance(visible, list):
            wanted = {str(key) for key in visible}
            known = set(wanted)
            if isinstance(order, list):
                known.update(str(key) for key in order)
            # 只覆盖预设里出现过的 key；用户换了勾选后新增的 key 保留 E4 的初始可见性。
            for key in self._keys:
                if key in known:
                    self._visible[key] = key in wanted
        if isinstance(order, list):
            ordered = [str(key) for key in order if str(key) in self._keys]
            existing = set(ordered)
            self._keys = ordered + [key for key in self._keys if key not in existing]

    # ----------------------------------------------------------- 取数 ----
    def _actual_width(self) -> int:
        return max(100, min(MAX_FETCH_WIDTH, int(self.width())))

    def _coarse_width(self) -> int:
        return max(100, min(COARSE_WIDTH, self._actual_width()))

    def _display_range(self) -> tuple[float, float]:
        offset = self._raw_min if self._time_format == "unix_s" else 0.0
        return self._view[0] + offset, self._view[1] + offset

    def request_view(self, *, coarse: bool = False) -> None:
        """请求一次取数（仅窗口变化 / 新信号加载后调用，不在 paintEvent 里）。"""
        width = self._coarse_width() if coarse else self._actual_width()
        self._request_view(width, force=True)

    def _request_view(self, width_px: int, *, force: bool = False) -> None:
        width_px = max(1, int(width_px))
        self._last_fetch_width = width_px
        if self._session is not None:
            t0, t1 = self._display_range()
            try:
                result = self._session.view(float(t0), float(t1), width_px)
            except Exception as exc:  # noqa: BLE001 - 视图失败不能打断窗口
                self._last_error = f"{type(exc).__name__}: {exc}"
                result = {}
            self._view_call_count += 1
            self._cache = self._cache_from_view(result)
        elif self._static_data is not None:
            self._cache = self._cache_from_static()
        else:
            self._cache = {}
        self._data_version += 1
        self._geometry.clear()
        self._layout_version += 1
        self.view_refreshed.emit()
        self.update()

    def _cache_from_view(self, result: dict) -> dict[str, SeriesCache]:
        raw_times = list(result.get("t") or [])
        # P0 修复：当会话口径为 unix_s 时，内核返回的 t 为绝对 Unix 秒，而画布内部 _view
        # 始终使用 [0, span] 相对秒空间，必须统一减去 _raw_min 避免波形与读数偏移到画布外。
        if self._time_format == "unix_s" and self._raw_min != 0.0 and raw_times:
            offset = self._raw_min
            times = [float(v) - offset for v in raw_times]
        else:
            times = [float(v) for v in raw_times]
        cache: dict[str, SeriesCache] = {}
        for item in (result.get("series") or []):
            key = str(item.get("key") or "")
            if not key:
                continue
            cache[key] = SeriesCache(
                key, times,
                list(item.get("min") or []),
                list(item.get("max") or []),
                list(item.get("mean") or []),
            )
        return cache

    def _cache_from_static(self) -> dict[str, SeriesCache]:
        cache: dict[str, SeriesCache] = {}
        data = self._static_data or {}
        for item in (data.get("series") or []):
            key = _series_key(item)
            times = [float(value) for value in (item.get("t") or [])]
            if not times:
                continue
            start = max(0, bisect.bisect_left(times, self._view[0]) - 1)
            end = min(len(times), bisect.bisect_right(times, self._view[1]) + 2)
            cache[key] = SeriesCache(
                key, times[start:end],
                list(item.get("min") or [])[start:end],
                list(item.get("max") or [])[start:end],
                list(item.get("mean") or [])[start:end],
            )
        return cache

    def _schedule_refine(self, delay_ms: int = 120) -> None:
        if self._session is None:
            return
        self._coarse = True
        self._refine_timer.start(max(1, int(delay_ms)))

    def _refine_now(self) -> None:
        self._coarse = False
        if self._session is not None:
            self._request_view(self._actual_width(), force=True)

    def _schedule_coarse_fetch(self) -> None:
        self._pending_coarse_fetch = True
        if not self._pan_timer.isActive():
            self._pan_timer.start()

    def _flush_pending_coarse_fetch(self) -> None:
        if not self._pending_coarse_fetch:
            return
        self._pending_coarse_fetch = False
        self._request_view(self._coarse_width(), force=True)

    # ----------------------------------------------------------- 视图操作 ----
    def _push_undo(self) -> None:
        snap = ([float(self._view[0]), float(self._view[1])], dict(self._y_override))
        if self._zoom_undo:
            last_v, last_y = self._zoom_undo[-1]
            if (abs(last_v[0] - snap[0][0]) < 1e-12
                    and abs(last_v[1] - snap[0][1]) < 1e-12
                    and last_y == snap[1]):
                return
        self._zoom_undo.append(snap)
        if len(self._zoom_undo) > 32:
            self._zoom_undo.pop(0)
        self._zoom_redo.clear()

    def undo_view(self) -> bool:
        if not self._zoom_undo:
            return False
        self._zoom_redo.append(([float(self._view[0]), float(self._view[1])], dict(self._y_override)))
        v, y_ov = self._zoom_undo.pop()
        self._view = [v[0], v[1]]
        self._y_override = dict(y_ov)
        self._prune_view()
        self._refine_timer.stop()
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()
        return True

    def redo_view(self) -> bool:
        if not self._zoom_redo:
            return False
        self._zoom_undo.append(([float(self._view[0]), float(self._view[1])], dict(self._y_override)))
        v, y_ov = self._zoom_redo.pop()
        self._view = [v[0], v[1]]
        self._y_override = dict(y_ov)
        self._prune_view()
        self._refine_timer.stop()
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()
        return True

    def set_ab_mode(self, enabled: bool) -> None:
        self._ab_enabled = bool(enabled)
        if not self._ab_enabled:
            self._cursor_a = None
            self._cursor_b = None
            self._ab_next_is_a = True
        self._publish_readout()
        self.update()

    def clear_ab_cursors(self) -> None:
        self._cursor_a = None
        self._cursor_b = None
        self._ab_next_is_a = True
        self._publish_readout()
        self.update()

    def set_highlight_key(self, key: str) -> None:
        cleaned = str(key or "")
        if cleaned != self._highlight_key:
            self._highlight_key = cleaned
            self.update()

    def reorder_keys(self, new_order: list[str]) -> None:
        valid = [k for k in new_order if k in self._keys]
        existing = set(valid)
        merged = valid + [k for k in self._keys if k not in existing]
        if merged != self._keys:
            self._keys = merged
            self._update_min_height()
            self._invalidate_layout()

    def _prune_view(self) -> None:
        full = max(1e-12, self._full[1] - self._full[0])
        # 允许超长日志（如 100h）仍能缩放到 0.1ms（不锁死在 full * 1e-6）
        min_span = min(1e-4, full * MIN_SPAN_RATIO)
        span = self._view[1] - self._view[0]
        if span <= 0 or not math.isfinite(span):
            self._view = [self._full[0], self._full[1]]
            return
        span = min(max(span, min_span), full)
        start = self._view[0]
        if start < self._full[0]:
            start = self._full[0]
        if start + span > self._full[1]:
            start = self._full[1] - span
        if start < self._full[0]:
            start = self._full[0]
        self._view = [start, start + span]

    def zoom_at(self, factor: float, x: float | None = None, *, fetch: bool = True,
                coarse: bool = True) -> None:
        """以画布 x 坐标为中心缩放（滚轮 / 自检共用），默认粗粒度取数。"""
        if self._mode == "lanes":
            rect = self._time_rect()
        else:
            rect = self._overlay_rect()
        if rect.width() <= 1:
            return
        px = rect.center().x() if x is None else float(x)
        fraction = (px - rect.left()) / rect.width()
        fraction = max(0.0, min(1.0, fraction))
        span = self._view[1] - self._view[0]
        anchor = self._view[0] + fraction * span
        new_span = span * float(factor)
        self._view = [anchor - fraction * new_span, anchor + (1.0 - fraction) * new_span]
        self._prune_view()
        if fetch:
            self._request_view(self._coarse_width() if coarse else self._actual_width(),
                               force=True)
            if coarse:
                self._schedule_refine()
        else:
            self.update()

    def pan_pixels(self, delta_px: float, *, fetch: bool = True,
                   coarse: bool = True) -> None:
        """按像素平移（拖动 / 自检共用）。"""
        rect = self._time_rect() if self._mode == "lanes" else self._overlay_rect()
        if rect.width() <= 1:
            return
        span = self._view[1] - self._view[0]
        shift = -float(delta_px) / rect.width() * span
        self._view = [self._view[0] + shift, self._view[1] + shift]
        self._prune_view()
        if fetch:
            self._request_view(self._coarse_width() if coarse else self._actual_width(),
                               force=True)
            if coarse:
                self._schedule_refine()
        else:
            self.update()

    def reset_view(self, *, fetch: bool = True) -> None:
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        if fetch:
            self._request_view(self._actual_width(), force=True)
        else:
            self.update()

    # ------------------------------------------------- FIT / Y 覆盖 ----
    def fit_x(self) -> None:
        """FIT X：窗口回到全量；**不清** Y 覆盖。"""
        self._push_undo()
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        self._refine_timer.stop()
        self._coarse = False
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()

    def fit_y(self) -> None:
        """FIT Y：用当前窗口 ``_cache`` 求并集写 Y 覆盖，**不取数**。"""
        self._push_undo()
        applied = False
        for keys in self._y_groups():
            span = self._cache_span(keys)
            if span is None:
                ranges = [self._series_range(key) for key in keys]
                span = (min(item[0] for item in ranges), max(item[1] for item in ranges))
            lo, hi = _safe_range(span[0], span[1])
            for key in keys:
                self._y_override[key] = (lo, hi)
            applied = True
        if applied:
            self._invalidate_layout()
            self._publish_readout()

    def fit_all(self) -> None:
        """FIT ALL：全量 X + 清掉所有 Y 覆盖（双击画布也走这里）。"""
        self._push_undo()
        self._y_override.clear()
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        self._refine_timer.stop()
        self._coarse = False
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()

    def _y_groups(self) -> list[list[str]]:
        """按当前 Y 轴分组返回 key（lanes 每车道一组，归一化轴不进组）。"""
        if self._mode == "lanes":
            return [[key] for key in self.visible_keys()]
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            groups: dict[int, list[str]] = {}
            for key, index in mapping.items():
                if index < len(axes) and axes[index].get("normalized"):
                    continue
                groups.setdefault(index, []).append(key)
            return [groups[index] for index in sorted(groups)]
        keys = self.visible_keys()
        return [keys] if keys else []

    def _cache_span(self, keys: list[str]) -> tuple[float, float] | None:
        """当前窗口缓存里的 min/max 并集；常值信号用 pad 兜底，绝不显示 0..1。"""
        lo: float | None = None
        hi: float | None = None
        for key in keys:
            cache = self._cache.get(key)
            if cache is None:
                continue
            for values in (cache.mins, cache.maxs):
                for value in values:
                    if not _finite(value):
                        continue
                    number = float(value)
                    lo = number if lo is None else min(lo, number)
                    hi = number if hi is None else max(hi, number)
        if lo is None or hi is None:
            return None
        if not (math.isfinite(lo) and math.isfinite(hi)):
            return None
        if hi <= lo:
            pad = max(1e-9, abs(lo) * 0.05)
            return lo - pad, hi + pad
        return lo, hi

    def _override_range(self, key: str) -> tuple[float, float] | None:
        value = self._y_override.get(key)
        if not value:
            return None
        try:
            lo, hi = float(value[0]), float(value[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
            return None
        return lo, hi

    def _zoom_y_axis(self, keys: list[str], factor: float, fraction: float) -> None:
        """只改 Y 覆盖 + 重算布局：不调 ``_request_view``（不取数）。"""
        keys = [key for key in keys if self._visible.get(key)]
        if not keys:
            return
        fraction = max(0.0, min(1.0, float(fraction)))
        full_lo = min(self._series_range(key)[0] for key in keys)
        full_hi = max(self._series_range(key)[1] for key in keys)
        full_span = full_hi - full_lo
        if not (math.isfinite(full_span) and full_span > 0):
            return
        ranges = [self._override_range(key) or self._series_range(key) for key in keys]
        lo = min(item[0] for item in ranges)
        hi = max(item[1] for item in ranges)
        span = hi - lo
        if not (math.isfinite(span) and span > 0):
            return
        anchor = lo + fraction * span
        new_span = span * float(factor)
        new_span = max(full_span * MIN_SPAN_RATIO, min(full_span, new_span))
        new_lo = anchor - fraction * new_span
        # 贴边时整体回推，避免把数据推到画布外。
        if new_lo < full_lo:
            new_lo = full_lo
        if new_lo + new_span > full_hi:
            new_lo = full_hi - new_span
        new_hi = new_lo + new_span
        for key in keys:
            self._y_override[key] = (new_lo, new_hi)
        self._invalidate_layout()
        self._publish_readout()

    def set_mode(self, mode: str) -> None:
        """B4：切模式 = 纯布局重算，**不取数**。"""
        if mode not in {value for _label, value in DISPLAY_MODES}:
            mode = "lanes"
        if mode == self._mode:
            return
        self._mode = mode
        # A：模式变了，旧 Y 覆盖的轴语义不再成立。
        self._y_override.clear()
        self._update_min_height()
        self._invalidate_layout()
        self._publish_readout()

    def set_time_format(self, time_format: str) -> float:
        """E2：切换时间口径 → ``session.set_time_format`` + 重绘，**不取数**。

        返回本次 ``set_time_format`` 调用的毫秒数（供自检证明 ≤16ms）。
        """
        time_format = str(time_format or "relative_s")
        if time_format == self._time_format:
            return 0.0
        started = time.perf_counter()
        if self._session is not None:
            try:
                self._session.set_time_format(time_format)
            except Exception as exc:  # noqa: BLE001 - 保留旧口径继续显示
                self._last_error = f"{type(exc).__name__}: {exc}"
                return (time.perf_counter() - started) * 1000.0
        self._time_format = time_format
        # A：口径变了，Y 覆盖的时间窗口语义随之失效。
        self._y_override.clear()
        self._invalidate_layout()
        return (time.perf_counter() - started) * 1000.0

    def set_series_visible(self, key: str, visible: bool) -> None:
        if key not in self._visible:
            return
        if self._visible[key] == bool(visible):
            return
        self._visible[key] = bool(visible)
        self._update_min_height()
        self._invalidate_layout()

    def set_all_visible(self, visible: bool) -> None:
        for key in self._keys:
            self._visible[key] = bool(visible)
        self._update_min_height()
        self._invalidate_layout()

    def set_series_color(self, key: str, color: str) -> None:
        if key in self._styles and QColor(color).isValid():
            self._styles[key].color = color
            self._geometry.pop(key, None)
            self._layout_version += 1
            self.update()

    def set_series_line_style(self, key: str, line_style: str) -> None:
        if key in self._styles and line_style in LINE_STYLE_LABELS:
            self._styles[key].line_style = line_style
            self._geometry.pop(key, None)
            self._layout_version += 1
            self.update()

    def set_stats(self, stats: list[dict] | None) -> None:
        for item in (stats or []):
            key = str(item.get("key") or "")
            if key:
                self._stats[key] = dict(item)
        self._invalidate_layout()

    def set_active_keys(self, keys: list[str]) -> None:
        self._active_keys = {str(key) for key in keys}

    def refresh_view(self) -> None:
        self._request_view(self._actual_width(), force=True)

    def _invalidate_layout(self) -> None:
        self._layout_version += 1
        self._geometry.clear()
        self._multi_axes_cache = None
        self._lane_rects_cache = None
        self._backing_pixmap = None
        self._backing_key = None
        self.update()

    # ----------------------------------------------------------- 信息文本 ----
    def window_label(self) -> str:
        fmt = self._time_format
        if fmt == "relative_ms":
            return f"窗口 {self._view[0] * 1000.0:.1f}–{self._view[1] * 1000.0:.1f} ms"
        if fmt == "absolute" and self._t_min_str:
            return (f"窗口 {format_axis_time(self._view[0], fmt, self._t_min_str)}–"
                    f"{format_axis_time(self._view[1], fmt, self._t_min_str)}")
        if fmt == "unix_s":
            lo = self._view[0] + self._raw_min
            hi = self._view[1] + self._raw_min
            return f"窗口 {lo:.3f}–{hi:.3f} s"
        return f"窗口 {self._view[0]:.2f}–{self._view[1]:.2f} s"

    def full_label(self) -> str:
        span = self._full[1] - self._full[0]
        if self._time_format == "relative_ms":
            return f"全量 {span * 1000.0:.1f} ms"
        return f"全量 {span:.1f} s"

    def visible_point_count(self) -> int:
        total = 0
        for key in self.visible_keys():
            cache = self._cache.get(key)
            if cache is None:
                continue
            total += sum(1 for value in cache.mins if _finite(value))
        return total

    def cache_for(self, key: str) -> SeriesCache | None:
        return self._cache.get(key)

    def normalized_keys(self) -> set[str]:
        if self._mode != "multi_axis":
            return set()
        axes, mapping = self._multi_axes()
        return {key for key, index in mapping.items()
                if index < len(axes) and axes[index].get("normalized")}

    def mixed_units(self) -> bool:
        units = set()
        for key in self.visible_keys():
            unit = (self._signal_meta.get(key, {}).get("unit") or "").strip()
            if unit:
                units.add(unit)
        return len(units) > 1

    # ----------------------------------------------------------- 布局 ----
    def _time_rect(self) -> QRectF:
        if self._mode == "lanes":
            return QRectF(LANE_LEFT, PLOT_TOP, max(10.0, self.width() - LANE_LEFT - 16.0),
                          max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        return self._overlay_rect()

    def _overlay_rect(self) -> QRectF:
        axes, _mapping = self._multi_axes() if self._mode == "multi_axis" else ([], {})
        axis_count = max(1, len(axes)) if self._mode == "multi_axis" else 1
        left = 10.0 + AXIS_WIDTH * axis_count
        return QRectF(left, PLOT_TOP, max(10.0, self.width() - left - 16.0),
                      max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))

    def _lane_rects(self) -> list[tuple[str, QRectF]]:
        cached = self._lane_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        keys = self.visible_keys()
        if not keys:
            self._lane_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        height = (bottom - top) / len(keys)
        gap = min(3.0, max(1.0, height * 0.08))
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects = [(key, QRectF(left, top + index * height, width,
                              max(8.0, height - gap)))
                 for index, key in enumerate(keys)]
        self._lane_rects_cache = (self._layout_version, rects)
        return rects

    def _rect_for_key(self, key: str) -> QRectF | None:
        if self._mode != "lanes":
            return self._overlay_rect()
        for lane_key, rect in self._lane_rects():
            if lane_key == key:
                return rect
        return None

    def _time_axis_band(self) -> QRectF:
        """X 轴带：车道模式时间轴在顶部，叠加模式在底部（约 24px）。"""
        rect = self._time_rect()
        if self._mode == "lanes":
            return QRectF(rect.left(), max(0.0, rect.top() - 24.0), rect.width(),
                          min(24.0, rect.top()))
        return QRectF(rect.left(), rect.bottom(), rect.width(), 26.0)

    def _y_axis_bands(self) -> list[tuple[str, list[str], QRectF]]:
        """当前画出的每根 Y 轴：(axis id, 该轴对应的 key, 命中矩形)。

        归一化轴（0–100%）不入列：它的语义不允许被 Y 覆盖 / 滚轮改写。
        """
        rect = self._time_rect()
        bands: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "lanes":
            for key, lane in self._lane_rects():
                bands.append((key, [key],
                              QRectF(0.0, lane.top(), LANE_LEFT, lane.height())))
            return bands
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            groups: dict[int, list[str]] = {}
            for key, index in mapping.items():
                groups.setdefault(index, []).append(key)
            for index, axis in enumerate(axes):
                if axis.get("normalized"):
                    continue
                left = rect.left() - (index + 1) * AXIS_WIDTH
                bands.append((f"axis:{index}", groups.get(index, []),
                              QRectF(left, rect.top(), AXIS_WIDTH, rect.height())))
            return bands
        keys = self.visible_keys()
        if keys:
            bands.append(("axis:single", keys,
                          QRectF(rect.left() - AXIS_WIDTH, rect.top(), AXIS_WIDTH,
                                 rect.height())))
        return bands

    def _series_range(self, key: str) -> tuple[float, float]:
        item = self._stats.get(key) or {}
        lo, hi = None, None
        # 忽略 pending=True 或 count==0 的占位统计，避免把 0..0 误当真实范围
        if not item.get("pending") and int(item.get("count") or 0) > 0:
            lo, hi = item.get("vmin"), item.get("vmax")
        if not (_finite(lo) and _finite(hi)):
            cache = self._cache.get(key)
            if cache is not None:
                vals = [float(v) for v in (cache.mins + cache.maxs) if _finite(v)]
                if vals:
                    lo, hi = min(vals), max(vals)
        if not (_finite(lo) and _finite(hi)):
            return 0.0, 1.0
        lo_f, hi_f = float(lo), float(hi)
        if hi_f < lo_f:
            lo_f, hi_f = hi_f, lo_f
        if hi_f > lo_f:
            pad = (hi_f - lo_f) * 0.05
            return _safe_range(lo_f - pad, hi_f + pad)
        return _safe_range(lo_f, hi_f)

    def _multi_axes(self) -> tuple[list[dict], dict[str, int]]:
        cached = self._multi_axes_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1], cached[2]
        groups: dict[str, list[str]] = {}
        order: list[str] = []
        for key in self.visible_keys():
            unit = (self._signal_meta.get(key, {}).get("unit") or "").strip() or "无量纲"
            if unit not in groups:
                groups[unit] = []
                order.append(unit)
            groups[unit].append(key)
        axes: list[dict] = []
        mapping: dict[str, int] = {}
        for unit in order[:4]:
            indexes = groups[unit]
            overrides = [self._override_range(key) for key in indexes]
            overrides = [item for item in overrides if item is not None]
            if overrides:
                # A / D：Y 覆盖优先生效（求并集，多 key 同轴时不会互相吃掉）。
                lo = min(item[0] for item in overrides)
                hi = max(item[1] for item in overrides)
            else:
                ranges = [self._series_range(key) for key in indexes]
                lo = min(value[0] for value in ranges)
                hi = max(value[1] for value in ranges)
            lo, hi = _safe_range(lo, hi)
            axes.append({"unit": unit, "vmin": lo, "vmax": hi,
                         "normalized": False,
                         "color": self._styles.get(indexes[0], SeriesStyle(series_color(0))).color})
            for key in indexes:
                mapping[key] = len(axes) - 1
        normalized = [key for unit in order[4:] for key in groups[unit]]
        if normalized:
            axes.append({"unit": "归一化 %", "vmin": 0.0, "vmax": 100.0,
                         "normalized": True,
                         "color": self._styles.get(normalized[0], SeriesStyle(series_color(0))).color})
            for key in normalized:
                mapping[key] = len(axes) - 1
        self._multi_axes_cache = (self._layout_version, axes, mapping)
        return axes, mapping

    def _y_range(self, key: str) -> tuple[float, float]:
        if self._mode == "lanes":
            return self._override_range(key) or self._series_range(key)
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            index = mapping.get(key, 0)
            if index < len(axes):
                axis = axes[index]
                if axis.get("normalized"):
                    return self._series_range(key)
                return float(axis["vmin"]), float(axis["vmax"])
            return self._override_range(key) or self._series_range(key)
        keys = self.visible_keys() or [key]
        ranges = [self._override_range(item) or self._series_range(item)
                  for item in keys]
        return min(value[0] for value in ranges), max(value[1] for value in ranges)

    def _update_min_height(self) -> None:
        if self._mode == "lanes":
            count = max(1, self.visible_count())
            desired = int(PLOT_TOP + PLOT_BOTTOM + count * LANE_MIN_HEIGHT)
            self.setMinimumHeight(max(220, desired))
        else:
            self.setMinimumHeight(220)

    # ----------------------------------------------------------- 几何 ----
    def _ensure_geometry(self, key: str) -> dict | None:
        cache = self._cache.get(key)
        rect = self._rect_for_key(key)
        if cache is None or rect is None or rect.width() <= 2 or rect.height() <= 2:
            return None
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        active_style = style.line_style
        entry = self._geometry.get(key)
        if (entry is not None and entry.get("data") == self._data_version
                and entry.get("layout") == self._layout_version
                and entry.get("style") == active_style):
            return entry
        lo, hi = _safe_range(*self._y_range(key))
        scale = rect.height() / (hi - lo)
        bottom = rect.bottom()
        x0 = rect.left()
        width = rect.width()
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        # 仅按当前线型按需构建几何（省去无用 QPainterPath 开销）
        path = QPainterPath()
        mean = QPainterPath()
        scatter = QPolygonF()
        valid_points: list[QPointF] = []
        previous: tuple[float, float, float, float] | None = None
        times = cache.times
        mins, maxs, means = cache.mins, cache.maxs, cache.means
        count = min(len(times), len(mins), len(maxs), len(means))
        for index in range(count):
            t = float(times[index])
            vmin, vmax, vmean = mins[index], maxs[index], means[index]
            if not (_finite(vmin) and _finite(vmax)):
                # 空像素桶（该时间片内没有 CAN 帧到达）不是断线；保留 previous，
                # 避免 50ms/100ms/1000ms 低频信号或放大视口时相邻采样点无法连线而整条消失。
                continue
            x = x0 + (t - t0) / span * width
            ymin = bottom - (float(vmin) - lo) * scale
            ymax = bottom - (float(vmax) - lo) * scale
            ymean = bottom - (float(vmean) - lo) * scale if _finite(vmean) else (ymin + ymax) * 0.5
            if active_style == "scatter":
                scatter.append(QPointF(x, ymean))
            elif active_style == "step":
                if previous is None:
                    path.moveTo(x, ymin)
                    mean.moveTo(x, ymean)
                else:
                    prev_x, _prev_ymin, _prev_ymax, prev_ymean = previous
                    # ZOH：沿上一桶代表值水平走到当前 x，再连接当前桶 min/max 竖线
                    path.moveTo(prev_x, prev_ymean)
                    path.lineTo(x, prev_ymean)
                    path.lineTo(x, ymin)
                    mean.lineTo(x, ymean)
                if abs(ymax - ymin) > 0.25:
                    path.moveTo(x, ymax)
                    path.lineTo(x, ymin)
            else:
                if previous is None:
                    path.moveTo(x, ymin)
                    mean.moveTo(x, ymean)
                else:
                    path.lineTo(x, ymin)
                    mean.lineTo(x, ymean)
                if abs(ymax - ymin) > 0.25:
                    path.lineTo(x, ymax)
            if len(valid_points) < 2:
                valid_points.append(QPointF(x, ymean))
            previous = (x, ymin, ymax, ymean)
        single_pt = valid_points[0] if len(valid_points) == 1 else None
        entry = {
            "data": self._data_version,
            "layout": self._layout_version,
            "style": active_style,
            "path": path,
            "mean": mean,
            "scatter": scatter,
            "single_pt": single_pt,
        }
        self._geometry[key] = entry
        return entry

    # ----------------------------------------------------------- 绘制 ----
    def _can_use_backing_buffer(self) -> bool:
        """静态波形离屏缓冲：画布高度不大时启用，十字线/框选/A-B 游标零重绘波形。"""
        w, h = self.width(), self.height()
        return 16 <= w <= 4096 and 16 <= h <= 2400

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if not self._keys or not self.any_visible():
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._draw_center_message(painter, "无可见信号 · 请在右侧面板勾选要查看的信号")
            painter.end()
            return
        if self._can_use_backing_buffer() and self._mode != "lanes":
            dpr = max(1.0, float(self.devicePixelRatioF()))
            key = (self.width(), self.height(), round(dpr, 2),
                   self._data_version, self._layout_version,
                   pal.mode, self._show_mean, self._highlight_key)
            if self._backing_pixmap is None or self._backing_key != key:
                pm = QPixmap(int(round(self.width() * dpr)), int(round(self.height() * dpr)))
                pm.setDevicePixelRatio(dpr)
                pm.fill(QColor(pal.plot_bg))
                bp = QPainter(pm)
                bp.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                bp.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                self._paint_overlay(bp)
                bp.end()
                self._backing_pixmap = pm
                self._backing_key = key
            painter.drawPixmap(0, 0, self._backing_pixmap)
        elif self._mode == "lanes":
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._paint_lanes(painter, QRectF(event.rect()))
        else:
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._paint_overlay(painter)

        time_rect = self._time_rect()
        if self._ab_enabled or self._cursor_a is not None or self._cursor_b is not None:
            self._draw_ab_cursors(painter, time_rect)
        if self._hover_t is not None and self._hover_pos is not None:
            self._draw_crosshair(painter, time_rect)
            self._draw_hover_hud(painter, time_rect)
        if self._select_anchor is not None and self._select_pos is not None:
            self._draw_selection(painter)
        painter.end()

    def _paint_overlay(self, painter: QPainter) -> None:
        pal = theme_tokens.current()
        rect = self._overlay_rect()
        self._plot_rect = rect
        if rect.width() <= 12 or rect.height() <= 12:
            return
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
        else:
            axes, mapping = [], {}
        if self._mode == "single_axis":
            lo, hi = self._y_range(self.visible_keys()[0]) if self.visible_keys() else (0.0, 1.0)
            fallback_color = pal.series_palette[0]
            axes = [{"unit": "混合量纲" if self.mixed_units() else
                     ((self._signal_meta.get(self.visible_keys()[0], {}).get("unit") or "数值")
                      if self.visible_keys() else "数值"),
                     "vmin": lo, "vmax": hi, "normalized": False,
                     "color": self._styles.get(self.visible_keys()[0],
                                               SeriesStyle(fallback_color)).color
                     if self.visible_keys() else fallback_color}]
        painter.fillRect(rect, QColor(pal.plot_lane_even))
        self._draw_grid(painter, rect)
        self._draw_time_grid(painter, rect)
        self._draw_axes(painter, rect, axes)
        self._draw_time_axis(painter, rect, at_top=False)
        painter.save()
        painter.setClipRect(rect)
        for key in self.visible_keys():
            self._draw_series(painter, key)
        painter.restore()
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawRect(rect)

    def _paint_lanes(self, painter: QPainter, clip: QRectF) -> None:
        pal = theme_tokens.current()
        lanes = self._lane_rects()
        if not lanes:
            return
        self._plot_rect = QRectF(LANE_LEFT, PLOT_TOP,
                                 max(10.0, self.width() - LANE_LEFT - 16.0),
                                 max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        for index, (key, rect) in enumerate(lanes):
            if rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            bg = pal.plot_lane_even if index % 2 == 0 else pal.plot_lane_odd
            painter.fillRect(rect, QColor(bg))
            self._draw_time_grid(painter, rect)
            painter.setPen(QPen(QColor(pal.plot_border)))
            painter.drawRect(rect)
            self._draw_lane_axis(painter, key, rect)
            painter.save()
            painter.setClipRect(rect)
            self._draw_series(painter, key)
            painter.restore()
        # 粘性顶部时间轴：滚动查看靠下车道时，时间刻度始终固定贴在视口顶部。
        sticky_top = max(0.0, clip.top())
        header_rect = QRectF(0.0, sticky_top, self.width(), PLOT_TOP)
        painter.fillRect(header_rect, QColor(pal.plot_bg))
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawLine(QPointF(0.0, sticky_top + PLOT_TOP - 1.0),
                         QPointF(self.width(), sticky_top + PLOT_TOP - 1.0))
        axis_ref = QRectF(self._plot_rect.left(), sticky_top + PLOT_TOP,
                          self._plot_rect.width(), self._plot_rect.height())
        self._draw_time_axis(painter, axis_ref, at_top=True)

    def _draw_center_message(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(theme_tokens.current().plot_axis_text))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def _draw_time_grid(self, painter: QPainter, rect: QRectF) -> None:
        pen = QPen(QColor(theme_tokens.current().plot_grid))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        for tick in range(1, TICK_COUNT):
            fraction = tick / TICK_COUNT
            x = rect.left() + fraction * rect.width()
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

    def _draw_grid(self, painter: QPainter, rect: QRectF) -> None:
        pen = QPen(QColor(theme_tokens.current().plot_grid))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        for tick in range(1, TICK_COUNT - 1):
            fraction = tick / (TICK_COUNT - 1)
            y = rect.bottom() - fraction * rect.height()
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

    def _draw_axes(self, painter: QPainter, rect: QRectF, axes: list[dict]) -> None:
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        painter.setFont(font)
        for axis_index, axis in enumerate(axes):
            x = rect.left() - axis_index * AXIS_WIDTH
            color = QColor(axis.get("color") or pal.plot_axis_text)
            pen = QPen(color)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            lo, hi = _safe_range(axis["vmin"], axis["vmax"])
            if axis.get("normalized"):
                ticks = [lo + (hi - lo) * tick / (TICK_COUNT - 1)
                         for tick in range(TICK_COUNT)]
                decimals = 0
            else:
                ticks, decimals = _nice_ticks(lo, hi, TICK_COUNT)
            for value in ticks:
                y = rect.bottom() - (value - lo) / (hi - lo) * rect.height()
                painter.drawLine(QPointF(x - 4, y), QPointF(x + 2, y))
                label = (f"{value:.0f}%" if axis.get("normalized")
                         else _fmt_num(value, decimals))
                clamped_y = max(rect.top() + 8.0, min(rect.bottom() - 8.0, y))
                painter.drawText(QRectF(x - AXIS_WIDTH + 2, clamped_y - 8, AXIS_WIDTH - 10, 16),
                                 int(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter), label)
            painter.drawText(QRectF(x - AXIS_WIDTH, rect.top() - 22, AXIS_WIDTH, 16),
                             int(Qt.AlignmentFlag.AlignCenter), str(axis.get("unit") or ""))

    def _draw_lane_axis(self, painter: QPainter, key: str, rect: QRectF) -> None:
        pal = theme_tokens.current()
        meta = self._signal_meta.get(key, {})
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        lo, hi = _safe_range(*self._y_range(key))
        color = QColor(style.color)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        bar_h = max(12.0, min(rect.height() - 12.0, 28.0))
        painter.drawRoundedRect(QRectF(6.0, rect.top() + 6.0, 3.0, bar_h), 1.5, 1.5)
        painter.restore()

        title_font = _scaled_font(self.font(), -1.0, weight=QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(color)
        name = str(meta.get("signal") or key)
        unit = (meta.get("unit") or "").strip()
        raw_title = f"{name}" + (f" [{unit}]" if unit else "")
        title_w = max(40, int(LANE_LEFT - 76))
        elided = QFontMetrics(title_font).elidedText(
            raw_title, Qt.TextElideMode.ElideRight, title_w)
        painter.drawText(QRectF(14, rect.top() + 4, title_w, 18),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         elided)

        tick_font = _scaled_font(self.font(), -2.0)
        painter.setFont(tick_font)
        painter.setPen(QColor(pal.plot_axis_text))
        ticks, decimals = _nice_ticks(lo, hi, 3)
        last_y = -1e9
        for value in sorted(ticks, reverse=True):
            y = rect.bottom() - (value - lo) / (hi - lo) * rect.height()
            clamped_y = max(rect.top() + 9.0, min(rect.bottom() - 9.0, y))
            if clamped_y - last_y < 14.0:
                continue
            last_y = clamped_y
            painter.drawText(QRectF(LANE_LEFT - 68, clamped_y - 8, 60, 16),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             _fmt_num(value, decimals))

    def _draw_time_axis(self, painter: QPainter, rect: QRectF, *, at_top: bool) -> None:
        font = _scaled_font(self.font(), -2.0)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        painter.setPen(QColor(theme_tokens.current().plot_axis_text))
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        ticks, decimals = _nice_ticks(t0, t1, TICK_COUNT + 1)
        last_right = -1e9
        for t in ticks:
            fraction = (t - t0) / span
            if fraction < -0.02 or fraction > 1.02:
                continue
            label = format_tick_time(t, self._time_format, self._t_min_str,
                                     decimals=decimals, raw_min=self._raw_min)
            x = rect.left() + max(0.0, min(1.0, fraction)) * rect.width()
            width = metrics.horizontalAdvance(label) + 10
            left = min(max(rect.left(), x - width / 2.0), rect.right() - width)
            if left < last_right + 4.0:
                continue
            last_right = left + width
            y = (rect.top() - 22.0) if at_top else (rect.bottom() + 6.0)
            painter.drawText(QRectF(left, y, width, 16),
                             int(Qt.AlignmentFlag.AlignCenter), label)

    def _draw_series(self, painter: QPainter, key: str) -> None:
        entry = self._ensure_geometry(key)
        if entry is None:
            return
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        color = QColor(style.color)
        highlighted = bool(self._highlight_key and self._highlight_key == key)
        dimmed = bool(self._highlight_key and self._highlight_key != key and self._mode != "lanes")
        if dimmed:
            color.setAlpha(78)
        pen = QPen(color)
        pen.setWidthF(2.4 if highlighted else 1.5)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        active_style = entry.get("style", style.line_style)
        if active_style == "scatter":
            pts: QPolygonF = entry["scatter"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            r = 2.6 if highlighted else 2.0
            for idx in range(pts.size()):
                pt = pts.at(idx)
                painter.drawEllipse(pt, r, r)
        else:
            painter.drawPath(entry["path"])
            # 单点信号退化保护：即使折线/阶梯模式也画实心圆点，避免画布完全空白
            single_pt = entry.get("single_pt")
            if single_pt is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(single_pt, 3.2, 3.2)
        if self._show_mean and active_style != "scatter" and not entry["mean"].isEmpty():
            mean_color = QColor(color)
            mean_color.setAlpha(42 if dimmed else MEAN_ALPHA)
            mean_pen = QPen(mean_color)
            mean_pen.setWidthF(1.1)
            mean_pen.setCosmetic(True)
            painter.setPen(mean_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(entry["mean"])

    def _draw_ab_cursors(self, painter: QPainter, rect: QRectF) -> None:
        if rect.width() <= 1:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        painter.save()
        painter.setFont(font)
        for tag, t_val, col_hex in (("A", self._cursor_a, pal.accent),
                                    ("B", self._cursor_b, pal.warning)):
            if t_val is None:
                continue
            x = rect.left() + (t_val - self._view[0]) / span * rect.width()
            if not (rect.left() - 1 <= x <= rect.right() + 1):
                continue
            c = QColor(col_hex)
            pen = QPen(c, 1.4)
            pen.setStyle(Qt.PenStyle.DashDotLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            badge = QRectF(x - 9.0, rect.top() + 2.0, 18.0, 16.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(c)
            painter.drawRoundedRect(badge, 3.0, 3.0)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), tag)
        painter.restore()

    def _draw_hover_hud(self, painter: QPainter, rect: QRectF) -> None:
        """叠加模式下在十字线旁绘制紧凑时间角标（车道模式已有底部完整读数条）。"""
        hover_t = self._hover_t
        if hover_t is None or self._hover_pos is None or rect.width() < 120:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        x = rect.left() + (hover_t - self._view[0]) / span * rect.width()
        if not (rect.left() <= x <= rect.right()):
            return
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        metrics = QFontMetrics(font)
        decimals = max(2, min(6, -int(math.floor(math.log10(span))) + 2)) if span > 0 else 3
        text = format_tick_time(hover_t, self._time_format, self._t_min_str,
                                decimals=decimals, raw_min=self._raw_min)
        tw = metrics.horizontalAdvance(text) + 12
        th = 18
        bx = min(max(rect.left() + 4.0, x - tw / 2.0), rect.right() - tw - 4.0)
        by = rect.bottom() - th - 4.0 if self._mode != "lanes" else rect.top() + 4.0
        painter.save()
        painter.setFont(font)
        bg = QColor(pal.surface)
        bg.setAlpha(232)
        painter.setPen(QPen(QColor(pal.border_hover), 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(QRectF(bx, by, tw, th), 4.0, 4.0)
        painter.setPen(QColor(pal.text_primary))
        painter.drawText(QRectF(bx, by, tw, th), int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()

    def _draw_crosshair(self, painter: QPainter, rect: QRectF) -> None:
        hover_t = self._hover_t
        if hover_t is None or rect.width() <= 1:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        x = rect.left() + (hover_t - self._view[0]) / span * rect.width()
        if not (rect.left() - 1 <= x <= rect.right() + 1):
            return
        pen = QPen(QColor(theme_tokens.current().plot_crosshair))
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        if self._hover_pos is not None:
            y = max(rect.top(), min(rect.bottom(), self._hover_pos.y()))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

    def _selection_rect(self) -> QRectF:
        if self._select_anchor is None or self._select_pos is None:
            return QRectF()
        box = QRectF(self._select_anchor, self._select_pos).normalized()
        plot = self._time_rect()
        if plot.width() <= 1 or plot.height() <= 1:
            return QRectF()
        return box.intersected(plot)

    def _draw_selection(self, painter: QPainter) -> None:
        """B：虚线框 + 半透明填充；纵向不足 16px 时自动切换为水平仅缩放时间轴。"""
        box = self._selection_rect()
        if box.width() < 1:
            return
        plot = self._time_rect()
        x_only = box.height() < 16.0
        draw_box = QRectF(box.left(), plot.top(), box.width(), plot.height()) if x_only else box
        if draw_box.height() < 1:
            return
        pal = theme_tokens.current()
        painter.save()
        painter.setClipRect(plot)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(*pal.plot_select_fill)))
        painter.drawRect(draw_box)
        pen = QPen(QColor(pal.plot_select_stroke))
        pen.setStyle(Qt.PenStyle.DashLine)
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(draw_box)
        if x_only and draw_box.width() > 64:
            font = _scaled_font(self.font(), -2.0)
            painter.setFont(font)
            painter.setPen(QColor(pal.plot_select_stroke))
            painter.drawText(QRectF(draw_box.left(), draw_box.top() + 4, draw_box.width(), 16),
                             int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                             "仅缩放时间轴")
        painter.restore()

    # ------------------------------------------------- 固定读数条 ----
    def _signal_label(self, key: str) -> str:
        meta = self._signal_meta.get(key, {})
        return str(meta.get("signal") or key)

    def _readout_groups(self) -> list[tuple[str, str]]:
        """所有三种模式下均返回全部可见信号（避免叠加模式只显示第 1 条信号值）。"""
        return [(self._signal_label(key), key) for key in self.visible_keys()]

    @staticmethod
    def _bucket_sample(cache: SeriesCache, index: int) -> float | None:
        """桶读数：mean 优先，缺失时退回 min/max 中点；空桶向两侧再看 4 个。"""
        if index < 0:
            return None
        for offset in (0, -1, 1, -2, 2, -3, 3, -4, 4):
            position = index + offset
            if position < 0 or position >= len(cache.times):
                continue
            value = cache.means[position] if position < len(cache.means) else None
            if _finite(value):
                return float(value)
            low = cache.mins[position] if position < len(cache.mins) else None
            high = cache.maxs[position] if position < len(cache.maxs) else None
            if _finite(low) and _finite(high):
                return (float(low) + float(high)) / 2.0
            if _finite(low):
                return float(low)
            if _finite(high):
                return float(high)
        return None

    def _readout_text(self) -> str:
        """E：``t = …`` + 各可见信号实时数值；若激活 A/B 双游标则追加 Δt / 1/Δt / Δy。"""
        parts: list[str] = []
        if self._cursor_a is not None and self._cursor_b is not None:
            dt = self._cursor_b - self._cursor_a
            abs_dt = abs(dt)
            dt_str = (f"{dt * 1000.0:+.3f} ms" if abs_dt < 1.0 else f"{dt:+.4f} s")
            freq_str = f" ({1.0 / abs_dt:.2f} Hz)" if abs_dt > 1e-9 else ""
            parts.append(f"Δt(A→B) = {dt_str}{freq_str}")
            for label, key in self._readout_groups()[:4]:
                cache = self._cache.get(key)
                if cache is None or not cache.times:
                    continue
                va = self._bucket_sample(cache, self._nearest_index(cache.times, self._cursor_a))
                vb = self._bucket_sample(cache, self._nearest_index(cache.times, self._cursor_b))
                if va is not None and vb is not None:
                    lo, hi = self._y_range(key)
                    parts.append(f"Δ{label} = {_fmt_readout(vb - va, lo, hi)}")
            return "   ".join(parts)
        hover_t = self._readout_t
        if hover_t is None or not self._keys:
            if self._ab_enabled:
                return "A/B 游标模式：点击曲线区依次放置游标 A 与游标 B（按 Esc 清除）"
            return ""
        span = max(1e-12, self._view[1] - self._view[0])
        decimals = max(3, min(6, -int(math.floor(math.log10(span))) + 2))
        parts.append(
            f"t = {format_tick_time(hover_t, self._time_format, self._t_min_str, decimals=decimals, raw_min=self._raw_min)}"
        )
        groups = self._readout_groups()
        shown = 0
        for label, key in groups:
            cache = self._cache.get(key)
            if cache is None or not cache.times:
                continue
            index = self._nearest_index(cache.times, hover_t)
            if index < 0:
                continue
            value = self._bucket_sample(cache, index)
            lo, hi = self._y_range(key)
            parts.append(f"{label} = {_fmt_readout(value, lo, hi)}")
            shown += 1
            if shown >= 10:
                remaining = len(groups) - shown
                if remaining > 0:
                    parts.append(f"… +{remaining}")
                break
        return "   ".join(parts)

    def _publish_readout(self) -> None:
        try:
            self.readout_changed.emit(self._readout_text())
        except RuntimeError:  # 窗口正在销毁
            return

    @staticmethod
    def _nearest_index(times: list, t: float) -> int:
        if not times:
            return -1
        position = bisect.bisect_left(times, t)
        if position <= 0:
            return 0
        if position >= len(times):
            return len(times) - 1
        before, after = times[position - 1], times[position]
        return position if abs(after - t) < abs(before - t) else position - 1

    # ----------------------------------------------------------- 交互 ----
    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.wheel_at(event.position(), event.angleDelta().y())
        event.accept()

    def wheel_at(self, position: QPointF, delta: int) -> None:
        """A：X 轴带只缩 X；Y 轴带只缩该轴的 Y；其他区域保持整体缩放。"""
        if not delta:
            return
        factor = 0.8 if delta > 0 else 1.25
        if self._time_axis_band().contains(position):
            self.zoom_at(factor, position.x(), fetch=True, coarse=True)
            return
        for _axis_id, keys, band in self._y_axis_bands():
            if not keys or band.width() <= 1 or band.height() <= 1:
                continue
            if not band.contains(position):
                continue
            # fraction：底边 = 0（lo），顶边 = 1（hi），与锚点公式一致。
            fraction = (band.bottom() - position.y()) / band.height()
            self._zoom_y_axis(keys, factor, fraction)
            return
        self.zoom_at(factor, position.x(), fetch=True, coarse=True)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if (self._ab_enabled and event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            rect = self._time_rect()
            if rect.width() > 1 and rect.contains(position):
                fraction = max(0.0, min(1.0, (position.x() - rect.left()) / rect.width()))
                t_val = self._view[0] + fraction * (self._view[1] - self._view[0])
                if self._ab_next_is_a:
                    self._cursor_a = t_val
                    self._ab_next_is_a = False
                else:
                    self._cursor_b = t_val
                    self._ab_next_is_a = True
                self._publish_readout()
                self.update()
                event.accept()
                return
        shift_left = (event.button() == Qt.MouseButton.LeftButton
                      and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        if shift_left or event.button() == Qt.MouseButton.RightButton:
            # B：先判选框状态，再判平移 anchor；两个状态机互斥。
            self._drag_anchor = None
            self._select_anchor = position
            self._select_pos = position
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._select_anchor = None
            self._select_pos = None
            self._drag_anchor = position
            self._drag_view = [self._view[0], self._view[1]]
            self._push_undo()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if self._select_anchor is not None:
            # 框选期间只画框，绝不动 _view（否则每次 move 都重建全部 QPainterPath）。
            self._select_pos = position
            self.update()
            return
        if self._drag_anchor is not None:
            rect = self._time_rect()
            if rect.width() > 1:
                span = self._drag_view[1] - self._drag_view[0]
                shift = -(position.x() - self._drag_anchor.x()) / rect.width() * span
                self._view = [self._drag_view[0] + shift, self._drag_view[1] + shift]
                self._prune_view()
                self._schedule_coarse_fetch()
                self._schedule_refine(140)
            return
        rect = self._time_rect()
        fraction = (position.x() - rect.left()) / max(1.0, rect.width())
        if -0.05 <= fraction <= 1.05:
            self._hover_t = self._view[0] + max(0.0, min(1.0, fraction)) * (
                self._view[1] - self._view[0])
            self._hover_pos = position
            self._readout_t = self._hover_t
            self._publish_readout()
        else:
            self._hover_t = None
            self._hover_pos = None
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        release = event.button()
        if self._select_anchor is not None and release in (
                Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            anchor = self._select_anchor
            position = self._select_pos if self._select_pos is not None else anchor
            self._select_anchor = None
            self._select_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._commit_selection(anchor, position)
            self.update()
            event.accept()
            return
        if release == Qt.MouseButton.LeftButton:
            was_dragging = self._drag_anchor is not None
            self._drag_anchor = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_dragging:
                # A3：松手后用实际像素宽度精化一次（取消还在排队的粗粒度精化）。
                self._pan_timer.stop()
                self._pending_coarse_fetch = False
                self._refine_timer.stop()
                self._coarse = False
                self._request_view(self._actual_width(), force=True)
                self._publish_readout()
        super().mouseReleaseEvent(event)

    def _commit_selection(self, anchor: QPointF, position: QPointF) -> None:
        """B：像素 → 数据域；X 排序；纵向 >= 16px 时同时写 Y 覆盖，否则仅缩放时间轴。"""
        rect = self._time_rect()
        if rect.width() <= 2 or rect.height() <= 2:
            return
        left = max(rect.left(), min(anchor.x(), position.x()))
        right = min(rect.right(), max(anchor.x(), position.x()))
        top = max(rect.top(), min(anchor.y(), position.y()))
        bottom = min(rect.bottom(), max(anchor.y(), position.y()))
        width = right - left
        height = bottom - top
        if width < 4:
            return                     # 误触
        span = self._view[1] - self._view[0]
        t0 = self._view[0] + (left - rect.left()) / rect.width() * span
        t1 = self._view[0] + (right - rect.left()) / rect.width() * span
        if t1 <= t0:
            return
        self._push_undo()
        self._view = [t0, t1]
        self._prune_view()
        if height >= 16.0:
            self._apply_y_selection(top, bottom)
        # X 变了：必须重新取数。
        self._pan_timer.stop()
        self._pending_coarse_fetch = False
        self._refine_timer.stop()
        self._coarse = False
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()

    def _apply_y_selection(self, top: float, bottom: float) -> None:
        """把选框纵向范围换算成 Y 覆盖；按模式写满该轴的可见 key。"""
        changed = False
        for _axis_id, keys, band in self._y_axis_bands():
            if not keys or band.height() <= 1:
                continue
            band_top = max(band.top(), top)
            band_bottom = min(band.bottom(), bottom)
            if band_bottom - band_top < 4:
                continue
            lo, hi = self._y_range(keys[0])
            if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
                continue
            y_lo = lo + (band.bottom() - band_bottom) / band.height() * (hi - lo)
            y_hi = lo + (band.bottom() - band_top) / band.height() * (hi - lo)
            if not (math.isfinite(y_lo) and math.isfinite(y_hi)) or y_hi <= y_lo:
                continue
            for key in keys:
                self._y_override[key] = (y_lo, y_hi)
            changed = True
        if changed:
            self._invalidate_layout()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._refine_timer.stop()
            self._coarse = False
            self.fit_all()
            # Qt 的默认实现会把双击转发成一次 mousePressEvent：那会让 _drag_anchor 被设上、
            # 光标变抓手，并在随后的抬起里多触发一次 view() 取数。双击语义已由 fit_all 完成，
            # 这里直接接受并返回，不再转发。
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # E：十字线隐藏，但读数条保留最后一次数值。
        self._hover_t = None
        self._hover_pos = None
        self.update()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        width = int(event.size().width())
        width_changed = width != self._last_width
        self._last_width = width
        self._invalidate_layout()
        # B4：模式切换可能让竖向滚动条出现/消失，从而改变画布宽度；
        # 这不是"窗口变化"，绝不能因此重新取数。用顶层窗口尺寸区分两者。
        window = self.window()
        window_size = ((int(window.width()), int(window.height()))
                       if window is not None else (width, int(self.height())))
        first_layout = self._last_window_size is None
        window_changed = window_size != self._last_window_size
        self._last_window_size = window_size
        if (width_changed and self._session is not None
                and (window_changed or first_layout)):
            self._schedule_refine(40)
        super().resizeEvent(event)


# ---------------------------------------------------------------------------
# 后台 add_signals：勾选未缓存信号时绝不冻结已有信号的缩放/平移
# ---------------------------------------------------------------------------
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
            info = self._session.info()
            self.done.emit({"result": dict(result), "stats": stats,
                            "info": info, "keys": list(self._keys)})
        except Exception as exc:  # noqa: BLE001 - 后台失败只提示，不影响已有曲线
            self.failed.emit(f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# 预览窗口
# ---------------------------------------------------------------------------
class PreviewWindow(QWidget):
    """独立预览窗口：顶栏信息 + 画布 + 单复选框信号面板 + 内联缓存横幅。"""

    closed = Signal()
    settings_changed = Signal(dict)
    #: F1：三个动作通过信号交给 main（session 生命周期在 main 里管理）。
    budget_retry_requested = Signal(int)
    reduce_selection_requested = Signal()
    no_cache_requested = Signal()

    def __init__(self, session=None, *, info: dict | None = None,
                 stats: list[dict] | None = None, config: dict | None = None,
                 initial_keys: list[str] | None = None,
                 time_format: str = "relative_s",
                 time_format_choices: list[tuple[str, str]] | None = None,
                 cache_budget_mb: int = 200,
                 format_meta: dict | None = None,
                 static_data: dict | None = None,
                 view_settings: dict | None = None,
                 on_refetch=None,
                 error_message: str | None = None,
                 error_code: str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("plotWindow")
        self.setWindowTitle("Fast BLF Converter · 数据预览")
        self.resize(1300, 780)

        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        self._config = dict(config or {})
        self._initial_keys = list(initial_keys or [])
        self._format_meta = dict(format_meta or {})
        self._static_data = static_data
        self._on_refetch = on_refetch
        self._cache_budget_mb = int(cache_budget_mb or 200)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._time_format = str(time_format or "relative_s")
        self._choices = list(time_format_choices or TIME_FORMAT_CHOICES)
        if view_settings:
            self._view_settings = dict(view_settings)
        else:
            # 跨进程记住"显示模式 / 颜色 / 线型"，但不恢复可见性：
            # E4 要求新开预览默认最多 3 条可见，可见性只由本次勾选 / 命名预设决定。
            saved = load_view_settings()
            self._view_settings = {key: value for key, value in saved.items()
                                   if key not in ("visible", "order")}
        self._error_code = error_code
        self._closed = False
        self._add_worker: AddSignalsWorker | None = None
        self._pending_keys: list[str] = []
        self._prefetch_idle_ticks = 0
        self._loading_keys: set[str] = set()
        self._last_time_format_ms = 0.0
        self._solo_backup: dict[str, bool] | None = None
        self._solo_key: str | None = None

        self._build_ui()
        self._setup_shortcuts()
        self._restore_window_prefs()
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setInterval(250)
        self._prefetch_timer.timeout.connect(self._poll_prefetch)
        self._prefetch_seen_busy = False
        # 设置落盘做 300ms 防抖：勾选 / 改色不该每次都同步写磁盘。
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(300)
        self._settings_timer.timeout.connect(self._save_view_settings_now)

        if error_message:
            self._show_error(error_message, error_code)
        elif static_data is not None:
            self.set_static_data(static_data, time_format=self._time_format,
                                 settings=self._view_settings)
            self.show_notice("未建缓存：切换时间口径需重新取数")
        elif session is not None:
            self.set_session(session, self._info, self._stats, self._config,
                             self._initial_keys, format_meta=self._format_meta,
                             settings=self._view_settings)
        else:
            self._show_error("没有可用的预览会话", error_code)

    # ----------------------------------------------------------- UI ----
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        top = QFrame(self)
        top.setObjectName("plotTopBar")
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(12, 9, 12, 9)
        top_layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl_t = QLabel("时间口径", top)
        lbl_t.setObjectName("fieldLabel")
        row.addWidget(lbl_t)
        self.combo_time = QComboBox(self)
        self.combo_time.setMinimumWidth(164)
        for label, value in self._choices:
            self.combo_time.addItem(label, value)
        self.combo_time.setToolTip("切换时间显示方式")
        self.combo_time.currentIndexChanged.connect(self._on_time_format_changed)
        row.addWidget(self.combo_time)
        row.addSpacing(6)
        lbl_m = QLabel("显示模式", top)
        lbl_m.setObjectName("fieldLabel")
        row.addWidget(lbl_m)
        self.combo_mode = QComboBox(self)
        self.combo_mode.setMinimumWidth(156)
        for label, value in DISPLAY_MODES:
            self.combo_mode.addItem(label, value)
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)
        row.addWidget(self.combo_mode)
        row.addStretch(1)
        self.lbl_window = QLabel("窗口 —")
        self.lbl_window.setObjectName("plotWindowLabel")
        self.lbl_full = QLabel("全量 —")
        self.lbl_full.setObjectName("plotFullLabel")
        self.lbl_visible = QLabel("可见 0 条 · 0 点")
        self.lbl_visible.setObjectName("plotVisibleLabel")
        self.lbl_cache = QLabel("缓存 —")
        self.lbl_cache.setObjectName("plotCacheLabel")
        for label in (self.lbl_window, self.lbl_full, self.lbl_visible, self.lbl_cache):
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            row.addWidget(label)
        top_layout.addLayout(row)

        self.lbl_warn = QLabel("")
        self.lbl_warn.setObjectName("plotWarn")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setVisible(False)
        top_layout.addWidget(self.lbl_warn)
        self.lbl_loading = QLabel("")
        self.lbl_loading.setObjectName("plotLoading")
        self.lbl_loading.setWordWrap(True)
        self.lbl_loading.setVisible(False)
        top_layout.addWidget(self.lbl_loading)
        outer.addWidget(top)

        # F1：缓存超额的内联横幅（绝不是 QMessageBox）。
        self.banner = QFrame(self)
        self.banner.setObjectName("plotBanner")
        banner_layout = QVBoxLayout(self.banner)
        banner_layout.setContentsMargins(10, 7, 10, 7)
        banner_layout.setSpacing(5)
        self.banner_label = QLabel("")
        self.banner_label.setObjectName("plotBannerText")
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_raise = QPushButton("提高上限并重试", self)
        self.btn_raise.setObjectName("plotBannerButton")
        self.btn_raise.clicked.connect(self._on_raise_budget)
        self.btn_reduce = QPushButton("只预览更少报文", self)
        self.btn_reduce.setObjectName("plotBannerButton")
        self.btn_reduce.clicked.connect(self.reduce_selection_requested.emit)
        self.btn_nocache = QPushButton("不建缓存继续（较慢）", self)
        self.btn_nocache.setObjectName("plotBannerButton")
        self.btn_nocache.clicked.connect(self.no_cache_requested.emit)
        actions.addWidget(self.btn_raise)
        actions.addWidget(self.btn_reduce)
        actions.addWidget(self.btn_nocache)
        actions.addStretch(1)
        banner_layout.addLayout(actions)
        self.banner.setVisible(False)
        outer.addWidget(self.banner)

        # 主体：可拖动分栏（左：画布+固定读数一体化卡片；右：信号面板卡片）
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.body_splitter.setChildrenCollapsible(False)
        self.body_splitter.setHandleWidth(10)

        plot_card = QFrame(self.body_splitter)
        plot_card.setObjectName("plotCard")
        area_layout = QVBoxLayout(plot_card)
        area_layout.setContentsMargins(0, 0, 0, 0)
        area_layout.setSpacing(0)

        self.scroll = PlotScrollArea(plot_card)
        self.scroll.setObjectName("plotScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = PlotCanvas(self, time_format=self._time_format)
        self.canvas.setObjectName("plotCanvas")
        self.canvas.view_refreshed.connect(self._update_top_info)
        self.scroll.setWidget(self.canvas)
        area_layout.addWidget(self.scroll, 1)

        self.readout = QLabel("移动光标至曲线区查看实时读数", plot_card)
        self.readout.setObjectName("plotReadout")
        self.readout.setFixedHeight(32)
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        self.readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        area_layout.addWidget(self.readout, 0)
        self.canvas.readout_changed.connect(
            lambda text: self.readout.setText(text or "移动光标至曲线区查看实时读数"))

        self.panel = SignalPanel(self.body_splitter)
        self.panel.all_toggled.connect(self._on_all_toggled)
        self.panel.visibility_toggled.connect(self._on_visibility_toggled)
        self.panel.color_changed.connect(self._on_color_changed)
        self.panel.line_style_changed.connect(self._on_line_style_changed)
        self.panel.hovered_changed.connect(self.canvas.set_highlight_key)
        self.panel.solo_requested.connect(self._on_solo_requested)
        self.panel.order_changed.connect(self._on_order_changed)

        self.body_splitter.addWidget(plot_card)
        self.body_splitter.addWidget(self.panel)
        self.body_splitter.setStretchFactor(0, 75)
        self.body_splitter.setStretchFactor(1, 25)
        self.body_splitter.setSizes([940, 320])
        outer.addWidget(self.body_splitter, 1)

        # 底部独立控制底座卡片
        bottom_bar = QFrame(self)
        bottom_bar.setObjectName("plotBottomBar")
        controls = QHBoxLayout(bottom_bar)
        controls.setContentsMargins(14, 8, 14, 8)
        controls.setSpacing(8)
        self.chk_mean = QCheckBox("叠加均值线", bottom_bar)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(self._on_show_mean)
        controls.addWidget(self.chk_mean)

        bdiv = QFrame(bottom_bar)
        bdiv.setObjectName("vDivider")
        bdiv.setFixedHeight(16)
        controls.addWidget(bdiv)

        self.btn_fit_x = QPushButton("FIT X", bottom_bar)
        self.btn_fit_x.setObjectName("plotFitButton")
        self.btn_fit_x.clicked.connect(self.canvas.fit_x)
        self.btn_fit_y = QPushButton("FIT Y", bottom_bar)
        self.btn_fit_y.setObjectName("plotFitButton")
        self.btn_fit_y.clicked.connect(self.canvas.fit_y)
        self.btn_fit_all = QPushButton("FIT ALL", bottom_bar)
        self.btn_fit_all.setObjectName("plotFitButton")
        self.btn_fit_all.setToolTip("全量复位（快捷键 R / F / 双击）")
        self.btn_fit_all.clicked.connect(self.canvas.fit_all)
        for button in (self.btn_fit_x, self.btn_fit_y, self.btn_fit_all):
            controls.addWidget(button)

        self.btn_ab = QToolButton(bottom_bar)
        self.btn_ab.setObjectName("filterChip")
        self.btn_ab.setText("A/B 游标")
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=13))
        self.btn_ab.setIconSize(QSize(13, 13))
        self.btn_ab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_ab.setCheckable(True)
        self.btn_ab.setToolTip("开启后左键点击曲线区依次放置游标 A/B，测量 Δt、频率与 Δy（Esc 清除）")
        self.btn_ab.toggled.connect(self.canvas.set_ab_mode)
        controls.addWidget(self.btn_ab)

        self.btn_undo = QToolButton(bottom_bar)
        self.btn_undo.setObjectName("panelActionBtn")
        self.btn_undo.setIcon(ui_icons.icon("undo", size=13))
        self.btn_undo.setToolTip("撤销视图缩放（Ctrl+Z）")
        self.btn_undo.clicked.connect(self.canvas.undo_view)
        controls.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(bottom_bar)
        self.btn_redo.setObjectName("panelActionBtn")
        self.btn_redo.setIcon(ui_icons.icon("redo", size=13))
        self.btn_redo.setToolTip("重做视图缩放（Ctrl+Y）")
        self.btn_redo.clicked.connect(self.canvas.redo_view)
        controls.addWidget(self.btn_redo)

        self._export_menu = QMenu(self)
        act_png = self._export_menu.addAction("导出当前视图 PNG…")
        act_png.triggered.connect(self.export_view_png)
        act_csv = self._export_menu.addAction("导出当前窗口 CSV…")
        act_csv.triggered.connect(self.export_window_csv)
        self.btn_export = QToolButton(bottom_bar)
        self.btn_export.setObjectName("panelActionBtn")
        self.btn_export.setText("导出")
        self.btn_export.setIcon(ui_icons.icon("download", size=13))
        self.btn_export.setIconSize(QSize(13, 13))
        self.btn_export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_export.setMenu(self._export_menu)
        controls.addWidget(self.btn_export)

        controls.addStretch(1)
        hint = QLabel("滚轮缩放 · 左键平移 · 右键框选 · 双击复位 · 双击信号独奏", bottom_bar)
        hint.setObjectName("hintLabel")
        controls.addWidget(hint)
        outer.addWidget(bottom_bar)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("R"), self, activated=self.canvas.fit_all)
        QShortcut(QKeySequence("F"), self, activated=self.canvas.fit_all)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape_pressed)
        QShortcut(QKeySequence("Left"), self, activated=lambda: self.canvas.pan_pixels(
            max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False))
        QShortcut(QKeySequence("Right"), self, activated=lambda: self.canvas.pan_pixels(
            -max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False))
        QShortcut(QKeySequence("+"), self, activated=lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False))
        QShortcut(QKeySequence("="), self, activated=lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False))
        QShortcut(QKeySequence("-"), self, activated=lambda: self.canvas.zoom_at(1.33, fetch=True, coarse=False))
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.canvas.undo_view)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.canvas.redo_view)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self.canvas.redo_view)

    def _on_escape_pressed(self) -> None:
        if self.canvas._select_anchor is not None:  # noqa: SLF001
            self.canvas._select_anchor = None  # noqa: SLF001
            self.canvas._select_pos = None  # noqa: SLF001
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
            self.canvas.update()
            return
        if self.canvas._cursor_a is not None or self.canvas._cursor_b is not None:  # noqa: SLF001
            self.canvas.clear_ab_cursors()
            return
        if self.btn_ab.isChecked():
            self.btn_ab.setChecked(False)

    def _restore_window_prefs(self) -> None:
        prefs = theme_tokens.load_ui_prefs()
        geom = prefs.get("plot_window")
        if isinstance(geom, dict):
            w, h = int(geom.get("w") or 0), int(geom.get("h") or 0)
            if w >= 720 and h >= 420:
                app = QApplication.instance()
                screen = app.primaryScreen() if isinstance(app, QApplication) else None
                if screen is not None:
                    avail = screen.availableGeometry()
                    w = min(w, avail.width())
                    h = min(h, avail.height())
                self.resize(w, h)
        sizes = prefs.get("plot_splitter")
        if (isinstance(sizes, list) and len(sizes) == 2
                and all(isinstance(v, (int, float)) and v >= 180 for v in sizes)):
            self.body_splitter.setSizes([int(sizes[0]), int(sizes[1])])

    def _save_window_prefs(self) -> None:
        try:
            theme_tokens.save_ui_prefs({
                "plot_window": {"w": int(self.width()), "h": int(self.height())},
                "plot_splitter": [int(v) for v in self.body_splitter.sizes()],
            })
        except Exception:  # noqa: BLE001
            pass

    def mark_inputs_stale(self, message: str) -> None:
        """主窗口修改了 BLF/DBC 时显示非阻断提醒横幅。"""
        if self._error_code is not None:
            return
        self.lbl_warn.setText(f"⚠ {message}")
        self.lbl_warn.setVisible(True)

    def export_view_png(self) -> None:
        """导出当前波形画布为高分辨率 PNG 截图。"""
        target, _flt = QFileDialog.getSaveFileName(
            self, "导出当前视图 PNG", "waveform_view.png", "PNG 图片 (*.png)")
        if not target:
            return
        if not target.lower().endswith(".png"):
            target += ".png"
        pm = self.canvas.grab()
        if pm.save(target, "PNG"):
            self.readout.setText(f"已导出视图 PNG：{target}")

    def export_window_csv(self) -> None:
        """把当前窗口可见信号的抽稀采样点（min/max/mean）导出为 CSV。"""
        vis_keys = self.canvas.visible_keys()
        if not vis_keys:
            self.readout.setText("当前没有可见信号可导出")
            return
        target, _flt = QFileDialog.getSaveFileName(
            self, "导出当前窗口 CSV", "waveform_window.csv", "CSV 表格 (*.csv)")
        if not target:
            return
        if not target.lower().endswith(".csv"):
            target += ".csv"
        caches = [(k, self.canvas.cache_for(k)) for k in vis_keys]
        caches = [(k, c) for k, c in caches if c is not None and c.times]
        if not caches:
            self.readout.setText("当前窗口无采样数据")
            return
        base_times = caches[0][1].times
        headers = ["timestamp"]
        for k, _c in caches:
            headers.extend([f"{k}_min", f"{k}_max", f"{k}_mean"])
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                for idx, t in enumerate(base_times):
                    t_out = (t + self.canvas._raw_min if self._time_format == "unix_s"  # noqa: SLF001
                             else t * 1000.0 if self._time_format == "relative_ms"
                             else t)
                    row: list = [t_out]
                    for _k, c in caches:
                        row.append(c.mins[idx] if idx < len(c.mins) else "")
                        row.append(c.maxs[idx] if idx < len(c.maxs) else "")
                        row.append(c.means[idx] if idx < len(c.means) else "")
                    writer.writerow(row)
            self.readout.setText(f"已导出当前窗口 CSV：{target}（{len(base_times)} 行）")
        except OSError as exc:
            self.readout.setText(f"导出 CSV 失败：{exc}")

    def apply_theme(self) -> None:
        """主窗口切换深/浅主题时，同步更新画布配色、默认曲线色板与面板图标。"""
        for key, style in self.canvas._styles.items():  # noqa: SLF001
            new_color = _remap_theme_color(style.color)
            if new_color != style.color:
                style.color = new_color
                self.panel.set_color(key, new_color)
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=13))
        self.btn_undo.setIcon(ui_icons.icon("undo", size=13))
        self.btn_redo.setIcon(ui_icons.icon("redo", size=13))
        self.btn_export.setIcon(ui_icons.icon("download", size=13))
        self.panel.refresh_theme()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        self._emit_settings()

    # ------------------------------------------------- 数据注入 / 同步 ----
    def _allowed_keys(self) -> list[str]:
        return _allowed_keys_from_selection(self._config.get("selected"), self._info)

    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    config: dict | None = None,
                    initial_keys: list[str] | None = None, *,
                    format_meta: dict | None = None,
                    settings: dict | None = None) -> None:
        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        if config is not None:
            self._config = dict(config)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._format_meta = dict(format_meta or self._format_meta)
        self._initial_keys = list(initial_keys or self._initial_keys)
        allowed = self._allowed_keys()
        first = [key for key in self._initial_keys if key in set(allowed)]
        if not first:
            first = allowed[:3]
        self.canvas.set_session(
            session, self._info, self._stats, allowed_keys=allowed,
            initial_keys=first, format_meta=self._format_meta,
            settings=settings or self._view_settings)
        self._initial_keys = first
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._schedule_prefetch_poll()
        # 预设里恢复出来的可见信号若尚未激活（例如 96 条里勾了 10 条），后台补加载。
        self._activate_keys(self.canvas.visible_keys())
        self._emit_settings()

    def set_static_data(self, data: dict | None, *, time_format: str | None = None,
                        settings: dict | None = None) -> None:
        self._session = None
        self._static_data = dict(data or {})
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._cache_bytes = 0
        self._cache_hit = False
        self.canvas.set_static_data(self._static_data, self._time_format,
                                    settings=settings or self._view_settings)
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._sync_prefetch_stopped()
        self._emit_settings()

    def _sync_panel(self) -> None:
        signals = []
        for key in self.canvas.keys():
            meta = dict(self.canvas._signal_meta.get(key) or {})
            meta.setdefault("key", key)
            signals.append(meta)
        styles = {key: self.canvas.style(key) for key in self.canvas.keys()}
        visible = {key: bool(self.canvas._visible.get(key)) for key in self.canvas.keys()}
        self.panel.set_signals(signals, styles, visible, self.canvas.normalized_keys())

    def _sync_combos(self) -> None:
        index = next((i for i, (_label, value) in enumerate(self._choices)
                      if value == self._time_format), 0)
        self.combo_time.blockSignals(True)
        try:
            self.combo_time.setCurrentIndex(index)
        finally:
            self.combo_time.blockSignals(False)
        mode_index = next((i for i, (_label, value) in enumerate(DISPLAY_MODES)
                           if value == self.canvas.mode), 0)
        self.combo_mode.blockSignals(True)
        try:
            self.combo_mode.setCurrentIndex(mode_index)
        finally:
            self.combo_mode.blockSignals(False)

    def _sync_prefetch_stopped(self) -> None:
        self._prefetch_timer.stop()
        self.lbl_loading.setVisible(False)

    def _update_top_info(self) -> None:
        self.lbl_window.setText(self.canvas.window_label())
        self.lbl_full.setText(self.canvas.full_label())
        points = self.canvas.visible_point_count()
        self.lbl_visible.setText(f"可见 {self.canvas.visible_count()} 条 · "
                                 f"{_fmt_points(points)} 点")
        hit = " · 命中" if self._cache_hit else ""
        self.lbl_cache.setText(f"缓存 {_fmt_mib(self._cache_bytes)}/{self._cache_budget_mb} MiB{hit}")
        self._update_loading_text()

    def _update_loading_text(self) -> None:
        pending = len(self._loading_keys)
        if self._add_worker is not None and self._add_worker.isRunning():
            done = max(0, len(self._add_worker._keys) - pending)
            total = len(self._add_worker._keys)
            text = f"正在加载新信号… {done}/{total}"
        elif pending:
            text = f"正在加载新信号… 0/{pending}"
        else:
            text = ""
        if text:
            self.lbl_loading.setText(text)
            self.lbl_loading.setVisible(True)
        else:
            self.lbl_loading.setVisible(False)

    def _update_warning(self) -> None:
        if self.canvas.mode == "single_axis" and self.canvas.mixed_units():
            self.lbl_warn.setText("⚠ 量纲混杂")
            self.lbl_warn.setVisible(True)
        elif self.canvas.normalized_keys():
            self.lbl_warn.setText("⚠ 超出 4 个量纲，已归一化到 0–100%")
            self.lbl_warn.setVisible(True)
        else:
            self.lbl_warn.setVisible(False)

    # ------------------------------------------------- 模式 / 口径切换 ----
    def _on_time_format_changed(self, index: int) -> None:
        value = self.combo_time.itemData(index)
        if not value or value == self._time_format:
            return
        self.apply_time_format(str(value))

    def apply_time_format(self, value: str) -> None:
        """E2：切口径——会话模式只调 set_time_format；静态回退才重新取数。"""
        if value == self._time_format:
            return
        if self._session is not None:
            self._last_time_format_ms = self.canvas.set_time_format(value)
            self._time_format = self.canvas.time_format
        else:
            self.canvas.set_time_format(value)
            self._time_format = str(value)
            if callable(self._on_refetch):
                self.lbl_loading.setText(f"正在按「{self.combo_time.currentText()}」重新取数…")
                self.lbl_loading.setVisible(True)
                self._on_refetch(str(value))
        self._sync_combos()
        self._update_top_info()

    def _on_mode_changed(self, index: int) -> None:
        value = self.combo_mode.itemData(index)
        if not value or value == self.canvas.mode:
            return
        self.apply_mode(str(value))

    def apply_mode(self, value: str) -> None:
        """B4：切模式只重算布局；不取数。"""
        self.canvas.set_mode(value)
        self._sync_combos()
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_show_mean(self, checked: bool) -> None:
        self.canvas._show_mean = bool(checked)  # noqa: SLF001 - 同模块控件
        self.canvas.update()

    # ------------------------------------------------- 可见性 / 加载 ----
    def _deactivate_keys(self, keys: list[str]) -> None:
        """隐藏信号时通知内核释放激活集，减少后续 view() 解码与传输开销。"""
        if self._session is None or not keys:
            return
        active = set(self.canvas.active_keys())
        to_remove = [k for k in keys if k in active]
        if not to_remove:
            return
        try:
            self._session.remove_signals(to_remove)
        except Exception:  # noqa: BLE001
            pass
        remaining = [k for k in self.canvas.active_keys() if k not in set(to_remove)]
        self.canvas.set_active_keys(remaining)

    def _on_solo_requested(self, key: str) -> None:
        """双击信号行：独奏该信号；再次双击恢复独奏前的可见性集合。"""
        if self._solo_key == key and self._solo_backup is not None:
            backup = dict(self._solo_backup)
            self._solo_backup = None
            self._solo_key = None
            for k, vis in backup.items():
                self.canvas.set_series_visible(k, vis)
                row = self.panel._rows.get(k)  # noqa: SLF001
                if row is not None:
                    row.set_visible(vis)
            self.panel._sync_tristate()  # noqa: SLF001
            to_activate = [k for k, vis in backup.items() if vis]
            to_deactivate = [k for k, vis in backup.items() if not vis]
            if to_activate:
                self._activate_keys(to_activate)
            if to_deactivate:
                self._deactivate_keys(to_deactivate)
        else:
            self._solo_backup = {k: bool(self.canvas._visible.get(k)) for k in self.canvas.keys()}  # noqa: SLF001
            self._solo_key = key
            for k in self.canvas.keys():
                vis = (k == key)
                self.canvas.set_series_visible(k, vis)
                row = self.panel._rows.get(k)  # noqa: SLF001
                if row is not None:
                    row.set_visible(vis)
            self.panel._sync_tristate()  # noqa: SLF001
            self._activate_keys([key])
            self._deactivate_keys([k for k in self.canvas.keys() if k != key])
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_order_changed(self, new_order: list[str]) -> None:
        self.canvas.reorder_keys(new_order)
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_all_toggled(self, checked: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_all_visible(checked)
        if checked:
            self._activate_keys(self.canvas.keys())
        else:
            self._deactivate_keys(self.canvas.keys())
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self.canvas.update()
        self._emit_settings()

    def _on_visibility_toggled(self, key: str, visible: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible(key, visible)
        if visible:
            self._activate_keys([key])
        else:
            self._deactivate_keys([key])
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_color_changed(self, key: str, color: str) -> None:
        self.canvas.set_series_color(key, color)
        self._emit_settings()

    def _on_line_style_changed(self, key: str, style: str) -> None:
        self.canvas.set_series_line_style(key, style)
        self._emit_settings()

    def _activate_keys(self, keys: list[str]) -> None:
        if self._session is None:
            return
        active = set(self.canvas.active_keys())
        wanted = [key for key in keys if key not in active and key not in self._loading_keys]
        if not wanted:
            return
        self._loading_keys.update(wanted)
        self._pending_keys.extend(wanted)
        self._update_loading_text()
        self._start_add_worker()

    def _start_add_worker(self) -> None:
        if self._add_worker is not None and self._add_worker.isRunning():
            return
        if not self._pending_keys or self._session is None:
            return
        keys = list(dict.fromkeys(self._pending_keys))
        self._pending_keys.clear()
        worker = AddSignalsWorker(self._session, keys, self)
        self._add_worker = worker
        worker.done.connect(self._on_add_done)
        worker.failed.connect(self._on_add_failed)
        worker.finished.connect(self._on_add_finished)
        worker.start()
        self._update_loading_text()

    def _on_add_done(self, payload: dict) -> None:
        if self._closed:
            return
        keys = [str(key) for key in (payload.get("keys") or [])]
        for key in keys:
            self._loading_keys.discard(key)
        self.canvas.set_active_keys(self.canvas.active_keys() + keys)
        self.canvas.set_stats(payload.get("stats") or [])
        info = payload.get("info") or {}
        if info:
            self._info = dict(info)
            self._cache_bytes = int(info.get("cache_bytes") or self._cache_bytes)
            self._cache_hit = bool(info.get("cache_hit", self._cache_hit))
            for item in (info.get("signals") or []):
                key = str(item.get("key"))
                if key in self.canvas._signal_meta:
                    self.canvas._signal_meta[key] = dict(item)
        self.panel.update_cache(self._info.get("signals") or [])
        # 新信号已缓存则立即出现在 view() 里；仍在预取的等预取完成后再刷新。
        self.canvas.refresh_view()
        self._update_top_info()
        self._schedule_prefetch_poll()
        if self._pending_keys:
            self._start_add_worker()

    def _on_add_failed(self, message: str) -> None:
        if self._closed:
            return
        for key in list(self._loading_keys):
            self._loading_keys.discard(key)
        self.lbl_loading.setText(f"加载新信号失败：{message}")
        self.lbl_loading.setVisible(True)
        print(f"[preview] 加载新信号失败：{message}", file=sys.stderr)

    def _on_add_finished(self) -> None:
        worker = self._add_worker
        self._add_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._closed:
            return
        if self._pending_keys:
            self._start_add_worker()
        else:
            self._update_loading_text()

    def _schedule_prefetch_poll(self) -> None:
        if self._session is None or self._closed:
            return
        self._prefetch_idle_ticks = 0
        if not self._prefetch_timer.isActive():
            self._prefetch_timer.start()

    def _poll_prefetch(self) -> None:
        if self._closed or self._session is None:
            self._prefetch_timer.stop()
            return
        try:
            status = self._session.prefetch_status()
        except Exception:  # noqa: BLE001 - 会话已关闭
            self._prefetch_timer.stop()
            return
        busy = bool(status.get("busy"))
        done = int(status.get("done") or 0)
        total = int(status.get("total") or 0)
        if busy:
            self._prefetch_seen_busy = True
            self._prefetch_idle_ticks = 0
            self.lbl_loading.setText(f"正在加载新信号… {done}/{total}")
            self.lbl_loading.setVisible(True)
            return
        if self._add_worker is not None and self._add_worker.isRunning():
            self._prefetch_idle_ticks = 0
            return
        self._prefetch_idle_ticks += 1
        if self._prefetch_idle_ticks >= 2:
            self._prefetch_timer.stop()
            self._loading_keys.clear()
            self.lbl_loading.setVisible(False)
            if self._prefetch_seen_busy:
                self._prefetch_seen_busy = False
                self._refresh_after_prefetch()

    def _refresh_after_prefetch(self) -> None:
        if self._session is None:
            return
        try:
            info = self._session.info()
            stats = self._session.stats(self.canvas.active_keys())
        except Exception:  # noqa: BLE001 - 会话已关闭
            return
        self._info = dict(info)
        self._cache_bytes = int(info.get("cache_bytes") or 0)
        self._cache_hit = bool(info.get("cache_hit"))
        self.canvas.set_stats(stats)
        for item in (info.get("signals") or []):
            key = str(item.get("key"))
            if key in self.canvas._signal_meta:
                self.canvas._signal_meta[key] = dict(item)
        self.panel.update_cache(info.get("signals") or [])
        self.canvas.refresh_view()
        self._update_top_info()

    # ------------------------------------------------- F1 横幅 / 错误 ----
    def _show_error(self, message: str, code: str | None) -> None:
        self._error_code = code
        self.canvas.setEnabled(False)
        self.panel.setEnabled(False)
        self.combo_mode.setEnabled(False)
        self.combo_time.setEnabled(False)
        for button in (self.btn_fit_x, self.btn_fit_y, self.btn_fit_all):
            button.setEnabled(False)
        self.lbl_window.setText("窗口 —")
        self.lbl_full.setText("全量 —")
        self.lbl_visible.setText("可见 0 条 · 0 点")
        self.lbl_cache.setText(f"缓存 —/{self._cache_budget_mb} MiB")
        self._sync_combos()
        self.banner_label.setText(
            f"<b>预览会话未创建</b><br>{message}")
        self.banner.setVisible(True)
        cache_error = (code == "CACHE_BUDGET_EXCEEDED"
                       or "CACHE_BUDGET_EXCEEDED" in str(message))
        self.btn_raise.setVisible(cache_error)
        self.btn_reduce.setVisible(cache_error)
        self.btn_nocache.setVisible(cache_error)
        if not cache_error:
            self.btn_raise.setVisible(False)
            self.btn_reduce.setText("返回主窗口")
            self.btn_reduce.setVisible(True)
            self.btn_nocache.setVisible(False)

    def show_notice(self, text: str) -> None:
        self.banner_label.setText(text)
        self.banner.setVisible(True)
        self.btn_raise.setVisible(False)
        self.btn_reduce.setVisible(False)
        self.btn_nocache.setVisible(False)

    def _on_raise_budget(self) -> None:
        suggested = max(self._cache_budget_mb * 2, self._cache_budget_mb + 64)
        value, accepted = QInputDialog.getInt(
            self, "提高缓存上限", "设置新的缓存上限（MiB，32–8192）：",
            int(min(8192, suggested)), 32, 8192, 16)
        if accepted:
            self._cache_budget_mb = int(value)
            self.budget_retry_requested.emit(int(value))

    # ------------------------------------------------- 预设 / 自检接口 ----
    def plot_settings(self) -> dict:
        """可序列化的预览设置（Step 18 写入预设；Step 19 可继续扩展）。"""
        styles = {key: {"color": style.color, "line": style.line_style}
                  for key, style in self.canvas._styles.items()}
        return {
            "mode": self.canvas.mode,
            "styles": styles,
            "visible": self.canvas.visible_keys(),
            "order": self.canvas.keys(),
        }

    def apply_plot_settings(self, settings: dict | None) -> None:
        """恢复预设里的模式 / 颜色 / 线型 / 可见性（不取数）。"""
        if not isinstance(settings, dict):
            return
        mode = settings.get("mode")
        if mode in {value for _label, value in DISPLAY_MODES}:
            self.canvas.set_mode(str(mode))
        self.canvas._apply_settings_to_style(settings)  # noqa: SLF001
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._activate_keys(self.canvas.visible_keys())
        self.canvas.update()

    def _emit_settings(self) -> None:
        try:
            settings = self.plot_settings()
        except RuntimeError:
            return
        self._view_settings = settings
        self.settings_changed.emit(settings)
        self._settings_timer.start()

    def _save_view_settings_now(self) -> None:
        try:
            save_view_settings(self._view_settings)
        except Exception:  # noqa: BLE001 - 偏好落盘失败不影响预览
            pass

    # ------------------------------------------------- 自检辅助 ----
    def visible_points(self) -> dict[str, int]:
        result = {}
        for key in self.canvas.visible_keys():
            cache = self.canvas.cache_for(key)
            result[key] = 0 if cache is None else len(cache.times)
        return result

    def select_all(self) -> None:
        self.panel.select_all()

    def select_none(self) -> None:
        self.panel.select_none()

    def set_signal_visible(self, key: str, visible: bool) -> None:
        self.panel.set_visible(key, visible)

    # ------------------------------------------------- 关闭 ----
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._closed:
            super().closeEvent(event)
            return
        self._closed = True
        self._prefetch_timer.stop()
        self._settings_timer.stop()
        self._save_view_settings_now()
        self._save_window_prefs()
        self.canvas._refine_timer.stop()  # noqa: SLF001
        self.canvas._pan_timer.stop()  # noqa: SLF001
        worker = self._add_worker
        self._add_worker = None
        if worker is not None and worker.isRunning():
            # 断开到本窗口的所有信号，防止窗口销毁后排队槽回调触发 RuntimeError；
            # 完成后自动从 _ORPHAN_WORKERS 移除并回收，消除进程级内存泄漏。
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:  # noqa: BLE001
                    pass
            worker.setParent(None)
            _ORPHAN_WORKERS.add(worker)

            def _reap(w=worker) -> None:
                _ORPHAN_WORKERS.discard(w)
                try:
                    w.deleteLater()
                except RuntimeError:
                    pass

            worker.finished.connect(_reap)
            if not worker.isRunning():
                _reap()
        self.canvas.close_session()
        if self._session is not None:
            try:
                self._session.close()
            except Exception:  # noqa: BLE001
                pass
            self._session = None
        self.closed.emit()
        super().closeEvent(event)


class PlotScrollArea(QScrollArea):
    """滚轮默认交给画布做缩放；按住 Alt 滚轮或纵向滚动条可上下滚动多车道。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        canvas = self.widget()
        if isinstance(canvas, PlotCanvas):
            if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                super().wheelEvent(event)
                return
            # 竖向滚动条可能把画布推上去：滚轮坐标是 viewport 坐标，必须换算。
            position = canvas.mapFrom(self.viewport(), event.position().toPoint())
            canvas.wheel_at(QPointF(position), event.angleDelta().y())
            event.accept()
            return
        super().wheelEvent(event)
