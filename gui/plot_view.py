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

from PySide6.QtCore import (
    QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QDoubleValidator, QDrag, QFont, QFontMetrics, QIcon,
    QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
    QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTabWidget, QToolButton, QToolTip,
    QVBoxLayout, QWidget,
)

try:
    import computed_expr  # type: ignore
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
    import palettes as color_palettes  # type: ignore
    import theme_tokens  # type: ignore
    import view_tabs  # type: ignore
except ImportError:
    from gui import computed_expr  # type: ignore
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore
    from gui import palettes as color_palettes  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui import view_tabs  # type: ignore

try:
    import ui_kit  # type: ignore
except ImportError:
    try:
        from gui import ui_kit  # type: ignore
    except ImportError:
        ui_kit = None  # type: ignore

#: 时间格式下拉（与 ``gui/main.py`` 的 ``TIME_FORMAT_CHOICES`` 同构；main 会传入权威副本）。
TIME_FORMAT_CHOICES: list[tuple[str, str]] = [
    ("相对时间（秒）", "relative_s"),
    ("相对时间（毫秒）", "relative_ms"),
    ("绝对时间（日期 时间）", "absolute"),
    ("Unix 时间戳（秒）", "unix_s"),
]

#: 四种显示模式：车道 / 同单位合并 / 多 Y 轴叠加 / 单 Y 轴。
DISPLAY_MODES: list[tuple[str, str]] = [
    ("车道（每信号一行）", "lanes"),
    ("同单位合并", "unit_lanes"),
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
LANE_HEADER_H = 28.0
LANE_MIN_HEIGHT = 112.0
LANE_LEFT = 68.0
LANE_PAD_TOP = 36.0
LANE_PAD_BOTTOM = 10.0
PLOT_TOP = 32.0
PLOT_BOTTOM = 62.0
COARSE_WIDTH = 400
MIN_SPAN_RATIO = 1e-6
MAX_FETCH_WIDTH = 4000

_ABS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?$")

#: 从 DBC 信号树拖拽到已选信号栏 / 画布的统一自定义 MIME 类型。
SIGNAL_DRAG_MIME = "application/x-fastblf-signals"

#: 预览工作区初次加载默认自动显示的最大信号条数（超过时仍可在「已选信号」栏一键全显/逐条勾选）。
WORKSPACE_DEFAULT_MAX_VISIBLE = 12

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


def series_color_and_pen(index: int, palette_id: str | None = None) -> tuple[str, str]:
    """按指定色板与当前主题（Dark/Light）取高对比曲线色与线型组合。"""
    return color_palettes.color_and_pen_for_index(
        palette_id or color_palettes.DEFAULT_PALETTE_ID,
        int(index),
        theme_tokens.get_mode(),
    )


def series_color(index: int, palette_id: str | None = None) -> str:
    """按指定色板与当前主题（Dark/Light）取高对比曲线色。"""
    col, _pen = series_color_and_pen(index, palette_id=palette_id)
    return col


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


def _fmt_readout(value, lo, hi, *, decimals: int | None = None) -> str:
    """读数条数值：指定小数位时固定输出，否则按当前 Y 量程给 3~6 位有效数字。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    if decimals is not None:
        d = max(0, min(6, int(decimals)))
        return f"{number:.{d}f}"
    try:
        span = float(hi) - float(lo)
    except (TypeError, ValueError):
        span = 0.0
    if not (math.isfinite(span) and span > 0):
        return _fmt_num(number, 4)
    auto_dec = 3 - int(math.floor(math.log10(span)))
    return _fmt_num(number, max(0, min(6, auto_dec)))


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


def _abs_datetime(t: float, t_min_str: str | None) -> datetime | None:
    """将相对秒 ``t`` 按 BLF 头墙钟 ``t_min_str`` 换算为本地 ``datetime``（防溢出/非法格式）。"""
    if not t_min_str:
        return None
    try:
        val = float(t)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    match = _ABS_RE.match(str(t_min_str))
    if not match:
        return None
    try:
        year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
        frac = match.group(7) or ""
        micro = int((frac + "000000")[:6]) if frac else 0
        base = datetime(year, month, day, hour, minute, second, micro)
        return base + timedelta(seconds=val)
    except (OverflowError, ValueError):
        return None


def _format_delta_time(dt_s: float) -> str:
    """格式化游标时间差 Δt（自动支持 ms / s / m s / h m s / 天 h m s）。"""
    try:
        val = float(dt_s)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(val):
        return "—"
    abs_dt = abs(val)
    if abs_dt < 1.0:
        return f"{val * 1000.0:+.3f} ms"
    if abs_dt < 59.99995:
        return f"{val:+.4f} s"
    sign = "+" if val >= 0 else "-"
    total_cs = int(round(abs_dt * 100.0))
    days, rem = divmod(total_cs, 86400 * 100)
    hours, rem = divmod(rem, 3600 * 100)
    mins, cs = divmod(rem, 60 * 100)
    parts: list[str] = []
    if days > 0:
        parts.append(f"{days}天")
    if hours > 0:
        parts.append(f"{hours}h")
    if mins > 0:
        parts.append(f"{mins}m")
    if cs > 0 or not parts:
        parts.append(f"{cs / 100.0:.2f}s")
    return f"{sign}{' '.join(parts)}"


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
        dt = _abs_datetime(val, t_min_str)
        if dt is not None:
            return dt.strftime("%Y-%m-%d %H:%M:%S.%f")
    if time_format == "relative_ms":
        return f"{val * 1000.0:.3f} ms"
    if time_format == "unix_s":
        return f"{val + float(raw_min or 0.0):.6f} s (unix)"
    return f"{val:.3f} s"


def format_tick_time(t: float, time_format: str, t_min_str: str | None,
                     decimals: int = 3, raw_min: float = 0.0, *,
                     include_date: bool = False,
                     include_year: bool = False) -> str:
    """刻度标签：绝对时间按需携带日期（跨天/CANalyzer 风格）；相对/Unix 自适应小数位。"""
    try:
        val = float(t)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(val):
        return "—"
    d = max(0, min(6, int(decimals)))
    if time_format == "absolute" and t_min_str:
        dt = _abs_datetime(val, t_min_str)
        if dt is not None:
            hms = dt.strftime("%H:%M:%S")
            if d > 0:
                frac = f"{dt.microsecond:06d}"[:min(6, d)]
                time_part = f"{hms}.{frac}"
            else:
                time_part = hms
            if include_year:
                return f"{dt.strftime('%Y-%m-%d')} {time_part}"
            if include_date:
                return f"{dt.strftime('%m-%d')} {time_part}"
            return time_part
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
    left_anchor: tuple[float, float] | None = None
    right_anchor: tuple[float, float] | None = None


@dataclass
class SeriesStyle:
    color: str
    line_style: str = "line"
    line_width: float = 1.5
    show_mean: bool | None = None
    pen_style: str = "solid"
    custom_color: bool = False


REF_PEN_STYLES: list[tuple[str, str]] = [
    ("实线", "solid"),
    ("虚线", "dash"),
    ("点线", "dot"),
    ("点划线", "dashdot"),
]


def _qt_pen_style(name: str) -> Qt.PenStyle:
    mapping = {
        "solid": Qt.PenStyle.SolidLine,
        "dash": Qt.PenStyle.DashLine,
        "dot": Qt.PenStyle.DotLine,
        "dashdot": Qt.PenStyle.DashDotLine,
    }
    return mapping.get(str(name or "dash").lower(), Qt.PenStyle.DashLine)


@dataclass
class ReferenceLine:
    """测试判定平行参考线（如温度上限 55°C），支持按信号/窗口绑定、多条并存与随截图导出。"""

    id: str
    target_key: str
    value: float
    label: str = ""
    color: str = "#E15759"
    pen_style: str = "dash"
    width: float = 1.6
    visible: bool = True
    axis: str = "y"  # "y" 水平平行线（默认）| "x" 垂直平行线（X-Y 模式下可用）

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "target_key": self.target_key,
            "value": float(self.value),
            "label": self.label,
            "color": self.color,
            "pen_style": self.pen_style,
            "width": round(float(self.width), 2),
            "visible": bool(self.visible),
            "axis": self.axis if self.axis in ("x", "y") else "y",
        }

    @classmethod
    def from_dict(cls, raw: dict) -> ReferenceLine | None:
        if not isinstance(raw, dict):
            return None
        try:
            val = float(raw.get("value"))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val):
            return None
        rid = str(raw.get("id") or f"ref_{int(time.time() * 1000)}_{abs(hash(val)) % 10000}")
        return cls(
            id=rid,
            target_key=str(raw.get("target_key") or ""),
            value=val,
            label=str(raw.get("label") or ""),
            color=str(raw.get("color") or "#E15759"),
            pen_style=str(raw.get("pen_style") or "dash"),
            width=max(0.8, min(5.0, float(raw.get("width", 1.6) or 1.6))),
            visible=bool(raw.get("visible", True)),
            axis="x" if str(raw.get("axis") or "y") == "x" else "y",
        )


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
    #: 结构化游标读数（供右侧 A/B 读数抽屉使用，只读缓存，不取数）。
    cursor_data_changed = Signal(dict)
    #: 视口范围变更信号：(full_t0, full_t1, view_t0, view_t1)（供 MinimapScrubber 同步）。
    viewport_changed = Signal(float, float, float, float)
    #: 车道/曲线左键点击选中信号（仅点击无拖动且非 A/B 模式时触发）。
    series_clicked = Signal(str)
    #: 右键单击（未拖拽框选）请求画布快捷菜单，携带全局坐标。
    context_menu_requested = Signal(QPoint)
    #: v1.0 泳道内嵌顶条快捷动作（独奏 / 隐藏 / 曲线调参 / 改色）。
    lane_solo_requested = Signal(str)
    lane_hide_requested = Signal(str)
    lane_style_requested = Signal(str, QPoint)
    lane_color_requested = Signal(str)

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
        #: 跨标签页视窗桶缓存：key -> (vp_sig, SeriesCache)，切回已访问标签页时命中则 0 次 FFI 秒画
        self._tab_cache_store: dict[str, tuple[tuple, SeriesCache]] = {}

        self._time_format = time_format or "relative_s"
        self._time_choices = list(TIME_FORMAT_CHOICES)
        self._t_min_str: str | None = None
        self._t_max_str: str | None = None
        self._raw_min = 0.0
        self._raw_max = 1.0
        self._full: list[float] = [0.0, 1.0]
        self._view: list[float] = [0.0, 1.0]
        self._mode = "lanes"
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._show_mean = True
        self._empty_message = "无可见信号 · 请在右侧面板勾选要查看的信号"

        self._hover_t: float | None = None
        self._hover_pos: QPointF | None = None
        self._drag_anchor: QPointF | None = None
        self._drag_moved: bool = False
        self._drag_view = [0.0, 1.0]
        self._plot_rect = QRectF()
        self._last_sticky_top: float = 0.0
        # B：框选状态（与平移 anchor 互斥；框选期间绝不动 _view）。
        self._select_anchor: QPointF | None = None
        self._select_pos: QPointF | None = None
        # A / D：Y 轴覆盖范围（key = series key）。只影响布局，不触发取数。
        self._y_override: dict[str, tuple[float, float]] = {}
        # 按信号异常值剔除配置（key -> {mode, min, max, threshold, removed, kept, lo, hi}）
        self._outlier_filters: dict[str, dict] = {}
        self._static_data_raw: dict | None = None
        # v0.9.1：平行判定参考线 & Common Axis 共轴分组（方案 A：无冲突融入 4 种模式）
        self._ref_lines: list[ReferenceLine] = []
        self._ref_lines_version: int = 0
        self._axis_groups: dict[str, list[str]] = {}
        # v0.11：按信号自定义显示单位与小数位数（仅显示覆盖，不做数值换算）
        self._unit_overrides: dict[str, str] = {}
        self._decimals_overrides: dict[str, int] = {}
        self._last_context_pos: QPointF | None = None
        self._lane_group_rects_cache: tuple[int, list[tuple[str, list[str], QRectF, bool]]] | None = None
        self._lane_action_rects: list[tuple[str, str, QRectF]] = []
        # E：读数条最后一次光标时间（鼠标离开后保留）。
        self._readout_t: float | None = None
        # F：高亮曲线、选中曲线、单游尺 C、A/B 双游标（纯拖拽）、撤销/重做历史栈与离屏静态缓存。
        self._highlight_key: str = ""
        self._selected_key: str | None = None
        self._single_cursor_enabled: bool = False
        self._cursor_c: float | None = None
        self._ab_enabled: bool = False
        self._cursor_a: float | None = None
        self._cursor_b: float | None = None
        self._ab_next_is_a: bool = True
        self._dragging_cursor: str | None = None
        self._hovered_cursor: str | None = None
        self._streaming_active: bool = False
        self._zoom_undo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []
        self._zoom_redo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []
        self._last_wheel_undo_ts: float = 0.0

        self._geometry: dict[str, dict] = {}
        self._multi_axes_cache: tuple[int, list[dict], dict[str, int]] | None = None
        self._lane_rects_cache: tuple[int, list[tuple[str, QRectF]]] | None = None
        self._unit_lane_rects_cache: tuple[int, list[tuple[str, list[str], QRectF]]] | None = None
        self._backing_pixmap: QPixmap | None = None
        self._backing_key: tuple | None = None
        self._data_version = 0
        self._layout_version = 0
        self._last_canvas_width: int = 0
        self._last_container_width: int = 0
        self._suppress_resize_refine: bool = False
        self._resize_deferred: bool = False
        self._deferred_resize_pending: bool = False
        self._deferred_start_width: int = 0
        self._last_fetch_width = 0
        self._view_call_count = 0
        self._last_error: str | None = None

        self._refine_timer = QTimer(self)
        self._refine_timer.setSingleShot(True)
        self._refine_timer.timeout.connect(self._refine_now)
        self._coarse = False

        self._unsuppress_resize_timer = QTimer(self)
        self._unsuppress_resize_timer.setSingleShot(True)
        self._unsuppress_resize_timer.timeout.connect(self._clear_resize_refine_suppression)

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

    def is_key_visible(self, key: str) -> bool:
        return bool(self._visible.get(key, False))

    def set_key_visible(self, key: str, visible: bool) -> None:
        self.set_series_visible(key, bool(visible))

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

    def selected_key(self) -> str | None:
        return self._selected_key

    def set_selected_key(self, key: str | None) -> None:
        cleaned = str(key) if key else None
        if cleaned is not None and cleaned not in self._keys:
            cleaned = None
        if cleaned != self._selected_key:
            self._selected_key = cleaned
            self._backing_pixmap = None
            self.update()

    def set_empty_message(self, text: str) -> None:
        self._empty_message = str(text or "")
        self.update()

    def clear_data(self) -> None:
        """清空当前会话数据与缓存（保留模式/时间口径偏好）。"""
        self._refine_timer.stop()
        self._pan_timer.stop()
        self._pending_coarse_fetch = False
        self._coarse = False
        self.close_session()
        self._static_data = None
        self._info = {}
        self._config = {}
        self._signal_meta.clear()
        self._keys.clear()
        self._stats.clear()
        self._styles.clear()
        self._visible.clear()
        self._active_keys.clear()
        self._tab_cache_store.clear()
        self._cache.clear()
        self._geometry.clear()
        self._y_override.clear()
        self._selected_key = None
        self._highlight_key = ""
        self._cursor_c = None
        self._cursor_a = None
        self._cursor_b = None
        self._ab_next_is_a = True
        self._dragging_cursor = None
        self._hovered_cursor = None
        self._streaming_active = False
        self._hover_t = None
        self._hover_pos = None
        self._readout_t = None
        self._select_anchor = None
        self._select_pos = None
        self._zoom_undo.clear()
        self._zoom_redo.clear()
        self._full = [0.0, 1.0]
        self._view = [0.0, 1.0]
        self._data_version += 1
        self._invalidate_layout()
        self._update_min_height()
        self._emit_viewport()
        self._publish_readout()

    def is_full_view(self) -> bool:
        full_span = self._full[1] - self._full[0]
        if not (math.isfinite(full_span) and full_span > 1e-12):
            return True
        view_span = self._view[1] - self._view[0]
        return view_span >= full_span * 0.995

    def overview_series(self, max_series: int = 3) -> list[dict]:
        """提取前 ``max_series`` 条可见信号的轻量化概览波形（供 MinimapScrubber 绘制）。"""
        items: list[dict] = []
        for key in self.visible_keys()[:max(1, int(max_series))]:
            cache = self._cache.get(key)
            if cache is None or not cache.times:
                continue
            lo, hi = _safe_range(*self._y_range(key))
            items.append({
                "key": key,
                "color": self.style(key).color,
                "times": list(cache.times),
                "mins": list(cache.mins),
                "maxs": list(cache.maxs),
                "means": list(cache.means),
                "lo": lo,
                "hi": hi,
            })
        return items

    def _emit_viewport(self) -> None:
        try:
            self.viewport_changed.emit(
                float(self._full[0]), float(self._full[1]),
                float(self._view[0]), float(self._view[1]),
            )
        except RuntimeError:
            return

    # ---------------------------------------------- 会话 / 静态数据注入 ----
    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    *, allowed_keys: list[str] | None = None,
                    initial_keys: list[str] | None = None,
                    format_meta: dict | None = None,
                    styles: dict[str, SeriesStyle] | None = None,
                    settings: dict | None = None,
                    max_initial: int | None = 3) -> None:
        """注入 ``PlotSession`` 并完成首次取数（只在打开会话时调用）。"""
        self._session = session
        self._static_data = None
        self._static_data_raw = None
        self._outlier_filters.clear()
        self._streaming_active = False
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
        if isinstance(settings, dict) and settings.get("palette_id"):
            self._palette_id = color_palettes.get_palette(str(settings.get("palette_id"))).id
        self._styles = dict(styles or {})
        for index, key in enumerate(self._keys):
            if key not in self._styles:
                col, pen = series_color_and_pen(index, self._palette_id)
                self._styles[key] = SeriesStyle(col, pen_style=pen)
        self._visible = {key: False for key in self._keys}
        self._active_keys = set(first)
        self._apply_format_meta(format_meta)
        self._apply_session_range(self._info)
        self._set_initial_visible(initial_keys or self._keys, max_initial=max_initial)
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
                        settings: dict | None = None,
                        *, max_initial: int | None = 3) -> None:
        """静态回退通道（"不建缓存继续"）：一份一次性抽稀数据，不持有会话。"""
        self._session = None
        self._static_data = dict(data or {})
        self._static_data_raw = {
            **self._static_data,
            "series": [dict(s) for s in (self._static_data.get("series") or [])],
        }
        self._outlier_filters.clear()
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
            vmin = item.get("vmin")
            vmax = item.get("vmax")
            if not (_finite(vmin) and _finite(vmax)):
                vals = [
                    float(v)
                    for arr in (item.get("min") or [], item.get("max") or [])
                    for v in arr
                    if _finite(v)
                ]
                if vals:
                    vmin, vmax = min(vals), max(vals)
            cnt = int(item.get("count") or 0)
            if cnt <= 0 and (item.get("t") or []):
                cnt = len(item.get("t") or [])
            self._stats[key] = {
                "key": key, "count": cnt,
                "vmin": vmin, "vmax": vmax,
                "mean": item.get("mean_all"), "first": item.get("first"),
                "last": item.get("last"),
            }
        if isinstance(settings, dict) and settings.get("palette_id"):
            self._palette_id = color_palettes.get_palette(str(settings.get("palette_id"))).id
        self._styles = {}
        for index, key in enumerate(self._keys):
            col, pen = series_color_and_pen(index, self._palette_id)
            self._styles[key] = SeriesStyle(col, pen_style=pen)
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
        self._set_initial_visible(self._keys, max_initial=max_initial)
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

    def update_streaming_data(self, data: dict | None, *,
                              time_format: str | None = None,
                              settings: dict | None = None) -> None:
        """后台建缓存期间增量更新预览曲线（低内存流式预览：保留用户颜色与游尺，不打断缩放）。"""
        if not isinstance(data, dict):
            return
        series = list(data.get("series") or [])
        if not series:
            return
        first_chunk = (not self._streaming_active) or (not self._keys)
        self._streaming_active = True
        self._session = None
        self._static_data = dict(data)
        if time_format:
            self._time_format = str(time_format)

        old_styles = dict(self._styles)
        old_visible = dict(self._visible)
        was_full = first_chunk or self.is_full_view()

        new_keys: list[str] = []
        new_meta: dict[str, dict] = {}
        new_stats: dict[str, dict] = {}
        for index, item in enumerate(series):
            key = _series_key(item)
            if not key or key in new_meta:
                continue
            new_keys.append(key)
            new_meta[key] = {
                "key": key,
                "channel": item.get("channel"),
                "message": item.get("message"),
                "signal": item.get("signal"),
                "unit": item.get("unit"),
                "cached": True,
            }
            vmin = item.get("vmin")
            vmax = item.get("vmax")
            if not (_finite(vmin) and _finite(vmax)):
                vals = [
                    float(v)
                    for arr in (item.get("min") or [], item.get("max") or [])
                    for v in arr
                    if _finite(v)
                ]
                if vals:
                    vmin, vmax = min(vals), max(vals)
            cnt = int(item.get("count") or len(item.get("t") or []))
            new_stats[key] = {
                "key": key,
                "count": cnt,
                "vmin": vmin,
                "vmax": vmax,
                "mean": item.get("mean_all"),
            }
            if key not in old_styles:
                col, pen = series_color_and_pen(index, self._palette_id)
                old_styles[key] = SeriesStyle(col, pen_style=pen)

        self._keys = new_keys
        self._signal_meta = new_meta
        self._stats = new_stats
        self._styles = {k: old_styles[k] for k in self._keys}
        self._visible = {k: old_visible.get(k, True) for k in self._keys}
        self._active_keys = set(self._keys)
        if data.get("t_min_str"):
            self._t_min_str = str(data.get("t_min_str"))
        if data.get("t_max_str"):
            self._t_max_str = str(data.get("t_max_str"))
        self._raw_min = float(data.get("raw_min") or 0.0)
        self._raw_max = float(data.get("raw_max") or 0.0)
        t_min = float(data.get("t_min") or 0.0)
        t_max = float(data.get("t_max") or 0.0)
        if not (math.isfinite(t_min) and math.isfinite(t_max)):
            t_min, t_max = 0.0, 1.0
        if t_max <= t_min:
            t_max = t_min + 1.0
        self._full = [t_min, t_max]
        if was_full:
            self._view = [t_min, t_max]
            self._emit_viewport()
        else:
            self._prune_view()
        if first_chunk and settings:
            self._apply_settings_to_style(settings)
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)
        self.update()

    def close_session(self) -> None:
        """关闭会话句柄（缓存文件保留，供下次 ``open_plot_session`` 命中）。"""
        session = self._session
        self._session = None
        self._tab_cache_store.clear()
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
        self._cursor_c = None
        self._cursor_a = None
        self._cursor_b = None
        self._dragging_cursor = None
        self._hovered_cursor = None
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
        self._emit_viewport()

    def _set_initial_visible(self, ordered_keys: list[str], *,
                             max_initial: int | None = 3) -> None:
        """设置首屏可见信号：``max_initial=None`` 时全部显示，否则按顺序取前 ``max_initial`` 条。"""
        chosen: list[str] = []
        limit = None if max_initial is None else max(1, int(max_initial))
        for key in ordered_keys:
            if key in self._keys and key not in chosen:
                chosen.append(key)
            if limit is not None and len(chosen) >= limit:
                break
        for key in self._keys:
            self._visible[key] = key in chosen

    def _apply_settings_to_style(self, settings: dict) -> None:
        if not isinstance(settings, dict):
            return
        pal_id = settings.get("palette_id")
        if isinstance(pal_id, str) and pal_id.strip():
            self._palette_id = color_palettes.get_palette(pal_id).id
        mode = settings.get("mode")
        if isinstance(mode, str) and mode in {value for _label, value in DISPLAY_MODES}:
            self._mode = mode
        styles = settings.get("styles")
        if isinstance(styles, dict):
            for key, value in styles.items():
                if key not in self._styles:
                    continue
                if isinstance(value, str) and value in LINE_STYLE_LABELS:
                    self._styles[key].line_style = value
                    continue
                if not isinstance(value, dict):
                    continue
                color = value.get("color")
                line = value.get("line") or value.get("line_style")
                pen = value.get("pen") or value.get("pen_style")
                lw = value.get("line_width")
                is_custom = bool(value.get("custom", False))
                if isinstance(color, str) and QColor(color).isValid():
                    self._styles[key].custom_color = is_custom
                    self._styles[key].color = color if is_custom else _remap_theme_color(color)
                if isinstance(line, str) and line in LINE_STYLE_LABELS:
                    self._styles[key].line_style = line
                if isinstance(pen, str) and pen in color_palettes.PEN_STYLE_LABELS:
                    self._styles[key].pen_style = pen
                if isinstance(lw, (int, float)) and not isinstance(lw, bool) and math.isfinite(float(lw)):
                    self._styles[key].line_width = max(0.5, min(6.0, float(lw)))
        line_widths = settings.get("line_widths")
        if isinstance(line_widths, dict):
            for key, lw in line_widths.items():
                if key not in self._styles:
                    continue
                if isinstance(lw, (int, float)) and not isinstance(lw, bool) and math.isfinite(float(lw)):
                    self._styles[key].line_width = max(0.5, min(6.0, float(lw)))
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

    def _view_cache_sig(self, width_px: int) -> tuple:
        t0, t1 = self._display_range()
        return (round(float(t0), 9), round(float(t1), 9), max(1, int(width_px)), str(self._time_format))

    def restore_or_request_view(self) -> None:
        """切页专用取数：若全部当前可见信号均命中跨标签页同视窗桶缓存，直接零 FFI 秒画，否则正常取数。"""
        if self._session is None:
            self.request_view(coarse=False)
            return
        width_px = max(1, int(self._actual_width()))
        vis_active = [k for k in self.visible_keys() if k in self._active_keys]
        if not vis_active:
            self._cache = {}
            self._geometry.clear()
            self._backing_pixmap = None
            self._publish_readout()
            self.update()
            return
        t0_r, t1_r, w_cur, tf_cur = self._view_cache_sig(width_px)
        restored: dict[str, SeriesCache] = {}
        for k in vis_active:
            hit = self._tab_cache_store.get(k)
            if hit is None:
                self.request_view(coarse=False)
                return
            ht0, ht1, hw, htf = hit[0]
            # 同一时间窗口与口径，且像素宽度差在滚动条宽度（≤24px）以内即直接复用缓存桶
            if ht0 != t0_r or ht1 != t1_r or htf != tf_cur or abs(hw - w_cur) > 24:
                self.request_view(coarse=False)
                return
            if hit[1] is not None:
                restored[k] = hit[1]
        self._last_fetch_width = width_px
        self._cache = restored
        self._data_version += 1
        self._geometry.clear()
        self._layout_version += 1
        self._backing_pixmap = None
        self.view_refreshed.emit()
        self._publish_readout()
        self.update()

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
            vp_sig = self._view_cache_sig(width_px)
            for k in self._active_keys:
                self._tab_cache_store[k] = (vp_sig, self._cache.get(k))
            for k, sc in self._cache.items():
                self._tab_cache_store[k] = (vp_sig, sc)
            if len(self._tab_cache_store) > 512:
                active_set = set(self._cache.keys()) | set(self._active_keys)
                for k in list(self._tab_cache_store.keys()):
                    if k not in active_set:
                        self._tab_cache_store.pop(k, None)
                        if len(self._tab_cache_store) <= 384:
                            break
        elif self._static_data is not None:
            self._cache = self._cache_from_static()
        else:
            self._cache = {}
        self._data_version += 1
        self._geometry.clear()
        self._layout_version += 1
        self._backing_pixmap = None
        self.view_refreshed.emit()
        self._publish_readout()
        self.update()

    def _cache_from_view(self, result: dict) -> dict[str, SeriesCache]:
        raw_times = list(result.get("t") or [])
        # P0 修复：当会话口径为 unix_s 时，内核返回的 t 为绝对 Unix 秒，而画布内部 _view
        # 始终使用 [0, span] 相对秒空间，必须统一减去 _raw_min 避免波形与读数偏移到画布外。
        use_offset = (self._time_format == "unix_s" and self._raw_min != 0.0)
        offset = self._raw_min if use_offset else 0.0
        if use_offset and raw_times:
            times = [float(v) - offset for v in raw_times]
        else:
            times = [float(v) for v in raw_times]

        def _parse_anchor(raw) -> tuple[float, float] | None:
            if not raw or len(raw) < 2:
                return None
            try:
                at, av = float(raw[0]) - offset, float(raw[1])
            except (TypeError, ValueError):
                return None
            if math.isfinite(at) and math.isfinite(av):
                return (at, av)
            return None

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
                left_anchor=_parse_anchor(item.get("left")),
                right_anchor=_parse_anchor(item.get("right")),
            )
        return cache

    def _cache_from_static(self) -> dict[str, SeriesCache]:
        cache: dict[str, SeriesCache] = {}
        data = self._static_data or {}
        t0, t1 = self._view[0], self._view[1]
        for item in (data.get("series") or []):
            key = _series_key(item)
            times = [float(value) for value in (item.get("t") or [])]
            if not times:
                continue
            mins_all = list(item.get("min") or [])
            maxs_all = list(item.get("max") or [])
            means_all = list(item.get("mean") or [])
            lo_idx = bisect.bisect_left(times, t0)
            hi_idx = bisect.bisect_right(times, t1)

            def _point_val(idx: int) -> float | None:
                if idx < 0 or idx >= len(times):
                    return None
                v = means_all[idx] if idx < len(means_all) else None
                if _finite(v):
                    return float(v)
                lo_v = mins_all[idx] if idx < len(mins_all) else None
                hi_v = maxs_all[idx] if idx < len(maxs_all) else None
                if _finite(lo_v) and _finite(hi_v):
                    return (float(lo_v) + float(hi_v)) * 0.5
                if _finite(lo_v):
                    return float(lo_v)
                if _finite(hi_v):
                    return float(hi_v)
                return None

            left_anchor = None
            for idx in range(lo_idx - 1, max(-1, lo_idx - 17), -1):
                val = _point_val(idx)
                if val is not None and math.isfinite(times[idx]):
                    left_anchor = (times[idx], val)
                    break
            right_anchor = None
            for idx in range(hi_idx, min(len(times), hi_idx + 16)):
                val = _point_val(idx)
                if val is not None and math.isfinite(times[idx]):
                    right_anchor = (times[idx], val)
                    break

            cache[key] = SeriesCache(
                key,
                times[lo_idx:hi_idx],
                mins_all[lo_idx:hi_idx],
                maxs_all[lo_idx:hi_idx],
                means_all[lo_idx:hi_idx],
                left_anchor=left_anchor,
                right_anchor=right_anchor,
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

    def set_single_cursor_mode(self, enabled: bool) -> None:
        """开启/关闭单游尺 C（纯拖拽，不响应空白点击跳位）。"""
        self._single_cursor_enabled = bool(enabled)
        if self._single_cursor_enabled:
            lo, hi = self._view[0], self._view[1]
            if self._cursor_c is None or not (lo <= self._cursor_c <= hi):
                self._cursor_c = lo + (hi - lo) * 0.5
        else:
            self._cursor_c = None
            if self._dragging_cursor == "C":
                self._dragging_cursor = None
            if self._hovered_cursor == "C":
                self._hovered_cursor = None
        self._publish_readout()
        self.update()

    def clear_single_cursor(self) -> None:
        self._cursor_c = None
        self._single_cursor_enabled = False
        if self._dragging_cursor == "C":
            self._dragging_cursor = None
        self._publish_readout()
        self.update()

    def set_ab_mode(self, enabled: bool) -> None:
        """开启/关闭 A/B 双游标（开启时自动放置于视口 25% 与 75%，纯拖拽调整）。"""
        self._ab_enabled = bool(enabled)
        if self._ab_enabled:
            lo, hi = self._view[0], self._view[1]
            span = max(1e-12, hi - lo)
            if self._cursor_a is None or not (lo <= self._cursor_a <= hi):
                self._cursor_a = lo + span * 0.25
            if self._cursor_b is None or not (lo <= self._cursor_b <= hi):
                self._cursor_b = lo + span * 0.75
        else:
            self._cursor_a = None
            self._cursor_b = None
            self._ab_next_is_a = True
            if self._dragging_cursor in ("A", "B"):
                self._dragging_cursor = None
            if self._hovered_cursor in ("A", "B"):
                self._hovered_cursor = None
        self._publish_readout()
        self.update()

    def clear_ab_cursors(self) -> None:
        self._cursor_a = None
        self._cursor_b = None
        self._ab_next_is_a = True
        if self._dragging_cursor in ("A", "B"):
            self._dragging_cursor = None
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

    def _find_scroll_area(self) -> QScrollArea | None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent if parent.widget() is self else None
            parent = parent.parentWidget()
        return None

    def _clear_resize_refine_suppression(self) -> None:
        self._suppress_resize_refine = False
        self._last_canvas_width = int(self.width())
        scroll = self._find_scroll_area()
        self._last_container_width = int(scroll.width()) if scroll is not None else int(self.width())

    def _suppress_resize_refine_briefly(self, duration_ms: int = 50) -> None:
        self._suppress_resize_refine = True
        self._unsuppress_resize_timer.start(max(0, int(duration_ms)))

    def set_resize_deferred(self, deferred: bool) -> None:
        """在外部侧栏或抽屉动画期间暂缓 resizeEvent 触发精化取数，结束后统一精化一次。"""
        flag = bool(deferred)
        if flag == self._resize_deferred:
            return
        self._resize_deferred = flag
        if flag:
            self._deferred_resize_pending = False
            self._deferred_start_width = int(self.width())
        else:
            pending = self._deferred_resize_pending
            self._deferred_resize_pending = False
            cur_w = int(self.width())
            if (pending and cur_w > 0 and cur_w != self._deferred_start_width
                    and self._session is not None
                    and not self._suppress_resize_refine):
                self._schedule_refine(40)

    def _push_wheel_undo(self) -> None:
        """滚轮连续缩放按 400ms 合并为一条撤销记录，支持 Ctrl+Z 回退。"""
        now = time.monotonic()
        if now - self._last_wheel_undo_ts > 0.4:
            self._push_undo()
        self._last_wheel_undo_ts = now

    def _prune_view(self) -> None:
        full = max(1e-12, self._full[1] - self._full[0])
        # 允许超长日志（如 100h）仍能缩放到 0.1ms（不锁死在 full * 1e-6）
        min_span = min(1e-4, full * MIN_SPAN_RATIO)
        # 允许 X 轴自由缩小查看超出原始时间跨度的视野（最多 50× 全跨度），双击 / FIT X 可一键归位。
        max_span = full * 50.0
        span = self._view[1] - self._view[0]
        if span <= 0 or not math.isfinite(span):
            self._view = [self._full[0], self._full[1]]
            self._emit_viewport()
            return
        span = min(max(span, min_span), max_span)
        start = self._view[0]
        if span <= full:
            if start < self._full[0]:
                start = self._full[0]
            if start + span > self._full[1]:
                start = self._full[1] - span
            if start < self._full[0]:
                start = self._full[0]
        else:
            # 缩小时保持数据段 [_full[0], _full[1]] 始终落在视口内，防止曲线被推到画布外。
            if start > self._full[0]:
                start = self._full[0]
            if start + span < self._full[1]:
                start = self._full[1] - span
        self._view = [start, start + span]
        self._emit_viewport()

    def set_view_window(self, t0: float, t1: float, *, coarse: bool = True,
                        push_undo: bool = False) -> None:
        """显式设置当前时间视口（供 MinimapScrubber 拖拽缩放/平移调用）。"""
        try:
            a, b = float(t0), float(t1)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(a) and math.isfinite(b)):
            return
        if b < a:
            a, b = b, a
        if b <= a:
            return
        if push_undo:
            self._push_undo()
        self._view = [a, b]
        self._prune_view()
        if coarse:
            self._schedule_coarse_fetch()
            self._schedule_refine(120)
        else:
            self._pan_timer.stop()
            self._pending_coarse_fetch = False
            self._refine_timer.stop()
            self._coarse = False
            self._request_view(self._actual_width(), force=True)
            self._publish_readout()

    def set_y_override(self, key: str, lo: float | None, hi: float | None) -> None:
        """手动设置或清除单条曲线的 Y 轴覆盖范围（纯布局重绘，0 次 view() 调用）。"""
        if not key:
            return
        if lo is None or hi is None:
            if key in self._y_override:
                self._y_override.pop(key, None)
                self._invalidate_layout()
                self._publish_readout()
            return
        try:
            lo_f, hi_f = float(lo), float(hi)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(lo_f) and math.isfinite(hi_f)) or hi_f <= lo_f:
            return
        self._y_override[key] = (lo_f, hi_f)
        self._invalidate_layout()
        self._publish_readout()

    def y_override(self, key: str) -> tuple[float, float] | None:
        return self._override_range(key)

    def effective_y_range(self, key: str) -> tuple[float, float]:
        return _safe_range(*self._y_range(key))

    def zoom_at(self, factor: float, x: float | None = None, *, fetch: bool = True,
                coarse: bool = True) -> None:
        """以画布 x 坐标为中心缩放（滚轮 / 自检共用），默认粗粒度取数。"""
        rect = self._time_rect()
        if rect.width() <= 1:
            return
        px = rect.center().x() if x is None else float(x)
        fraction = (px - rect.left()) / rect.width()
        fraction = max(0.0, min(1.0, fraction))
        span = self._view[1] - self._view[0]
        anchor = self._view[0] + fraction * span
        new_span = span * float(factor)
        self._push_wheel_undo()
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
        rect = self._time_rect()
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
        """按当前 Y 轴分组返回 key（lanes 每车道一组，unit_lanes 同单位一组，归一化轴不进组）。"""
        if self._mode == "lanes":
            return [[key] for key in self.visible_keys()]
        if self._mode == "unit_lanes":
            return [keys for _unit, keys in self._unit_groups()]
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
        t0, t1 = self._view
        for key in keys:
            cache = self._cache.get(key)
            if cache is None:
                continue
            found_in_window = False
            for values in (cache.mins, cache.maxs):
                for value in values:
                    if not _finite(value):
                        continue
                    number = float(value)
                    lo = number if lo is None else min(lo, number)
                    hi = number if hi is None else max(hi, number)
                    found_in_window = True
            if not found_in_window:
                # 窗口落在相邻两帧之间时，按左右锚点在视口边界的值参与 FIT Y
                la, ra = cache.left_anchor, cache.right_anchor
                if la is not None and ra is not None and ra[0] > la[0]:
                    dt = ra[0] - la[0]
                    for tb in (t0, t1):
                        v = la[1] + (ra[1] - la[1]) * ((tb - la[0]) / dt)
                        if math.isfinite(v):
                            lo = v if lo is None else min(lo, v)
                            hi = v if hi is None else max(hi, v)
                elif la is not None and math.isfinite(la[1]):
                    lo = la[1] if lo is None else min(lo, la[1])
                    hi = la[1] if hi is None else max(hi, la[1])
                elif ra is not None and math.isfinite(ra[1]):
                    lo = ra[1] if lo is None else min(lo, ra[1])
                    hi = ra[1] if hi is None else max(hi, ra[1])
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
        """只改 Y 覆盖 + 重算布局：不调 ``_request_view``（不取数）。

        支持自由放大与缩小 Y 轴（不再被 ``full_span`` 封顶），以鼠标纵坐标为锚点缩放；
        双击 Y 轴或点击 Fit Y / Fit All 可一键恢复自适应范围。
        """
        keys = [key for key in keys if self._visible.get(key)]
        if not keys:
            return
        fraction = max(0.0, min(1.0, float(fraction)))
        full_lo = min(self._series_range(key)[0] for key in keys)
        full_hi = max(self._series_range(key)[1] for key in keys)
        full_span = full_hi - full_lo
        if not (math.isfinite(full_span) and full_span > 0):
            full_span = 1.0
        ranges = [self._override_range(key) or self._series_range(key) for key in keys]
        lo = min(item[0] for item in ranges)
        hi = max(item[1] for item in ranges)
        span = hi - lo
        if not (math.isfinite(span) and span > 0):
            return
        self._push_wheel_undo()
        anchor = lo + fraction * span
        min_span = max(full_span * MIN_SPAN_RATIO, 1e-9)
        max_span = max(full_span * 1000.0, 1e9)
        new_span = max(min_span, min(max_span, span * float(factor)))
        new_lo = anchor - fraction * new_span
        new_hi = new_lo + new_span
        if not (math.isfinite(new_lo) and math.isfinite(new_hi)) or new_hi <= new_lo:
            return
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
        self._suppress_resize_refine_briefly(150)
        self._mode = mode
        # A：模式变了，旧 Y 覆盖的轴语义不再成立。
        self._y_override.clear()
        self._update_min_height()
        self._invalidate_layout()
        self._last_canvas_width = int(self.width())
        scroll = self._find_scroll_area()
        self._last_container_width = int(scroll.width()) if scroll is not None else int(self.width())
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
        self._publish_readout()
        return (time.perf_counter() - started) * 1000.0

    def set_series_visible(self, key: str, visible: bool) -> None:
        if key not in self._visible:
            return
        if self._visible[key] == bool(visible):
            return
        self._suppress_resize_refine_briefly(50)
        self._visible[key] = bool(visible)
        if not visible and self._selected_key == key:
            vis = self.visible_keys()
            self._selected_key = vis[0] if vis else None
        self._update_min_height()
        self._invalidate_layout()
        self._publish_readout()

    def set_series_visible_bulk(self, updates: dict[str, bool]) -> bool:
        """批量更新多条曲线可见性：单次布局重算、单次离屏缓存清空、单次读数发布与单次重绘。"""
        changed = False
        for key, visible in (updates or {}).items():
            if key not in self._visible:
                continue
            val = bool(visible)
            if self._visible[key] != val:
                self._visible[key] = val
                changed = True
        if not changed:
            return False
        self._suppress_resize_refine_briefly(50)
        if self._selected_key is not None and not self._visible.get(self._selected_key, False):
            vis = self.visible_keys()
            self._selected_key = vis[0] if vis else None
        self._update_min_height()
        self._invalidate_layout()
        self._publish_readout()
        return True

    def set_all_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if not self.set_series_visible_bulk({key: flag for key in self._keys}):
            if not flag:
                self._selected_key = None

    def palette_id(self) -> str:
        return self._palette_id

    def set_palette(self, palette_id: str, *, recolor_all: bool = False) -> str:
        """切换当前色板；``recolor_all=True`` 时按新色板与线型组合重绘所有曲线。"""
        spec = color_palettes.get_palette(palette_id)
        self._palette_id = spec.id
        if recolor_all and self._keys:
            mode = theme_tokens.get_mode()
            for idx, key in enumerate(self._keys):
                col, pen = color_palettes.color_and_pen_for_index(self._palette_id, idx, mode)
                st = self._styles.get(key)
                if st is None:
                    self._styles[key] = SeriesStyle(col, pen_style=pen, custom_color=False)
                else:
                    st.color = col
                    st.pen_style = pen
                    st.custom_color = False
            self._geometry.clear()
            self._backing_pixmap = None
            self._layout_version += 1
            self._publish_readout()
            self.update()
        return self._palette_id

    def remap_palette_for_theme(self) -> None:
        """深浅主题切换时，自动适配非用户自定义颜色；用户手动指定的自定义颜色保持不变。"""
        mode = theme_tokens.get_mode()
        changed = False
        for idx, key in enumerate(self._keys):
            st = self._styles.get(key)
            if st is None or st.custom_color:
                continue
            # 若属于默认色板或非自定义槽位，按当前色板与主题重新校准亮度
            if self._palette_id == color_palettes.DEFAULT_PALETTE_ID:
                new_col = _remap_theme_color(st.color)
            else:
                new_col, _pen = color_palettes.color_and_pen_for_index(self._palette_id, idx, mode)
            if new_col != st.color:
                st.color = new_col
                changed = True
        if changed:
            self._geometry.clear()
            self._backing_pixmap = None
            self._layout_version += 1

    def set_series_color(self, key: str, color: str, *, custom: bool = True) -> None:
        if key in self._styles and QColor(color).isValid():
            self._styles[key].color = color
            self._styles[key].custom_color = bool(custom)
            self._geometry.pop(key, None)
            self._backing_pixmap = None
            self._layout_version += 1
            self._publish_readout()
            self.update()

    def set_series_pen_style(self, key: str, pen_style: str) -> None:
        if key in self._styles and pen_style in color_palettes.PEN_STYLE_LABELS:
            if self._styles[key].pen_style != pen_style:
                self._styles[key].pen_style = pen_style
                self._backing_pixmap = None
                self.update()

    def set_series_line_style(self, key: str, line_style: str) -> None:
        if key in self._styles and line_style in LINE_STYLE_LABELS:
            self._styles[key].line_style = line_style
            self._geometry.pop(key, None)
            self._backing_pixmap = None
            self._layout_version += 1
            self.update()

    def set_series_line_width(self, key: str, width: float) -> None:
        if key not in self._styles:
            return
        try:
            w = float(width)
        except (TypeError, ValueError):
            return
        if not math.isfinite(w):
            return
        w = max(0.5, min(6.0, w))
        if abs(self._styles[key].line_width - w) > 1e-4:
            self._styles[key].line_width = w
            self._backing_pixmap = None
            self.update()

    def set_series_show_mean(self, key: str, enabled: bool | None) -> None:
        if key not in self._styles:
            return
        val = None if enabled is None else bool(enabled)
        if self._styles[key].show_mean != val:
            self._styles[key].show_mean = val
            self._backing_pixmap = None
            self.update()

    def set_stats(self, stats: list[dict] | None) -> None:
        for item in (stats or []):
            key = str(item.get("key") or "")
            if key:
                self._stats[key] = dict(item)
        self._invalidate_layout()

    def set_active_keys(self, keys: list[str]) -> None:
        self._active_keys = {str(key) for key in keys}

    # ------------------------------------------------- 按信号异常值剔除 ----
    def outlier_filter(self, key: str) -> dict | None:
        flt = self._outlier_filters.get(str(key))
        return dict(flt) if flt else None

    def outlier_filters(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._outlier_filters.items()}

    def set_signal_outlier_filter(self, key: str, spec: dict | None) -> dict:
        """为指定信号设置或关闭异常值剔除（优先走 Rust 内核全量重算，静态模式本地回退）。"""
        key = str(key or "")
        if not key:
            return {"ok": False, "error": "empty key"}
        mode = str((spec or {}).get("mode") or "off").strip().lower()
        payload: dict | None = None
        if mode in ("range", "spike", "mad"):
            payload = {"mode": mode}
            if mode == "range":
                if (spec or {}).get("min") is not None:
                    payload["min"] = float(spec["min"])
                if (spec or {}).get("max") is not None:
                    payload["max"] = float(spec["max"])
                if "min" not in payload and "max" not in payload:
                    mode = "off"
                    payload = None
            else:
                thr = (spec or {}).get("threshold")
                if thr is None or not _finite(thr) or float(thr) <= 0.0:
                    return {"ok": False, "error": "阈值必须为正数"}
                payload["threshold"] = float(thr)
        else:
            mode = "off"

        if self._session is not None and hasattr(self._session, "set_signal_filter"):
            try:
                res = dict(self._session.set_signal_filter(key, payload))
            except Exception as exc:  # noqa: BLE001 - 非法配置返回给 UI，不崩主线程
                return {"ok": False, "error": str(exc)}
            st = res.get("stats")
            if isinstance(st, dict) and st.get("key"):
                self._stats[key] = dict(st)
            self._tab_cache_store.pop(key, None)
            if payload is None or res.get("mode") == "off":
                self._outlier_filters.pop(key, None)
            else:
                saved = dict(payload)
                saved["removed"] = int(res.get("removed") or 0)
                saved["kept"] = int(res.get("kept") or 0)
                saved["lo"] = res.get("lo")
                saved["hi"] = res.get("hi")
                self._outlier_filters[key] = saved
            self._invalidate_layout()
            self._request_view(self._actual_width(), force=True)
            return res

        if self._static_data_raw is not None:
            res = self._apply_static_outlier_filter(key, payload)
            self._invalidate_layout()
            self._request_view(self._actual_width(), force=True)
            return res

        if payload is None:
            self._outlier_filters.pop(key, None)
        else:
            self._outlier_filters[key] = dict(payload)
        return {"ok": True, "key": key, "mode": mode, "removed": 0, "kept": 0}

    def _apply_static_outlier_filter(self, key: str, payload: dict | None) -> dict:
        """静态数据通道（不建缓存继续 / 单元测试）的本地异常值过滤回退。"""
        raw_series = list((self._static_data_raw or {}).get("series") or [])
        cur_series = list((self._static_data or {}).get("series") or [])
        if len(cur_series) != len(raw_series):
            cur_series = [dict(s) for s in raw_series]
        target_idx = -1
        for idx, item in enumerate(raw_series):
            if _series_key(item) == key:
                target_idx = idx
                break
        if target_idx < 0:
            return {"ok": False, "error": f"未找到信号 {key}"}
        raw_item = raw_series[target_idx]
        ts = list(raw_item.get("t") or [])
        mins = list(raw_item.get("min") or [])
        maxs = list(raw_item.get("max") or [])
        means = list(raw_item.get("mean") or [])
        n = len(ts)

        def _val_at(i: int) -> float | None:
            for arr in (means, maxs, mins):
                if i < len(arr) and _finite(arr[i]):
                    return float(arr[i])
            return None

        vals = [_val_at(i) for i in range(n)]
        lo_bound: float | None = None
        hi_bound: float | None = None
        keep_mask = [True] * n
        removed = 0

        if payload is not None:
            mode = str(payload.get("mode") or "off")
            if mode == "range":
                lo_bound = payload.get("min")
                hi_bound = payload.get("max")
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    if (lo_bound is not None and v < lo_bound) or (hi_bound is not None and v > hi_bound):
                        keep_mask[i] = False
                        removed += 1
            elif mode == "mad":
                k = float(payload.get("threshold") or 3.5)
                finite_vals = sorted(v for v in vals if v is not None)
                if len(finite_vals) >= 3:
                    mid = len(finite_vals) // 2
                    med = finite_vals[mid] if len(finite_vals) % 2 == 1 else 0.5 * (finite_vals[mid - 1] + finite_vals[mid])
                    devs = sorted(abs(x - med) for x in finite_vals)
                    mad = devs[mid] if len(devs) % 2 == 1 else 0.5 * (devs[mid - 1] + devs[mid])
                    sigma = 1.4826 * mad
                    if sigma <= 1e-12:
                        q25 = finite_vals[len(finite_vals) // 4]
                        q75 = finite_vals[(3 * len(finite_vals)) // 4]
                        sigma = abs(q75 - q25) / 1.3489795 if abs(q75 - q25) > 1e-12 else max(abs(med) * 1e-6, 1e-9)
                    lo_bound = med - k * sigma
                    hi_bound = med + k * sigma
                    for i, v in enumerate(vals):
                        if v is not None and (v < lo_bound or v > hi_bound):
                            keep_mask[i] = False
                            removed += 1
            elif mode == "spike":
                thr = float(payload.get("threshold") or 0.0)
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    win = [vals[j] for j in range(max(0, i - 2), min(n, i + 3)) if vals[j] is not None]
                    if len(win) >= 3:
                        win.sort()
                        m = len(win) // 2
                        med = win[m] if len(win) % 2 == 1 else 0.5 * (win[m - 1] + win[m])
                        if abs(v - med) > thr:
                            keep_mask[i] = False
                            removed += 1

        new_item = dict(raw_item)
        new_item["t"] = [ts[i] for i in range(n) if keep_mask[i]]
        new_item["min"] = [mins[i] for i in range(n) if i < len(mins) and keep_mask[i]]
        new_item["max"] = [maxs[i] for i in range(n) if i < len(maxs) and keep_mask[i]]
        new_item["mean"] = [means[i] for i in range(n) if i < len(means) and keep_mask[i]]
        kept_vals = [vals[i] for i in range(n) if keep_mask[i] and vals[i] is not None]
        st = {
            "key": key,
            "count": len(kept_vals),
            "vmin": min(kept_vals) if kept_vals else 0.0,
            "vmax": max(kept_vals) if kept_vals else 0.0,
            "mean": (sum(kept_vals) / len(kept_vals)) if kept_vals else 0.0,
            "first": kept_vals[0] if kept_vals else 0.0,
            "last": kept_vals[-1] if kept_vals else 0.0,
            "pending": False,
            "filtered_count": removed,
        }
        new_item["count"] = st["count"]
        new_item["vmin"] = st["vmin"]
        new_item["vmax"] = st["vmax"]
        new_item["mean_all"] = st["mean"]
        cur_series[target_idx] = new_item
        self._static_data = {**(self._static_data or {}), "series": cur_series}
        self._stats[key] = st
        if payload is None:
            self._outlier_filters.pop(key, None)
        else:
            saved = dict(payload)
            saved["removed"] = removed
            saved["kept"] = len(kept_vals)
            saved["lo"] = lo_bound
            saved["hi"] = hi_bound
            self._outlier_filters[key] = saved
        return {
            "ok": True,
            "key": key,
            "mode": str(payload["mode"]) if payload else "off",
            "removed": removed,
            "kept": len(kept_vals),
            "lo": lo_bound,
            "hi": hi_bound,
            "stats": st,
        }

    def refresh_view(self) -> None:
        self._request_view(self._actual_width(), force=True)

    def _invalidate_layout(self) -> None:
        self._layout_version += 1
        self._geometry.clear()
        self._multi_axes_cache = None
        self._lane_rects_cache = None
        self._lane_group_rects_cache = None
        self._unit_lane_rects_cache = None
        self._backing_pixmap = None
        self._backing_key = None
        self.update()

    # ------------------------------------------------- 平行参考线 & Common Axis ----
    def reference_lines(self) -> list[ReferenceLine]:
        return list(self._ref_lines)

    def set_reference_lines(self, lines: list[ReferenceLine]) -> None:
        self._ref_lines = list(lines or [])
        self._ref_lines_version += 1
        self._backing_pixmap = None
        self.update()

    def add_reference_line(self, line: ReferenceLine) -> None:
        self._ref_lines.append(line)
        self._ref_lines_version += 1
        self._backing_pixmap = None
        self.update()

    def update_reference_line(self, line: ReferenceLine) -> bool:
        for idx, old in enumerate(self._ref_lines):
            if old.id == line.id:
                self._ref_lines[idx] = line
                self._ref_lines_version += 1
                self._backing_pixmap = None
                self.update()
                return True
        return False

    def remove_reference_line(self, line_id: str) -> bool:
        before = len(self._ref_lines)
        self._ref_lines = [ln for ln in self._ref_lines if ln.id != line_id]
        if len(self._ref_lines) != before:
            self._ref_lines_version += 1
            self._backing_pixmap = None
            self.update()
            return True
        return False

    def set_reference_line_visible(self, line_id: str, visible: bool) -> None:
        for ln in self._ref_lines:
            if ln.id == line_id:
                ln.visible = bool(visible)
                self._ref_lines_version += 1
                self._backing_pixmap = None
                self.update()
                return

    def axis_groups(self) -> dict[str, list[str]]:
        return {g: list(ks) for g, ks in self._axis_groups.items() if ks}

    def set_axis_groups(self, groups: dict[str, list[str]] | None) -> None:
        cleaned: dict[str, list[str]] = {}
        seen: set[str] = set()
        for gname, ks in (groups or {}).items():
            name = str(gname or "").strip()
            if not name or not isinstance(ks, (list, tuple)):
                continue
            members: list[str] = []
            for k in ks:
                ks_str = str(k or "").strip()
                if ks_str and ks_str not in seen:
                    seen.add(ks_str)
                    members.append(ks_str)
            if len(members) >= 2:
                cleaned[name] = members
        self._axis_groups = cleaned
        self._update_min_height()
        self._invalidate_layout()

    def create_axis_group(self, name: str, keys: list[str]) -> str | None:
        gname = str(name or "").strip()
        uniq = list(dict.fromkeys(str(k) for k in (keys or []) if k))
        if not gname or len(uniq) < 2:
            return None
        remove_set = set(uniq)
        for old_g in list(self._axis_groups):
            rem = [k for k in self._axis_groups[old_g] if k not in remove_set]
            if len(rem) >= 2:
                self._axis_groups[old_g] = rem
            else:
                self._axis_groups.pop(old_g, None)
        self._axis_groups[gname] = uniq
        self._update_min_height()
        self._invalidate_layout()
        return gname

    def remove_from_axis_groups(self, keys: list[str]) -> bool:
        remove_set = {str(k) for k in (keys or []) if k}
        if not remove_set:
            return False
        changed = False
        for gname in list(self._axis_groups):
            before = self._axis_groups[gname]
            after = [k for k in before if k not in remove_set]
            if len(after) != len(before):
                changed = True
                if len(after) >= 2:
                    self._axis_groups[gname] = after
                else:
                    self._axis_groups.pop(gname, None)
        if changed:
            self._update_min_height()
            self._invalidate_layout()
        return changed

    def rename_axis_group(self, old_name: str, new_name: str) -> bool:
        old = str(old_name or "").strip()
        new = str(new_name or "").strip()
        if not old or not new or old not in self._axis_groups or old == new:
            return False
        ordered: dict[str, list[str]] = {}
        for k, v in self._axis_groups.items():
            ordered[new if k == old else k] = v
        self._axis_groups = ordered
        self._invalidate_layout()
        return True

    def group_for_key(self, key: str) -> str | None:
        for gname, members in self._axis_groups.items():
            if key in members:
                return gname
        return None

    def group_map_for_legend(self) -> dict[str, tuple[str, str]]:
        """返回 ``{signal_key: (group_name, accent_hex)}``，供图例行左侧色条与组名标识使用。"""
        pal = theme_tokens.current().series_palette
        out: dict[str, tuple[str, str]] = {}
        for idx, (gname, members) in enumerate(self._axis_groups.items()):
            col = pal[(idx * 2) % len(pal)] if pal else theme_tokens.current().accent
            for k in members:
                out[k] = (gname, col)
        return out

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

    def effective_unit(self, key: str) -> str:
        """返回信号的有效显示单位（优先使用用户自定义单位覆盖，否则回落 DBC 单位）。"""
        if key in self._unit_overrides:
            return self._unit_overrides[key]
        return str((self._signal_meta.get(key) or {}).get("unit") or "").strip()

    def original_unit(self, key: str) -> str:
        """返回信号在 DBC 中的原始单位。"""
        return str((self._signal_meta.get(key) or {}).get("unit") or "").strip()

    def effective_decimals(self, key: str) -> int | None:
        """返回信号的小数位数覆盖（None 表示自适应）。"""
        val = self._decimals_overrides.get(key)
        return int(val) if isinstance(val, int) and 0 <= val <= 6 else None

    def unit_overrides(self) -> dict[str, str]:
        return dict(self._unit_overrides)

    def decimals_overrides(self) -> dict[str, int]:
        return dict(self._decimals_overrides)

    def set_unit_overrides(self, overrides: dict[str, str] | None) -> None:
        self._unit_overrides = {
            str(k): str(v).strip()
            for k, v in (overrides or {}).items()
            if isinstance(k, str) and k and v is not None
        }
        self._invalidate_layout()
        self._update_min_height()
        self._publish_readout()
        self.update()

    def set_decimals_overrides(self, overrides: dict[str, int] | None) -> None:
        cleaned: dict[str, int] = {}
        for k, v in (overrides or {}).items():
            if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool):
                iv = int(v)
                if 0 <= iv <= 6:
                    cleaned[k] = iv
        self._decimals_overrides = cleaned
        self._publish_readout()
        self.update()

    def set_signal_display_override(
        self,
        key: str,
        *,
        unit_override: object = ...,
        decimals_override: object = ...,
    ) -> None:
        """按信号覆盖显示单位与小数位数（传 ``None`` 恢复 DBC 原始/自动，传 ``...`` 不改动）。"""
        if not key:
            return
        if unit_override is not ...:
            if unit_override is None:
                self._unit_overrides.pop(key, None)
            else:
                self._unit_overrides[key] = str(unit_override).strip()
        if decimals_override is not ...:
            if decimals_override is None:
                self._decimals_overrides.pop(key, None)
            else:
                try:
                    iv = max(0, min(6, int(decimals_override)))
                    self._decimals_overrides[key] = iv
                except (TypeError, ValueError):
                    self._decimals_overrides.pop(key, None)
        self._invalidate_layout()
        self._update_min_height()
        self._publish_readout()
        self.update()

    def mixed_units(self) -> bool:
        units = set()
        for key in self.visible_keys():
            unit = self.effective_unit(key)
            if unit:
                units.add(unit)
        return len(units) > 1

    # ----------------------------------------------------------- 布局 ----
    def _is_stacked_mode(self) -> bool:
        return self._mode in ("lanes", "unit_lanes")

    def _unit_groups(self) -> list[tuple[str, list[str]]]:
        """同单位合并分组（融合 Common Axis 方案 A：已手动编组信号优先按组共轴，其余按有效单位归并）。"""
        groups: dict[str, list[str]] = {}
        order: list[str] = []
        for key in self.visible_keys():
            gname = self.group_for_key(key)
            if gname:
                bucket = f"共轴·{gname}"
            else:
                bucket = self.effective_unit(key) or "无量纲"
            if bucket not in groups:
                groups[bucket] = []
                order.append(bucket)
            groups[bucket].append(key)
        return [(u, groups[u]) for u in order]

    def _lane_groups(self) -> list[tuple[str, list[str], bool]]:
        """车道模式分组（融合 Common Axis 方案 A：已编组信号合并到同一子图共轴，未编组信号各自独立车道）。"""
        vis = self.visible_keys()
        if not vis:
            return []
        if not self._axis_groups:
            return [(k, [k], False) for k in vis]
        vis_set = set(vis)
        emitted_groups: set[str] = set()
        result: list[tuple[str, list[str], bool]] = []
        for key in vis:
            gname = self.group_for_key(key)
            if gname:
                if gname in emitted_groups:
                    continue
                emitted_groups.add(gname)
                members = [k for k in vis if self.group_for_key(k) == gname and k in vis_set]
                if len(members) >= 2:
                    result.append((f"共轴·{gname}", members, True))
                elif members:
                    result.append((members[0], members, False))
            else:
                result.append((key, [key], False))
        return result

    def _lane_group_rects(self) -> list[tuple[str, list[str], QRectF, bool]]:
        cached = self._lane_group_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        groups = self._lane_groups()
        if not groups:
            self._lane_group_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        height = (bottom - top) / len(groups)
        gap = min(3.0, max(1.0, height * 0.08))
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects = [
            (label, keys, QRectF(left, top + index * height, width, max(8.0, height - gap)), is_grp)
            for index, (label, keys, is_grp) in enumerate(groups)
        ]
        self._lane_group_rects_cache = (self._layout_version, rects)
        return rects

    def _unit_lane_rects(self) -> list[tuple[str, list[str], QRectF]]:
        cached = self._unit_lane_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        groups = self._unit_groups()
        if not groups:
            self._unit_lane_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        height = (bottom - top) / len(groups)
        gap = min(4.0, max(1.0, height * 0.06))
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects = [
            (unit, keys, QRectF(left, top + index * height, width, max(10.0, height - gap)))
            for index, (unit, keys) in enumerate(groups)
        ]
        self._unit_lane_rects_cache = (self._layout_version, rects)
        return rects

    def _time_rect(self) -> QRectF:
        if self._is_stacked_mode():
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
        if self._mode == "lanes":
            for _label, keys, rect, _is_grp in self._lane_group_rects():
                if key in keys:
                    return rect
            return None
        if self._mode == "unit_lanes":
            for _unit, keys, rect in self._unit_lane_rects():
                if key in keys:
                    return rect
            return None
        return self._overlay_rect()

    def _time_axis_band(self) -> QRectF:
        """X 轴带：车道/同单位模式时间轴吸顶于 ``_last_sticky_top``，叠加模式在底部（约 26px）。"""
        rect = self._time_rect()
        if self._is_stacked_mode():
            top = max(0.0, self._last_sticky_top)
            return QRectF(rect.left(), top, rect.width(), max(24.0, float(PLOT_TOP)))
        return QRectF(rect.left(), rect.bottom(), rect.width(), 26.0)

    def _y_axis_bands(self) -> list[tuple[str, list[str], QRectF]]:
        """当前画出的每根 Y 轴：(axis id, 该轴对应的 key, 命中矩形)。

        归一化轴（0–100%）不入列：它的语义不允许被 Y 覆盖 / 滚轮改写。
        """
        rect = self._time_rect()
        bands: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "lanes":
            for label, keys, lane, _is_grp in self._lane_group_rects():
                bands.append((label, list(keys),
                              QRectF(0.0, lane.top(), LANE_LEFT, lane.height())))
            return bands
        if self._mode == "unit_lanes":
            for unit, keys, lane in self._unit_lane_rects():
                bands.append((f"unit:{unit}", list(keys),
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
                if not vals:
                    for anchor in (cache.left_anchor, cache.right_anchor):
                        if anchor is not None and math.isfinite(anchor[1]):
                            vals.append(float(anchor[1]))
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
            gname = self.group_for_key(key)
            unit = f"共轴·{gname}" if gname else (self.effective_unit(key) or "无量纲")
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
            gname = self.group_for_key(key)
            if gname:
                group_keys = [k for k in self.visible_keys() if self.group_for_key(k) == gname]
                if len(group_keys) >= 2:
                    overrides = [self._override_range(k) for k in group_keys]
                    overrides = [item for item in overrides if item is not None]
                    if overrides:
                        return _safe_range(min(i[0] for i in overrides), max(i[1] for i in overrides))
                    ranges = [self._series_range(k) for k in group_keys]
                    return _safe_range(min(r[0] for r in ranges), max(r[1] for r in ranges))
            return self._override_range(key) or self._series_range(key)
        if self._mode == "unit_lanes":
            group_keys = [key]
            for _unit, keys in self._unit_groups():
                if key in keys:
                    group_keys = keys
                    break
            overrides = [self._override_range(k) for k in group_keys]
            overrides = [item for item in overrides if item is not None]
            if overrides:
                return _safe_range(min(i[0] for i in overrides), max(i[1] for i in overrides))
            ranges = [self._series_range(k) for k in group_keys]
            return _safe_range(min(r[0] for r in ranges), max(r[1] for r in ranges))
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
            count = max(1, len(self._lane_groups()))
            desired = int(PLOT_TOP + PLOT_BOTTOM + count * LANE_MIN_HEIGHT)
            self.setMinimumHeight(max(220, desired))
        elif self._mode == "unit_lanes":
            count = max(1, len(self._unit_groups()))
            desired = int(PLOT_TOP + PLOT_BOTTOM + count * max(LANE_MIN_HEIGHT, 96.0))
            self.setMinimumHeight(max(220, desired))
        else:
            self.setMinimumHeight(220)

    # ----------------------------------------------------------- 几何 ----
    @staticmethod
    def _lane_plot_bounds(rect: QRectF) -> tuple[float, float]:
        """车道内曲线 Y 轴有效绘制区：顶部预留 28px 给浮动名称胶囊，底部预留 10px 呼吸留白。"""
        h = rect.height()
        if h >= LANE_PAD_TOP + LANE_PAD_BOTTOM + 8.0:
            return rect.top() + LANE_PAD_TOP, rect.bottom() - LANE_PAD_BOTTOM
        pad_top = min(LANE_PAD_TOP, max(2.0, h * 0.36))
        pad_bot = min(LANE_PAD_BOTTOM, max(2.0, h * 0.14))
        top = rect.top() + pad_top
        bottom = rect.bottom() - pad_bot
        if bottom <= top + 2.0:
            return rect.top() + 1.0, rect.bottom() - 1.0
        return top, bottom

    @staticmethod
    def _clip_segment_rect(
        x1: float, y1: float, x2: float, y2: float,
        xmin: float, ymin: float, xmax: float, ymax: float,
    ) -> tuple[float, float, float, float] | None:
        """Liang-Barsky 精确线段裁剪，避免深度缩放后百万级越界坐标触发 Qt 绘制丢线。"""
        if (xmin <= x1 <= xmax and xmin <= x2 <= xmax
                and ymin <= y1 <= ymax and ymin <= y2 <= ymax):
            return x1, y1, x2, y2
        dx = x2 - x1
        dy = y2 - y1
        t0, t1 = 0.0, 1.0
        for p, q in (
            (-dx, x1 - xmin),
            (dx, xmax - x1),
            (-dy, y1 - ymin),
            (dy, ymax - y1),
        ):
            if abs(p) < 1e-18:
                if q < 0.0:
                    return None
            else:
                r = q / p
                if p < 0.0:
                    if r > t1:
                        return None
                    if r > t0:
                        t0 = r
                else:
                    if r < t0:
                        return None
                    if r < t1:
                        t1 = r
        return (x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy)

    @classmethod
    def _add_clipped_segment(
        cls,
        path: QPainterPath,
        x1: float, y1: float, x2: float, y2: float,
        clip_bounds: tuple[float, float, float, float],
        last_pt: tuple[float, float] | None,
    ) -> tuple[float, float] | None:
        seg = cls._clip_segment_rect(x1, y1, x2, y2, *clip_bounds)
        if seg is None:
            return None
        cx1, cy1, cx2, cy2 = seg
        if (last_pt is None
                or abs(last_pt[0] - cx1) > 1e-3
                or abs(last_pt[1] - cy1) > 1e-3):
            path.moveTo(cx1, cy1)
        path.lineTo(cx2, cy2)
        return (cx2, cy2)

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
        if self._is_stacked_mode():
            top_y, bottom = self._lane_plot_bounds(rect)
            scale = (bottom - top_y) / (hi - lo)
        else:
            bottom = rect.bottom()
            scale = rect.height() / (hi - lo)
        x0 = rect.left()
        width = rect.width()
        x1 = x0 + width
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        clip_bounds = (x0 - 4.0, rect.top() - 128.0, x1 + 4.0, rect.bottom() + 128.0)

        def _tx(t_val: float) -> float:
            return x0 + (t_val - t0) / span * width

        def _vy(v_val: float) -> float:
            return bottom - (v_val - lo) * scale

        def _interp_x(ta: float, va: float, tb: float, vb: float,
                      t_clip: float) -> float:
            dt = tb - ta
            if abs(dt) < 1e-18:
                return va
            return va + (vb - va) * ((t_clip - ta) / dt)

        # 仅按当前线型按需构建几何（省去无用 QPainterPath 开销）
        path = QPainterPath()
        mean = QPainterPath()
        scatter = QPolygonF()
        in_window_pts: list[tuple[float, float, float, float]] = []
        times = cache.times
        mins, maxs, means = cache.mins, cache.maxs, cache.means
        count = min(len(times), len(mins), len(maxs), len(means))
        for index in range(count):
            t = float(times[index])
            vmin, vmax, vmean = mins[index], maxs[index], means[index]
            if not (math.isfinite(t) and _finite(vmin) and _finite(vmax)):
                continue
            fmin, fmax = float(vmin), float(vmax)
            fmean = float(vmean) if _finite(vmean) else (fmin + fmax) * 0.5
            in_window_pts.append((t, fmin, fmax, fmean))

        left_anchor = cache.left_anchor
        right_anchor = cache.right_anchor
        if active_style == "scatter":
            for t, _fmin, _fmax, fmean in in_window_pts:
                if t0 <= t <= t1:
                    px, py = _tx(t), _vy(fmean)
                    if clip_bounds[1] <= py <= clip_bounds[3]:
                        scatter.append(QPointF(px, py))
            single_pt = None
        elif active_style == "step":
            path_last: tuple[float, float] | None = None
            mean_last: tuple[float, float] | None = None
            prev_t: float | None = None
            prev_ymean: float | None = None
            if left_anchor is not None and math.isfinite(left_anchor[1]):
                ly = _vy(left_anchor[1])
                prev_t = t0
                prev_ymean = ly
                if not in_window_pts and right_anchor is not None:
                    # 窗口完全落在相邻两帧之间：ZOH 水平保持穿出整个视口
                    path_last = self._add_clipped_segment(
                        path, x0, ly, x1, ly, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, x0, ly, x1, ly, clip_bounds, mean_last)
            for t, fmin, fmax, fmean in in_window_pts:
                px = _tx(t)
                ymin, ymax, ymean = _vy(fmin), _vy(fmax), _vy(fmean)
                if prev_t is not None and prev_ymean is not None:
                    px_prev = _tx(prev_t)
                    path_last = self._add_clipped_segment(
                        path, px_prev, prev_ymean, px, prev_ymean, clip_bounds, path_last)
                    path_last = self._add_clipped_segment(
                        path, px, prev_ymean, px, ymin, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, px_prev, prev_ymean, px, prev_ymean, clip_bounds, mean_last)
                    mean_last = self._add_clipped_segment(
                        mean, px, prev_ymean, px, ymean, clip_bounds, mean_last)
                if abs(ymax - ymin) > 0.25:
                    path_last = self._add_clipped_segment(
                        path, px, ymax, px, ymin, clip_bounds, path_last)
                prev_t = t
                prev_ymean = ymean
            if in_window_pts and right_anchor is not None and prev_t is not None and prev_ymean is not None:
                px_prev = _tx(prev_t)
                if px_prev < x1:
                    path_last = self._add_clipped_segment(
                        path, px_prev, prev_ymean, x1, prev_ymean, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, px_prev, prev_ymean, x1, prev_ymean, clip_bounds, mean_last)
            if path.isEmpty() and len(in_window_pts) == 1:
                t_only, _fmin, _fmax, fmean = in_window_pts[0]
                single_pt = QPointF(_tx(t_only), _vy(fmean))
            else:
                single_pt = None
        else:
            # 折线模式：先拼接左右窗外锚点，再按 [t0, t1] 精确线性插值裁剪，杜绝越界丢线与两帧间消失
            logical: list[tuple[float, float, float, float, bool]] = []
            if left_anchor is not None:
                lt, lv = left_anchor
                if not in_window_pts or lt < in_window_pts[0][0]:
                    logical.append((lt, lv, lv, lv, True))
            for t, fmin, fmax, fmean in in_window_pts:
                logical.append((t, fmin, fmax, fmean, False))
            if right_anchor is not None:
                rt, rv = right_anchor
                if not in_window_pts or rt > in_window_pts[-1][0]:
                    logical.append((rt, rv, rv, rv, True))

            path_last = None
            mean_last = None
            prev_seg: tuple[float, float, float, float] | None = None
            for t, fmin, fmax, fmean, is_anchor in logical:
                if prev_seg is not None:
                    pt, _pmin, pmax, pmean = prev_seg
                    # 若整段在 [t0, t1] 之外则跳过；跨越 t0/t1 时精确插值到边界
                    if t >= t0 and pt <= t1:
                        ta, va = pt, pmax
                        tb, vb = t, fmin
                        ma, mb = pmean, fmean
                        if ta < t0 and tb > ta:
                            va = _interp_x(ta, va, tb, vb, t0)
                            ma = _interp_x(ta, ma, tb, mb, t0)
                            ta = t0
                        if tb > t1 and tb > ta:
                            vb = _interp_x(ta, va, tb, vb, t1)
                            mb = _interp_x(ta, ma, tb, mb, t1)
                            tb = t1
                        path_last = self._add_clipped_segment(
                            path, _tx(ta), _vy(va), _tx(tb), _vy(vb), clip_bounds, path_last)
                        mean_last = self._add_clipped_segment(
                            mean, _tx(ta), _vy(ma), _tx(tb), _vy(mb), clip_bounds, mean_last)
                if not is_anchor and t0 <= t <= t1:
                    px = _tx(t)
                    ymin, ymax = _vy(fmin), _vy(fmax)
                    if abs(ymax - ymin) > 0.25:
                        path_last = self._add_clipped_segment(
                            path, px, ymin, px, ymax, clip_bounds, path_last)
                prev_seg = (t, fmin, fmax, fmean)
            if path.isEmpty() and len(in_window_pts) == 1:
                t_only, _fmin, _fmax, fmean = in_window_pts[0]
                single_pt = QPointF(_tx(t_only), _vy(fmean))
            else:
                single_pt = None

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
            self._draw_center_message(painter, self._empty_message)
            painter.end()
            return
        if self._can_use_backing_buffer() and not self._is_stacked_mode():
            dpr = max(1.0, float(self.devicePixelRatioF()))
            key = (self.width(), self.height(), round(dpr, 2),
                   self._data_version, self._layout_version, self._ref_lines_version,
                   pal.mode, self._show_mean, self._highlight_key, self._selected_key)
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
        elif self._mode == "unit_lanes":
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._paint_unit_lanes(painter, QRectF(event.rect()))
        else:
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._paint_overlay(painter)

        time_rect = self._time_rect()
        if (self._single_cursor_enabled or self._cursor_c is not None
                or self._ab_enabled or self._cursor_a is not None or self._cursor_b is not None):
            self._draw_cursors(painter, time_rect)
        if self._hover_t is not None and self._hover_pos is not None and self._dragging_cursor is None:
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
                     ((self.effective_unit(self.visible_keys()[0]) or "数值")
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
        self._draw_ref_lines_in_rect(painter, self.visible_keys(), rect, stacked=False)
        painter.restore()
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawRect(rect)

    def _paint_lanes(self, painter: QPainter, clip: QRectF) -> None:
        pal = theme_tokens.current()
        self._lane_action_rects = []
        lanes = self._lane_group_rects()
        if not lanes:
            return
        self._plot_rect = QRectF(LANE_LEFT, PLOT_TOP,
                                 max(10.0, self.width() - LANE_LEFT - 16.0),
                                 max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        for index, (label, keys, rect, is_group) in enumerate(lanes):
            if rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            selected = bool(self._selected_key is not None and self._selected_key in keys)
            bg = pal.plot_lane_even if index % 2 == 0 else pal.plot_lane_odd
            full_band = QRectF(0.0, rect.top(), float(self.width()), rect.height())
            painter.fillRect(full_band, QColor(bg))
            if selected:
                tint = QColor(pal.accent)
                tint.setAlpha(9 if is_light else 13)
                painter.fillRect(full_band, tint)
            if is_group:
                self._draw_grid(painter, rect)
            self._draw_time_grid(painter, rect)
            painter.setPen(QPen(QColor(pal.plot_border), 1.0))
            painter.drawLine(QPointF(rect.left(), rect.top() + LANE_HEADER_H),
                             QPointF(rect.left(), rect.bottom()))
            painter.drawLine(QPointF(0.0, rect.bottom()),
                             QPointF(float(self.width()), rect.bottom()))
            if is_group:
                self._draw_unit_lane_axis(painter, label, keys, rect)
            else:
                self._draw_lane_axis(painter, keys[0], rect)
            plot_clip = QRectF(rect.left(), rect.top() + LANE_HEADER_H,
                               rect.width(), max(1.0, rect.height() - LANE_HEADER_H))
            painter.save()
            painter.setClipRect(plot_clip)
            for k in keys:
                self._draw_series(painter, k)
            self._draw_ref_lines_in_rect(painter, keys, rect, stacked=True)
            painter.restore()
            if is_group:
                self._draw_unit_lane_header_bg(painter, rect, selected=selected)
                self._draw_unit_lane_pills(painter, label, keys, rect)
            else:
                self._draw_lane_pill(painter, keys[0], rect, selected=selected)
        # 粘性顶部时间轴：按滚动区实际视口顶部定位，避免局部 paintEvent 把时间轴画到中间车道上。
        scroll = self._find_scroll_area()
        if scroll is not None:
            sticky_top = float(scroll.verticalScrollBar().value())
        else:
            parent = self.parentWidget()
            sticky_top = float(-self.y()) if (parent is not None and self.y() < 0) else 0.0
        sticky_top = max(0.0, sticky_top)
        self._last_sticky_top = sticky_top
        header_rect = QRectF(0.0, sticky_top, self.width(), PLOT_TOP)
        painter.fillRect(header_rect, QColor(pal.plot_bg))
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawLine(QPointF(0.0, sticky_top + PLOT_TOP - 1.0),
                         QPointF(self.width(), sticky_top + PLOT_TOP - 1.0))
        axis_ref = QRectF(self._plot_rect.left(), sticky_top + PLOT_TOP,
                          self._plot_rect.width(), self._plot_rect.height())
        self._draw_time_axis(painter, axis_ref, at_top=True)

    def _paint_unit_lanes(self, painter: QPainter, clip: QRectF) -> None:
        """同单位合并模式：相同单位曲线融合在同一子图共享 Y 轴，不同单位纵向分道。"""
        pal = theme_tokens.current()
        self._lane_action_rects = []
        groups = self._unit_lane_rects()
        if not groups:
            return
        self._plot_rect = QRectF(LANE_LEFT, PLOT_TOP,
                                 max(10.0, self.width() - LANE_LEFT - 16.0),
                                 max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        for index, (unit, keys, rect) in enumerate(groups):
            if rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            selected = bool(self._selected_key and self._selected_key in keys)
            bg = pal.plot_lane_even if index % 2 == 0 else pal.plot_lane_odd
            full_band = QRectF(0.0, rect.top(), float(self.width()), rect.height())
            painter.fillRect(full_band, QColor(bg))
            if selected:
                tint = QColor(pal.accent)
                tint.setAlpha(9 if is_light else 13)
                painter.fillRect(full_band, tint)
            self._draw_grid(painter, rect)
            self._draw_time_grid(painter, rect)
            painter.setPen(QPen(QColor(pal.plot_border), 1.0))
            painter.drawLine(QPointF(rect.left(), rect.top() + LANE_HEADER_H),
                             QPointF(rect.left(), rect.bottom()))
            painter.drawLine(QPointF(0.0, rect.bottom()),
                             QPointF(float(self.width()), rect.bottom()))
            self._draw_unit_lane_axis(painter, unit, keys, rect)
            plot_clip = QRectF(rect.left(), rect.top() + LANE_HEADER_H,
                               rect.width(), max(1.0, rect.height() - LANE_HEADER_H))
            painter.save()
            painter.setClipRect(plot_clip)
            for key in keys:
                self._draw_series(painter, key)
            self._draw_ref_lines_in_rect(painter, keys, rect, stacked=True)
            painter.restore()
            self._draw_unit_lane_header_bg(painter, rect, selected=selected)
            self._draw_unit_lane_pills(painter, unit, keys, rect)
        # 与车道模式保持一致的吸顶时间轴
        scroll = self._find_scroll_area()
        if scroll is not None:
            sticky_top = float(scroll.verticalScrollBar().value())
        else:
            parent = self.parentWidget()
            sticky_top = float(-self.y()) if (parent is not None and self.y() < 0) else 0.0
        sticky_top = max(0.0, sticky_top)
        self._last_sticky_top = sticky_top
        header_rect = QRectF(0.0, sticky_top, self.width(), PLOT_TOP)
        painter.fillRect(header_rect, QColor(pal.plot_bg))
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawLine(QPointF(0.0, sticky_top + PLOT_TOP - 1.0),
                         QPointF(self.width(), sticky_top + PLOT_TOP - 1.0))
        axis_ref = QRectF(self._plot_rect.left(), sticky_top + PLOT_TOP,
                          self._plot_rect.width(), self._plot_rect.height())
        self._draw_time_axis(painter, axis_ref, at_top=True)

    def _draw_ref_lines_in_rect(self, painter: QPainter, keys: list[str], rect: QRectF, *,
                                stacked: bool) -> None:
        """在指定绘图矩形中绘制命中该窗口/信号的水平平行参考线与右端胶囊标注（随 PNG 截图一起出图）。"""
        if not self._ref_lines or not keys:
            return
        key_set = set(keys)
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        top_y, bot_y = self._lane_plot_bounds(rect) if stacked else (rect.top(), rect.bottom())
        span_y = max(1.0, bot_y - top_y)
        tag_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        tag_fm = QFontMetrics(tag_font)
        used_label_ys: list[float] = []

        for line in self._ref_lines:
            if not line.visible or line.axis != "y":
                continue
            target = line.target_key
            if target and target not in key_set:
                continue
            ref_key = target if (target and target in key_set) else keys[0]
            lo, hi = _safe_range(*self._y_range(ref_key))
            if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
                continue
            if line.value < lo or line.value > hi:
                continue
            y_px = bot_y - (line.value - lo) / (hi - lo) * span_y
            if y_px < rect.top() + 1.0 or y_px > rect.bottom() - 1.0:
                continue

            col = QColor(line.color) if QColor(line.color).isValid() else QColor(pal.error)
            pen = QPen(col, max(0.8, float(line.width)))
            pen.setStyle(_qt_pen_style(line.pen_style))
            painter.save()
            painter.setPen(pen)
            painter.drawLine(QPointF(rect.left(), y_px), QPointF(rect.right(), y_px))

            unit = self.effective_unit(ref_key) if ref_key else ""
            val_str = f"{_fmt_num(line.value, 6)}{(' ' + unit) if unit else ''}"
            text = f"{line.label} · {val_str}" if line.label else val_str
            tw = tag_fm.horizontalAdvance(text) + 12.0
            th = 17.0
            label_y = y_px - th - 2.0
            if label_y < rect.top() + 2.0:
                label_y = y_px + 2.0
            for prev_y in used_label_ys:
                if abs(label_y - prev_y) < th + 1.0:
                    label_y = prev_y + th + 2.0
            label_y = max(rect.top() + 2.0, min(rect.bottom() - th - 2.0, label_y))
            used_label_ys.append(label_y)
            pill_rect = QRectF(rect.right() - tw - 6.0, label_y, tw, th)
            bg = QColor(255, 255, 255, 232) if is_light else QColor(22, 26, 33, 224)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(col, 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(pill_rect, 4.0, 4.0)
            painter.setFont(tag_font)
            painter.setPen(col)
            painter.drawText(pill_rect, int(Qt.AlignmentFlag.AlignCenter), text)
            painter.restore()

    def hit_y_at(self, position: QPointF | None) -> tuple[str | None, float | None]:
        """根据画布坐标反算所在曲线 key 与对应 Y 数值（供右键「在此添加平行参考线」预填）。"""
        if position is None or not self.visible_keys():
            return None, None
        y = float(position.y())
        if self._mode == "lanes":
            for _lbl, keys, rect, _is_grp in self._lane_group_rects():
                if rect.top() <= y <= rect.bottom() and keys:
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    frac = max(0.0, min(1.0, (bot_y - y) / max(1.0, bot_y - top_y)))
                    target = self._selected_key if self._selected_key in keys else keys[0]
                    return target, lo + frac * (hi - lo)
            return None, None
        if self._mode == "unit_lanes":
            for _unit, keys, rect in self._unit_lane_rects():
                if rect.top() <= y <= rect.bottom() and keys:
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    frac = max(0.0, min(1.0, (bot_y - y) / max(1.0, bot_y - top_y)))
                    target = self._selected_key if self._selected_key in keys else keys[0]
                    return target, lo + frac * (hi - lo)
            return None, None
        rect = self._overlay_rect()
        if rect.height() > 1 and rect.top() <= y <= rect.bottom():
            vis = self.visible_keys()
            target = self._selected_key if self._selected_key in vis else vis[0]
            lo, hi = _safe_range(*self._y_range(target))
            frac = max(0.0, min(1.0, (rect.bottom() - y) / max(1.0, rect.height())))
            return target, lo + frac * (hi - lo)
        return None, None

    def _draw_unit_lane_axis(self, painter: QPainter, unit: str, keys: list[str], rect: QRectF) -> None:
        if not keys:
            return
        pal = theme_tokens.current()
        lo, hi = _safe_range(*self._y_range(keys[0]))
        top_y, bottom_y = self._lane_plot_bounds(rect)
        span_y = max(1.0, bottom_y - top_y)

        tick_font = _scaled_font(self.font(), -2.0)
        painter.setFont(tick_font)
        tick_pen = QPen(QColor(pal.plot_border), 1.0)
        text_color = QColor(pal.plot_axis_text)
        ticks, decimals = _nice_ticks(lo, hi, 4 if rect.height() >= 110 else 3)
        last_y = -1e9
        label_w = max(24.0, LANE_LEFT - 10.0)
        for value in sorted(ticks, reverse=True):
            y = bottom_y - (value - lo) / (hi - lo) * span_y
            clamped_y = max(rect.top() + LANE_HEADER_H + 8.0, min(rect.bottom() - 9.0, y))
            if clamped_y - last_y < 16.0:
                continue
            last_y = clamped_y
            painter.setPen(tick_pen)
            painter.drawLine(QPointF(rect.left() - 3.0, clamped_y),
                             QPointF(rect.left(), clamped_y))
            painter.setPen(text_color)
            painter.drawText(QRectF(2.0, clamped_y - 8.0, label_w, 16.0),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             _fmt_num(value, decimals))

    def _unit_lane_pill_layout(
        self, unit: str, keys: list[str], rect: QRectF
    ) -> tuple[QRectF, list[tuple[QRectF, str, str, str]], tuple[QRectF, str] | None]:
        """计算同单位/共轴多信号子图左上角胶囊的精确布局（绘制与鼠标点击命中检测共用）。"""
        unit_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        name_font = _scaled_font(self.font(), -1.8, weight=QFont.Weight.Medium)
        unit_fm = QFontMetrics(unit_font)
        name_fm = QFontMetrics(name_font)

        pill_h = 20.0
        cur_x = rect.left() + 8.0
        pill_y = rect.top() + 6.0
        max_x = rect.right() - 10.0

        unit_w = min(90.0, unit_fm.horizontalAdvance(unit) + 14.0)
        u_rect = QRectF(cur_x, pill_y, unit_w, pill_h)
        cur_x += unit_w + 6.0

        items: list[tuple[QRectF, str, str, str]] = []
        more_info: tuple[QRectF, str] | None = None
        for idx, key in enumerate(keys):
            remaining_w = max_x - cur_x
            if remaining_w < 54.0:
                rest = len(keys) - len(items)
                if rest > 0 and remaining_w >= 32.0:
                    more_txt = f"+{rest}"
                    mw = name_fm.horizontalAdvance(more_txt) + 10.0
                    more_info = (QRectF(cur_x, pill_y, min(remaining_w, mw), pill_h), more_txt)
                break
            meta = self._signal_meta.get(key, {})
            style = self._styles.get(key) or SeriesStyle(series_color(idx))
            name = str(meta.get("signal") or key)
            max_item_w = min(remaining_w, 160.0)
            elided = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, int(max_item_w - 24))
            item_w = min(max_item_w, name_fm.horizontalAdvance(elided) + 24.0)
            pr = QRectF(cur_x, pill_y, item_w, pill_h)
            items.append((pr, key, elided, style.color))
            cur_x += item_w + 5.0
        return u_rect, items, more_info

    def _hit_unit_pill_key(self, position: QPointF) -> str | None:
        """精确命中同单位 / 共轴组子图左上角的信号图例胶囊，避免被其它曲线的纵坐标距离抢占。"""
        y = float(position.y())
        groups: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "unit_lanes":
            groups = self._unit_lane_rects()
        elif self._mode == "lanes":
            groups = [
                (lbl, keys, rect)
                for lbl, keys, rect, is_grp in self._lane_group_rects()
                if is_grp and len(keys) >= 2
            ]
        for unit, keys, rect in groups:
            if rect.width() < 64.0 or rect.height() < 26.0 or not keys:
                continue
            if not (rect.top() <= y <= rect.top() + 30.0):
                continue
            _u_rect, items, _more = self._unit_lane_pill_layout(unit, keys, rect)
            for pr, key, _elided, _col in items:
                if pr.adjusted(-2.0, -2.0, 2.0, 2.0).contains(position):
                    return key
        return None

    def _draw_unit_lane_pills(self, painter: QPainter, unit: str, keys: list[str], rect: QRectF) -> None:
        """同单位子图左上角浮动标签：显示单位徽章 + 同组多条信号的正方形色块与简称。"""
        if rect.width() < 64.0 or rect.height() < 26.0 or not keys:
            return
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        fill = QColor(255, 255, 255, 232) if is_light else QColor(25, 29, 36, 224)
        sel_fill = QColor(pal.accent_soft_bg)
        unit_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        name_font = _scaled_font(self.font(), -1.8, weight=QFont.Weight.Medium)
        unit_fm = QFontMetrics(unit_font)

        u_rect, items, more_info = self._unit_lane_pill_layout(unit, keys, rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 单位胶囊
        painter.setPen(QPen(QColor(pal.accent_soft_border), 1.0))
        painter.setBrush(QColor(pal.accent_soft_bg))
        painter.drawRoundedRect(u_rect, 5.0, 5.0)
        painter.setFont(unit_font)
        painter.setPen(QColor(pal.accent_soft_text))
        painter.drawText(u_rect, int(Qt.AlignmentFlag.AlignCenter),
                         unit_fm.elidedText(unit, Qt.TextElideMode.ElideRight, int(u_rect.width() - 8)))

        # 信号胶囊列表
        for pr, key, elided, col_hex in items:
            is_sel = (self._selected_key == key)
            painter.setPen(QPen(QColor(pal.accent if is_sel else pal.border), 1.5 if is_sel else 1.0))
            painter.setBrush(sel_fill if is_sel else fill)
            painter.drawRoundedRect(pr, 5.0, 5.0)
            # 正方形小色块
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(col_hex))
            painter.drawRoundedRect(QRectF(pr.left() + 6.0, pr.top() + 5.5, 9.0, 9.0), 2.0, 2.0)
            painter.setFont(name_font)
            painter.setPen(QColor(pal.accent_soft_text if is_sel else pal.text_primary))
            painter.drawText(QRectF(pr.left() + 19.0, pr.top(), pr.width() - 22.0, pr.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             elided)

        if more_info is not None:
            mr, more_txt = more_info
            painter.setPen(QPen(QColor(pal.border), 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(mr, 5.0, 5.0)
            painter.setFont(name_font)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(mr, int(Qt.AlignmentFlag.AlignCenter), more_txt)
        painter.restore()

    def _draw_unit_lane_header_bg(self, painter: QPainter, rect: QRectF, *, selected: bool = False) -> None:
        """为同单位/共轴子图绘制全宽 28px 泳道内嵌仪表顶条底板。"""
        pal = theme_tokens.current()
        w = float(self.width())
        hdr = QRectF(0.0, rect.top(), w, LANE_HEADER_H)
        painter.save()
        painter.fillRect(hdr, QColor(pal.surface_header))
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.drawLine(QPointF(0.0, hdr.bottom()), QPointF(w, hdr.bottom()))
        if selected:
            painter.fillRect(QRectF(0.0, hdr.top(), 4.0, hdr.height()), QColor(pal.accent))
        painter.restore()

    def _draw_lane_pill(self, painter: QPainter, key: str, rect: QRectF, *,
                        selected: bool = False) -> None:
        """v1.0 全宽 28px 泳道内嵌仪表顶条：色条 + 名称/来源/单位 + 实时读数/统计 + [S][👁][···]。"""
        if rect.height() < LANE_HEADER_H + 4.0:
            return
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        meta = self._signal_meta.get(key, {})
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        name = str(meta.get("signal") or key)
        is_calc = key.startswith("calc/")
        ch = meta.get("channel")
        msg = str(meta.get("message") or "")
        src_text = i18n.tr("计算信号") if is_calc else (f"Ch{ch} · {msg}" if ch and msg else msg)
        unit = self.effective_unit(key)
        flt = self._outlier_filters.get(key)
        flt_tag = ""
        if flt:
            rm = int(flt.get("removed") or 0)
            flt_tag = i18n.tr(f"滤-{rm}") if rm > 0 else i18n.tr("已过滤")

        w = float(self.width())
        hdr = QRectF(0.0, rect.top(), w, LANE_HEADER_H)

        name_font = _scaled_font(self.font(), -1.2, weight=QFont.Weight.DemiBold)
        sub_font = _scaled_font(self.font(), -2.0)
        mono_font = QFont("SF Mono" if sys.platform == "darwin" else "Consolas")
        mono_font.setPointSizeF(max(9.0, self.font().pointSizeF() - 1.8))
        name_fm = QFontMetrics(name_font)
        sub_fm = QFontMetrics(sub_font)
        mono_fm = QFontMetrics(mono_font)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 顶条全宽底板与底部分隔线
        painter.fillRect(hdr, QColor(pal.surface_header))
        if selected:
            sel_tint = QColor(pal.accent)
            sel_tint.setAlpha(14 if is_light else 22)
            painter.fillRect(hdr, sel_tint)
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.drawLine(QPointF(0.0, hdr.bottom()), QPointF(w, hdr.bottom()))

        # 左侧 4px 全高色条（可点击改色）
        color_rect = QRectF(0.0, hdr.top(), 14.0, hdr.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.color))
        painter.drawRect(QRectF(0.0, hdr.top(), 4.5, hdr.height()))
        self._lane_action_rects.append(("color", key, color_rect))

        # 右端微按钮区：[S] [👁] [···]
        btn_y = hdr.top() + (LANE_HEADER_H - 20.0) * 0.5
        more_rect = QRectF(w - 30.0, btn_y, 22.0, 20.0)
        eye_rect = QRectF(w - 56.0, btn_y, 22.0, 20.0)
        solo_rect = QRectF(w - 82.0, btn_y, 22.0, 20.0)
        self._lane_action_rects.append(("style", key, more_rect))
        self._lane_action_rects.append(("hide", key, eye_rect))
        self._lane_action_rects.append(("solo", key, solo_rect))

        # 绘制 [S] 独奏
        is_solo = (len(self.visible_keys()) == 1 and len(self._keys) > 1 and self._visible.get(key, True))
        painter.setPen(QPen(QColor(pal.accent if is_solo else pal.border_hover), 1.0))
        painter.setBrush(QColor(pal.accent_soft_bg if is_solo else pal.control))
        painter.drawRoundedRect(solo_rect, 4.0, 4.0)
        s_font = _scaled_font(self.font(), -2.2, weight=QFont.Weight.Bold)
        painter.setFont(s_font)
        painter.setPen(QColor(pal.accent_soft_text if is_solo else pal.text_secondary))
        painter.drawText(solo_rect, int(Qt.AlignmentFlag.AlignCenter), "S")

        # 绘制 [👁] 隐藏按钮
        eye_pm = ui_icons.pixmap("eye", size=13, color=pal.icon_normal)
        painter.drawPixmap(
            QPointF(eye_rect.center().x() - 6.5, eye_rect.center().y() - 6.5),
            eye_pm,
        )

        # 绘制 [···] 曲线调参按钮
        more_pm = ui_icons.pixmap("more", size=13, color=pal.icon_normal)
        painter.drawPixmap(
            QPointF(more_rect.center().x() - 6.5, more_rect.center().y() - 6.5),
            more_pm,
        )

        # 实时读数 / 统计区（紧靠微按钮左侧，等宽数字）
        right_edge = solo_rect.left() - 10.0
        cache = self._cache.get(key)
        ls = style.line_style
        lo, hi = self._y_range(key)
        dec = self.effective_decimals(key)
        readout_segments: list[tuple[str, str]] = []
        if self._ab_enabled and (self._cursor_a is not None or self._cursor_b is not None):
            va = self._sample_at_time(cache, self._cursor_a, line_style=ls) if self._cursor_a is not None else None
            vb = self._sample_at_time(cache, self._cursor_b, line_style=ls) if self._cursor_b is not None else None
            if va is not None:
                readout_segments.append((f"A {_fmt_readout(va, lo, hi, decimals=dec)}", pal.text_primary))
            if vb is not None:
                readout_segments.append((f"B {_fmt_readout(vb, lo, hi, decimals=dec)}", pal.text_primary))
            if va is not None and vb is not None:
                dv = vb - va
                sign = "+" if dv > 0 else ""
                dcol = pal.success if dv >= 0 else pal.warning
                readout_segments.append((f"Δ {sign}{_fmt_readout(dv, lo, hi, decimals=dec)}", dcol))
        elif self._single_cursor_enabled and self._cursor_c is not None:
            vc = self._sample_at_time(cache, self._cursor_c, line_style=ls)
            if vc is not None:
                readout_segments.append((f"C {_fmt_readout(vc, lo, hi, decimals=dec)}", pal.text_primary))
        elif self._hover_t is not None:
            vh = self._sample_at_time(cache, self._hover_t, line_style=ls)
            if vh is not None:
                readout_segments.append((f"{_fmt_readout(vh, lo, hi, decimals=dec)}", pal.text_primary))

        # 轻量统计 min · avg · max（空间充足时显示在读数左侧）
        st = self._stats.get(key) or {}
        stats_str = ""
        if not st.get("pending") and int(st.get("count") or 0) > 0:
            s_min, s_max = st.get("vmin"), st.get("vmax")
            s_mean = st.get("vmean")
            if _finite(s_min) and _finite(s_max):
                if _finite(s_mean):
                    stats_str = (
                        f"min {_fmt_readout(float(s_min), lo, hi, decimals=dec)}"
                        f" · avg {_fmt_readout(float(s_mean), lo, hi, decimals=dec)}"
                        f" · max {_fmt_readout(float(s_max), lo, hi, decimals=dec)}"
                    )
                else:
                    stats_str = (
                        f"min {_fmt_readout(float(s_min), lo, hi, decimals=dec)}"
                        f" · max {_fmt_readout(float(s_max), lo, hi, decimals=dec)}"
                    )

        painter.setFont(mono_font)
        cur_rx = right_edge
        if readout_segments and w > 480.0:
            for seg_txt, seg_col in reversed(readout_segments):
                sw = float(mono_fm.horizontalAdvance(seg_txt)) + 4.0
                if cur_rx - sw < 220.0:
                    break
                painter.setPen(QColor(seg_col))
                painter.drawText(
                    QRectF(cur_rx - sw, hdr.top(), sw, LANE_HEADER_H),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    seg_txt,
                )
                cur_rx -= sw + 10.0
            if stats_str and cur_rx > 360.0:
                painter.setPen(QPen(QColor(pal.border_hover), 1.0))
                painter.drawLine(QPointF(cur_rx, hdr.top() + 7.0), QPointF(cur_rx, hdr.bottom() - 7.0))
                cur_rx -= 10.0
        if stats_str and cur_rx > 320.0:
            sw = float(mono_fm.horizontalAdvance(stats_str)) + 4.0
            if cur_rx - sw >= 240.0:
                painter.setPen(QColor(pal.text_muted))
                painter.drawText(
                    QRectF(cur_rx - sw, hdr.top(), sw, LANE_HEADER_H),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    stats_str,
                )
                cur_rx -= sw + 12.0

        # 左侧名称 / 来源 / 单位标签
        cur_x = 12.0
        left_limit = max(140.0, cur_rx - 8.0)
        if is_calc:
            f_rect = QRectF(cur_x, hdr.top() + 6.0, 18.0, 16.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(f_rect, 4.0, 4.0)
            f_font = QFont(self.font())
            f_font.setItalic(True)
            f_font.setBold(True)
            f_font.setPointSizeF(max(9.0, self.font().pointSizeF() - 1.5))
            painter.setFont(f_font)
            painter.setPen(QColor(pal.accent_soft_text))
            painter.drawText(f_rect, int(Qt.AlignmentFlag.AlignCenter), "ƒ")
            cur_x += 23.0

        unit_w = (sub_fm.horizontalAdvance(unit) + 12.0) if unit else 0.0
        flt_w = (sub_fm.horizontalAdvance(flt_tag) + 10.0) if flt_tag else 0.0
        avail_name = max(48, int(left_limit - cur_x - unit_w - flt_w - 10.0))
        elided_name = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, avail_name)
        name_w = float(name_fm.horizontalAdvance(elided_name))
        painter.setFont(name_font)
        painter.setPen(QColor(pal.text_primary))
        painter.drawText(
            QRectF(cur_x, hdr.top(), name_w + 4.0, LANE_HEADER_H),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_name,
        )
        cur_x += name_w + 8.0

        if src_text and cur_x + 48.0 < left_limit - unit_w - flt_w:
            avail_src = max(36, int(left_limit - cur_x - unit_w - flt_w - 10.0))
            elided_src = sub_fm.elidedText(src_text, Qt.TextElideMode.ElideRight, avail_src)
            src_w = float(sub_fm.horizontalAdvance(elided_src))
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(
                QRectF(cur_x, hdr.top(), src_w + 2.0, LANE_HEADER_H),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                elided_src,
            )
            cur_x += src_w + 8.0

        if unit and cur_x + unit_w <= left_limit:
            u_rect = QRectF(cur_x, hdr.top() + 5.5, unit_w, 17.0)
            painter.setPen(QPen(QColor(pal.border), 0.9))
            painter.setBrush(QColor(pal.control))
            painter.drawRoundedRect(u_rect, 4.0, 4.0)
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.text_secondary))
            painter.drawText(u_rect, int(Qt.AlignmentFlag.AlignCenter), unit)
            cur_x += unit_w + 6.0

        if flt_tag and cur_x + flt_w <= left_limit:
            fl_rect = QRectF(cur_x, hdr.top() + 5.5, flt_w, 17.0)
            painter.setPen(QPen(QColor(pal.accent_soft_border), 0.9))
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(fl_rect, 4.0, 4.0)
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.accent_soft_text))
            painter.drawText(fl_rect, int(Qt.AlignmentFlag.AlignCenter), flt_tag)

        painter.restore()

    def _draw_center_message(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(theme_tokens.current().plot_axis_text))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def _view_is_cross_day(self) -> bool:
        """当前视图在绝对时间口径下是否跨越了自然日（00:00 边界）。"""
        if self._time_format != "absolute" or not self._t_min_str:
            return False
        dt0 = _abs_datetime(self._view[0], self._t_min_str)
        dt1 = _abs_datetime(self._view[1], self._t_min_str)
        return bool(dt0 is not None and dt1 is not None and dt0.date() != dt1.date())

    def _draw_time_grid(self, painter: QPainter, rect: QRectF) -> None:
        pal = theme_tokens.current()
        pen = QPen(QColor(pal.plot_grid))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        for tick in range(1, TICK_COUNT):
            fraction = tick / TICK_COUNT
            x = rect.left() + fraction * rect.width()
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

        # CANalyzer 风格：绝对时间跨天时在 00:00:00 边界绘制醒目的柔和跨日分割线
        if self._time_format == "absolute" and self._t_min_str and rect.width() > 40:
            t0, t1 = self._view
            span = t1 - t0
            if span > 1e-9:
                dt0 = _abs_datetime(t0, self._t_min_str)
                dt1 = _abs_datetime(t1, self._t_min_str)
                if dt0 is not None and dt1 is not None:
                    day_span = (dt1.date() - dt0.date()).days
                    if 1 <= day_span <= 31:
                        day_pen = QPen(QColor(pal.accent), 1.0)
                        day_pen.setStyle(Qt.PenStyle.DashLine)
                        c = day_pen.color()
                        c.setAlpha(115 if pal.mode == theme_tokens.DARK_MODE else 135)
                        day_pen.setColor(c)
                        painter.save()
                        painter.setPen(day_pen)
                        cur_mid = datetime(dt0.year, dt0.month, dt0.day) + timedelta(days=1)
                        while cur_mid <= dt1:
                            t_mid = t0 + (cur_mid - dt0).total_seconds()
                            frac = (t_mid - t0) / span
                            if 0.0 <= frac <= 1.0:
                                x = rect.left() + frac * rect.width()
                                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                            cur_mid += timedelta(days=1)
                        painter.restore()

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
        lo, hi = _safe_range(*self._y_range(key))
        top_y, bottom_y = self._lane_plot_bounds(rect)
        span_y = max(1.0, bottom_y - top_y)

        tick_font = _scaled_font(self.font(), -2.0)
        painter.setFont(tick_font)
        tick_pen = QPen(QColor(pal.plot_border), 1.0)
        text_color = QColor(pal.plot_axis_text)
        ticks, decimals = _nice_ticks(lo, hi, 3)
        last_y = -1e9
        label_w = max(24.0, LANE_LEFT - 10.0)
        for value in sorted(ticks, reverse=True):
            y = bottom_y - (value - lo) / (hi - lo) * span_y
            clamped_y = max(rect.top() + LANE_HEADER_H + 8.0, min(rect.bottom() - 9.0, y))
            if clamped_y - last_y < 16.0:
                continue
            last_y = clamped_y
            painter.setPen(tick_pen)
            painter.drawLine(QPointF(rect.left() - 3.0, clamped_y),
                             QPointF(rect.left(), clamped_y))
            painter.setPen(text_color)
            painter.drawText(QRectF(2.0, clamped_y - 8.0, label_w, 16.0),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             _fmt_num(value, decimals))

    def _draw_time_axis(self, painter: QPainter, rect: QRectF, *, at_top: bool) -> None:
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        bold_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        bold_metrics = QFontMetrics(bold_font)
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        ticks, decimals = _nice_ticks(t0, t1, TICK_COUNT + 1)
        y = (rect.top() - 22.0) if at_top else (rect.bottom() + 6.0)

        is_abs = (self._time_format == "absolute" and bool(self._t_min_str))
        dt0 = _abs_datetime(t0, self._t_min_str) if is_abs else None
        dt1 = _abs_datetime(t1, self._t_min_str) if is_abs else None
        day_span = (dt1.date() - dt0.date()).days if (dt0 is not None and dt1 is not None) else 0
        cross_day = bool(dt0 is not None and dt1 is not None and day_span != 0)

        # CANalyzer 风格：绝对时间在时间轴左侧角标显示当前日期 / 跨天范围徽章
        if dt0 is not None and rect.left() >= 48.0:
            badge_font = _scaled_font(self.font(), -2.5, weight=QFont.Weight.DemiBold)
            badge_fm = QFontMetrics(badge_font)
            avail_left = max(46.0, rect.left() - 6.0)
            if cross_day:
                badge_text = (
                    f"{dt0.strftime('%m-%d')} +{day_span}天"
                    if avail_left < 116.0
                    else f"{dt0.strftime('%Y-%m-%d')} (+{day_span}天)"
                )
            else:
                badge_text = (
                    dt0.strftime("%Y-%m-%d")
                    if badge_fm.horizontalAdvance(dt0.strftime("%Y-%m-%d")) <= avail_left - 6
                    else dt0.strftime("%m-%d")
                )
            bw = min(avail_left, float(badge_fm.horizontalAdvance(badge_text) + 8))
            bx = max(2.0, rect.left() - bw - 4.0)
            badge_rect = QRectF(bx, y - 1.0, bw, 18.0)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor(pal.accent_soft_border if cross_day else pal.border), 0.9))
            painter.setBrush(QColor(pal.accent_soft_bg if cross_day else pal.surface_header))
            painter.drawRoundedRect(badge_rect, 4.0, 4.0)
            painter.setFont(badge_font)
            painter.setPen(QColor(pal.accent_soft_text if cross_day else pal.text_secondary))
            painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter),
                             badge_fm.elidedText(badge_text, Qt.TextElideMode.ElideRight, int(bw - 4)))
            painter.restore()

        tick_decimals = 0 if (is_abs and span >= 120.0) else decimals
        last_right = -1e9
        prev_date = None
        for t in ticks:
            fraction = (t - t0) / span
            if fraction < -0.02 or fraction > 1.02:
                continue
            dt_t = _abs_datetime(t, self._t_min_str) if is_abs else None
            date_changed = bool(dt_t is not None and prev_date is not None and dt_t.date() != prev_date)
            show_date = bool(cross_day and (prev_date is None or date_changed or span >= 86400.0))
            label = format_tick_time(
                t, self._time_format, self._t_min_str,
                decimals=tick_decimals, raw_min=self._raw_min,
                include_date=show_date,
            )
            use_highlight = bool(cross_day and (date_changed or (prev_date is None and show_date)))
            fm = bold_metrics if use_highlight else metrics
            x = rect.left() + max(0.0, min(1.0, fraction)) * rect.width()
            width = fm.horizontalAdvance(label) + 10
            left = min(max(rect.left(), x - width / 2.0), rect.right() - width)
            if left < last_right + 4.0:
                continue
            last_right = left + width
            painter.setFont(bold_font if use_highlight else font)
            painter.setPen(QColor(pal.accent if use_highlight else pal.plot_axis_text))
            painter.drawText(QRectF(left, y, width, 16),
                             int(Qt.AlignmentFlag.AlignCenter), label)
            if dt_t is not None:
                prev_date = dt_t.date()

    def _draw_series(self, painter: QPainter, key: str) -> None:
        entry = self._ensure_geometry(key)
        if entry is None:
            return
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        color = QColor(style.color)
        highlighted = bool(self._highlight_key and self._highlight_key == key)
        selected = bool(self._selected_key and self._selected_key == key)
        emphasized = highlighted or selected
        dimmed = bool(self._highlight_key and self._highlight_key != key and self._mode != "lanes")
        if dimmed:
            color.setAlpha(78)
        base_width = max(0.5, float(getattr(style, "line_width", 1.5) or 1.5))
        pen = QPen(color)
        pen.setWidthF(base_width + 0.7 if emphasized else base_width)
        pen.setStyle(_qt_pen_style(getattr(style, "pen_style", "solid")))
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        active_style = entry.get("style", style.line_style)
        if active_style == "scatter":
            pts: QPolygonF = entry["scatter"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            r = max(2.0, base_width + 0.5) + (0.6 if emphasized else 0.0)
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
        show_mean = self._show_mean if style.show_mean is None else bool(style.show_mean)
        if show_mean and active_style != "scatter" and not entry["mean"].isEmpty():
            mean_color = QColor(color)
            mean_color.setAlpha(42 if dimmed else MEAN_ALPHA)
            mean_pen = QPen(mean_color)
            mean_pen.setWidthF(max(0.9, base_width * 0.72))
            mean_pen.setCosmetic(True)
            painter.setPen(mean_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(entry["mean"])

    def _cursor_handle_top(self, rect: QRectF) -> float:
        """游标顶部抓手 Y 坐标：堆叠模式紧贴吸顶时间轴下方，叠加模式紧贴绘图区顶边。"""
        if self._is_stacked_mode():
            return max(rect.top() + 2.0, self._last_sticky_top + PLOT_TOP + 2.0)
        return rect.top() + 2.0

    def _draw_cursor_intersections(self, painter: QPainter, x: float, t_val: float,
                                   cursor_color: QColor) -> None:
        """在可见曲线上绘制游标交点圆点，拖动游尺时即时对准各曲线采样值。"""
        pal = theme_tokens.current()
        stroke_bg = QColor(pal.plot_bg)
        for key in self.visible_keys():
            rect = self._rect_for_key(key)
            if rect is None or rect.width() <= 2 or rect.height() <= 2:
                continue
            cache = self._cache.get(key)
            if cache is None:
                continue
            style = self.style(key)
            val = self._sample_at_time(cache, t_val, line_style=style.line_style)
            if val is None or not math.isfinite(val):
                continue
            lo, hi = _safe_range(*self._y_range(key))
            if self._is_stacked_mode():
                top_y, bot_y = self._lane_plot_bounds(rect)
            else:
                top_y, bot_y = rect.top(), rect.bottom()
            span_y = max(1e-12, bot_y - top_y)
            py = bot_y - (val - lo) / (hi - lo) * span_y
            if not (rect.top() - 2.0 <= py <= rect.bottom() + 2.0):
                continue
            painter.setPen(QPen(stroke_bg, 1.6))
            painter.setBrush(QColor(style.color))
            painter.drawEllipse(QPointF(x, py), 3.8, 3.8)

    def _draw_cursors(self, painter: QPainter, rect: QRectF) -> None:
        """绘制单游尺 C 与 A/B 双游标（纯拖拽抓手 + 区间着色 + 曲线交点）。"""
        if rect.width() <= 1:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        time_font = _scaled_font(self.font(), -2.5)
        time_fm = QFontMetrics(time_font)
        handle_y = self._cursor_handle_top(rect)
        cross_day = self._view_is_cross_day()
        decimals = max(2, min(6, -int(math.floor(math.log10(span))) + 2)) if span > 0 else 3
        if self._time_format == "absolute" and span >= 120.0:
            decimals = min(decimals, 1)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 当 A/B 双游标同时就位时，在区间内叠一层极轻的半透明高亮带
        if self._cursor_a is not None and self._cursor_b is not None:
            xa = rect.left() + (self._cursor_a - self._view[0]) / span * rect.width()
            xb = rect.left() + (self._cursor_b - self._view[0]) / span * rect.width()
            x_lo = max(rect.left(), min(xa, xb))
            x_hi = min(rect.right(), max(xa, xb))
            if x_hi > x_lo:
                band = QColor(pal.accent)
                band.setAlpha(18 if pal.mode == theme_tokens.DARK_MODE else 14)
                painter.fillRect(QRectF(x_lo, rect.top(), x_hi - x_lo, rect.height()), band)

        single_col = "#22D3EE" if pal.mode == theme_tokens.DARK_MODE else "#0891B2"
        cursor_specs = (
            ("A", self._cursor_a, pal.accent),
            ("B", self._cursor_b, pal.warning),
            ("C", self._cursor_c, single_col),
        )
        for tag, t_val, col_hex in cursor_specs:
            if t_val is None:
                continue
            x = rect.left() + (t_val - self._view[0]) / span * rect.width()
            if not (rect.left() - 1 <= x <= rect.right() + 1):
                continue
            active = (self._dragging_cursor == tag or self._hovered_cursor == tag)
            c = QColor(col_hex)
            pen = QPen(c, 2.2 if active else 1.5)
            pen.setStyle(Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

            # 曲线交点圆点
            self._draw_cursor_intersections(painter, x, t_val, c)

            # 顶部可拖拽抓手胶囊
            badge_w = 22.0 if active else 20.0
            badge_h = 18.0
            bx = max(rect.left() + 1.0, min(rect.right() - badge_w - 1.0, x - badge_w * 0.5))
            badge = QRectF(bx, handle_y, badge_w, badge_h)
            if active:
                painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(c)
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), tag)

            # 正在拖拽该游标时，紧邻抓手显示实时 X 时间角标
            if self._dragging_cursor == tag:
                t_text = format_tick_time(
                    t_val, self._time_format, self._t_min_str,
                    decimals=decimals, raw_min=self._raw_min,
                    include_date=cross_day,
                )
                tw = time_fm.horizontalAdvance(t_text) + 10.0
                tx = badge.right() + 4.0
                if tx + tw > rect.right() - 2.0:
                    tx = max(rect.left() + 2.0, badge.left() - tw - 4.0)
                t_rect = QRectF(tx, handle_y, tw, badge_h)
                bg = QColor(pal.surface)
                bg.setAlpha(238)
                painter.setPen(QPen(c, 1.0))
                painter.setBrush(bg)
                painter.drawRoundedRect(t_rect, 4.0, 4.0)
                painter.setFont(time_font)
                painter.setPen(QColor(pal.text_primary))
                painter.drawText(t_rect, int(Qt.AlignmentFlag.AlignCenter), t_text)
        painter.restore()

    def _draw_ab_cursors(self, painter: QPainter, rect: QRectF) -> None:
        """兼容旧调用名。"""
        self._draw_cursors(painter, rect)

    def _draw_hover_hud(self, painter: QPainter, rect: QRectF) -> None:
        """十字线时间角标：堆叠模式贴靠顶部粘性时间轴，叠加模式贴靠绘图区底部。"""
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
                                decimals=decimals, raw_min=self._raw_min,
                                include_date=self._view_is_cross_day())
        tw = metrics.horizontalAdvance(text) + 12
        th = 18
        bx = min(max(rect.left() + 4.0, x - tw / 2.0), rect.right() - tw - 4.0)
        if not self._is_stacked_mode():
            by = rect.bottom() - th - 4.0
        else:
            by = self._last_sticky_top + max(3.0, (PLOT_TOP - th) * 0.5)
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

    def _selection_is_x_only(self, box: QRectF) -> bool:
        """纵向不足 16px，或堆叠模式下跨越多条车道时，仅缩放时间轴（避免误截断各车道 Y 轴导致曲线消失）。"""
        if box.height() < 16.0:
            return True
        if self._mode == "lanes":
            hit_lanes = sum(
                1 for _key, lane in self._lane_rects()
                if min(lane.bottom(), box.bottom()) - max(lane.top(), box.top()) >= 4.0
            )
            if hit_lanes >= 2:
                return True
        elif self._mode == "unit_lanes":
            hit_lanes = sum(
                1 for _u, _keys, lane in self._unit_lane_rects()
                if min(lane.bottom(), box.bottom()) - max(lane.top(), box.top()) >= 4.0
            )
            if hit_lanes >= 2:
                return True
        return False

    def _draw_selection(self, painter: QPainter) -> None:
        """B：虚线框 + 半透明填充；纵向不足 16px 或跨车道时自动切换为水平仅缩放时间轴。"""
        box = self._selection_rect()
        if box.width() < 1:
            return
        plot = self._time_rect()
        x_only = self._selection_is_x_only(box)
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
                             i18n.tr("仅缩放时间轴"))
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

    @classmethod
    def _sample_at_time(cls, cache: SeriesCache | None, t: float, *,
                        line_style: str = "line") -> float | None:
        """按时间取读数：优先命中窗口内桶；窗口内无样本时用左右边界锚点插值/保持。"""
        if cache is None:
            return None
        if cache.times:
            val = cls._bucket_sample(cache, cls._nearest_index(cache.times, t))
            if val is not None:
                return val
        la, ra = cache.left_anchor, cache.right_anchor
        if line_style == "step":
            if la is not None and math.isfinite(la[1]):
                return float(la[1])
            return None
        if la is not None and ra is not None and ra[0] > la[0]:
            v = la[1] + (ra[1] - la[1]) * ((t - la[0]) / (ra[0] - la[0]))
            return float(v) if math.isfinite(v) else None
        if la is not None and math.isfinite(la[1]):
            return float(la[1])
        if ra is not None and math.isfinite(ra[1]):
            return float(ra[1])
        return None

    def _readout_text(self) -> str:
        """E：``t = …`` + 各可见信号实时数值；若激活单游尺 C 或 A/B 双游标则展示游标读数。"""
        parts: list[str] = []
        if self._cursor_a is not None and self._cursor_b is not None:
            dt = self._cursor_b - self._cursor_a
            abs_dt = abs(dt)
            dt_str = _format_delta_time(dt)
            freq_str = f" ({1.0 / abs_dt:.2f} Hz)" if abs_dt > 1e-9 else ""
            parts.append(f"Δt(A→B) = {dt_str}{freq_str}")
            for label, key in self._readout_groups()[:4]:
                cache = self._cache.get(key)
                if cache is None:
                    continue
                ls = self.style(key).line_style
                va = self._sample_at_time(cache, self._cursor_a, line_style=ls)
                vb = self._sample_at_time(cache, self._cursor_b, line_style=ls)
                if va is not None and vb is not None:
                    lo, hi = self._y_range(key)
                    parts.append(f"Δ{label} = {_fmt_readout(vb - va, lo, hi, decimals=self.effective_decimals(key))}")
            return "   ".join(parts)
        ref_t = self._cursor_c if (self._single_cursor_enabled and self._cursor_c is not None) else self._readout_t
        if ref_t is None or not self._keys:
            if self._ab_enabled:
                return "A/B 游标模式：直接拖动图中 A / B 竖线调整测量区间（Esc 清除）"
            if self._single_cursor_enabled:
                return "单游尺模式：直接拖动图中 C 竖线查看 X/Y 读数"
            return ""
        span = max(1e-12, self._view[1] - self._view[0])
        decimals = max(3, min(6, -int(math.floor(math.log10(span))) + 2))
        prefix = "C" if (self._single_cursor_enabled and self._cursor_c is not None) else "t"
        parts.append(
            f"{prefix} = {format_tick_time(ref_t, self._time_format, self._t_min_str, decimals=decimals, raw_min=self._raw_min, include_date=self._view_is_cross_day())}"
        )
        groups = self._readout_groups()
        shown = 0
        for label, key in groups:
            cache = self._cache.get(key)
            if cache is None:
                continue
            value = self._sample_at_time(cache, ref_t, line_style=self.style(key).line_style)
            if value is None:
                continue
            lo, hi = self._y_range(key)
            parts.append(f"{label} = {_fmt_readout(value, lo, hi, decimals=self.effective_decimals(key))}")
            shown += 1
            if shown >= 10:
                remaining = len(groups) - shown
                if remaining > 0:
                    parts.append(f"… +{remaining}")
                break
        return "   ".join(parts)

    def _cursor_data_payload(self) -> dict:
        """构造结构化游标读数负载（含单游尺 C、A/B 双游标与全部可见信号，不访问内核）。"""
        cc = self._cursor_c
        ca = self._cursor_a
        cb = self._cursor_b
        dt: float | None = None
        freq_hz: float | None = None
        if ca is not None and cb is not None:
            dt = float(cb - ca)
            if abs(dt) > 1e-12:
                freq_hz = 1.0 / abs(dt)
        hover_t = self._readout_t
        rows: list[dict] = []
        for key in self.visible_keys():
            meta = self._signal_meta.get(key, {})
            style = self.style(key)
            cache = self._cache.get(key)
            hover_val: float | None = None
            val_c: float | None = None
            val_a: float | None = None
            val_b: float | None = None
            delta: float | None = None
            if cache is not None:
                ls = style.line_style
                if hover_t is not None:
                    hover_val = self._sample_at_time(cache, hover_t, line_style=ls)
                if cc is not None:
                    val_c = self._sample_at_time(cache, cc, line_style=ls)
                if ca is not None:
                    val_a = self._sample_at_time(cache, ca, line_style=ls)
                if cb is not None:
                    val_b = self._sample_at_time(cache, cb, line_style=ls)
                if val_a is not None and val_b is not None:
                    delta = float(val_b - val_a)
            rows.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.effective_unit(key),
                "decimals": self.effective_decimals(key),
                "color": style.color,
                "hover_val": hover_val,
                "val_c": val_c,
                "val_a": val_a,
                "val_b": val_b,
                "delta": delta,
            })
        return {
            "single_enabled": bool(self._single_cursor_enabled),
            "cursor_c": cc,
            "ab_enabled": bool(self._ab_enabled),
            "cursor_a": ca,
            "cursor_b": cb,
            "dt": dt,
            "freq_hz": freq_hz,
            "hover_t": hover_t,
            "time_format": self._time_format,
            "t_min_str": self._t_min_str or "",
            "raw_min": float(self._raw_min),
            "cross_day": self._view_is_cross_day(),
            "rows": rows,
        }

    def _publish_readout(self) -> None:
        try:
            self.readout_changed.emit(self._readout_text())
            self.cursor_data_changed.emit(self._cursor_data_payload())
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
        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            # Alt + 滚轮交给外层 PlotScrollArea 纵向滚动多车道。
            event.ignore()
            return
        delta = event.angleDelta()
        dx, dy = delta.x(), delta.y()
        if dx == 0 and dy == 0:
            pdelta = event.pixelDelta()
            dx, dy = pdelta.x(), pdelta.y()
        if abs(dx) > abs(dy) and dx != 0:
            # 触控板双指横向滑动：平滑平移时间轴
            self.pan_pixels(dx * 0.65, fetch=True, coarse=True)
            event.accept()
            return
        if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and dy != 0:
            # Shift + 滚轮：横向平移时间轴
            self.pan_pixels(dy * 0.65, fetch=True, coarse=True)
            event.accept()
            return
        self.wheel_at(event.position(), dy)
        event.accept()

    def wheel_at(self, position: QPointF, delta: int) -> None:
        """A：X 轴带只缩 X；Y 轴带只缩该轴的 Y；其他区域保持整体缩放。"""
        if not delta:
            return
        # 标准鼠标滚轮一格 ±120 → 0.8 / 1.25；高精度触控板小步长按比例平滑缩放。
        steps = max(0.15, min(2.0, abs(float(delta)) / 120.0))
        factor = (0.8 ** steps) if delta > 0 else (1.25 ** steps)
        if self._time_axis_band().contains(position):
            self.zoom_at(factor, position.x(), fetch=True, coarse=True)
            return
        for _axis_id, keys, band in self._y_axis_bands():
            if not keys or band.width() <= 1 or band.height() <= 1:
                continue
            if not band.contains(position):
                continue
            if self._is_stacked_mode():
                top_b, bot_b = self._lane_plot_bounds(band)
                span_b = max(1.0, bot_b - top_b)
                fraction = (bot_b - position.y()) / span_b
            else:
                # fraction：底边 = 0（lo），顶边 = 1（hi），与锚点公式一致。
                fraction = (band.bottom() - position.y()) / band.height()
            self._zoom_y_axis(keys, factor, fraction)
            return
        self.zoom_at(factor, position.x(), fetch=True, coarse=True)

    def _hit_lane_key(self, position: QPointF) -> str | None:
        """命中检测：优先精确命中信号图例胶囊，再按曲线纵坐标距离匹配。"""
        pill_key = self._hit_unit_pill_key(position)
        if pill_key is not None:
            return pill_key
        y = position.y()
        if self._mode == "lanes":
            rect_t = self._time_rect()
            span = max(1e-12, self._view[1] - self._view[0])
            t_click = (
                self._view[0]
                + max(0.0, min(1.0, (position.x() - rect_t.left()) / max(1.0, rect_t.width()))) * span
            )
            for _lbl, keys, rect, _is_grp in self._lane_group_rects():
                if rect.top() <= y <= rect.bottom():
                    if len(keys) <= 1:
                        return keys[0] if keys else None
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    span_y = max(1.0, bot_y - top_y)
                    best_key = keys[0]
                    best_dist = float("inf")
                    for k in keys:
                        cache = self._cache.get(k)
                        if cache is None:
                            continue
                        val = self._sample_at_time(cache, t_click, line_style=self.style(k).line_style)
                        if val is None or not math.isfinite(val):
                            continue
                        py = bot_y - (val - lo) / max(1e-12, hi - lo) * span_y
                        dist = abs(py - y)
                        if dist < best_dist:
                            best_dist = dist
                            best_key = k
                    return best_key
            return None
        if self._mode == "unit_lanes":
            rect_t = self._time_rect()
            span = max(1e-12, self._view[1] - self._view[0])
            t_click = (
                self._view[0]
                + max(0.0, min(1.0, (position.x() - rect_t.left()) / max(1.0, rect_t.width()))) * span
            )
            for _unit, keys, rect in self._unit_lane_rects():
                if rect.top() <= y <= rect.bottom():
                    if len(keys) <= 1:
                        return keys[0] if keys else None
                    # 选取纵坐标最接近点击位置的曲线
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    span_y = max(1.0, bot_y - top_y)
                    best_key = keys[0]
                    best_dist = float("inf")
                    for k in keys:
                        val = self._sample_at_time(self._cache.get(k), t_click,
                                                   line_style=self.style(k).line_style)
                        if val is None:
                            continue
                        py = bot_y - (val - lo) / (hi - lo) * span_y
                        dist = abs(py - y)
                        if dist < best_dist:
                            best_dist = dist
                            best_key = k
                    return best_key
            return None
        return None

    def _hit_test_cursor(self, pos: QPointF) -> str | None:
        """游标拖拽命中检测：命中 C / A / B 竖线（±9px）或顶部抓手（±16px）。"""
        rect = self._time_rect()
        if rect.width() <= 1:
            return None
        span = max(1e-12, self._view[1] - self._view[0])
        handle_y = self._cursor_handle_top(rect)
        in_handle_y = (handle_y - 6.0 <= pos.y() <= handle_y + 24.0)
        in_line_y = (rect.top() - 4.0 <= pos.y() <= rect.bottom() + 4.0)
        if not (in_handle_y or in_line_y):
            return None
        best_tag: str | None = None
        best_dx = float("inf")
        for tag, t_val in (("C", self._cursor_c), ("A", self._cursor_a), ("B", self._cursor_b)):
            if t_val is None:
                continue
            cx = rect.left() + (t_val - self._view[0]) / span * rect.width()
            if not (rect.left() - 12.0 <= cx <= rect.right() + 12.0):
                continue
            dx = abs(pos.x() - cx)
            tol = 16.0 if in_handle_y else 9.0
            if dx <= tol and dx < best_dx:
                best_dx = dx
                best_tag = tag
        return best_tag

    def _hit_lane_action(self, position: QPointF) -> tuple[str, str, QRectF] | None:
        """命中泳道内嵌顶条上的快捷按钮（改色 / 独奏 / 隐藏 / 曲线调参）。"""
        for action, key, rect in self._lane_action_rects:
            if rect.adjusted(-2.0, -2.0, 2.0, 2.0).contains(position):
                return (action, key, rect)
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if (event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            hit_act = self._hit_lane_action(position)
            if hit_act is not None:
                action, key, rect = hit_act
                self.set_selected_key(key)
                self.series_clicked.emit(key)
                if action == "solo":
                    self.lane_solo_requested.emit(key)
                elif action == "hide":
                    self.lane_hide_requested.emit(key)
                elif action == "color":
                    self.lane_color_requested.emit(key)
                elif action == "style":
                    gpos = self.mapToGlobal(QPoint(int(rect.right()), int(rect.bottom() + 4)))
                    self.lane_style_requested.emit(key, gpos)
                event.accept()
                return
            hit_cursor = self._hit_test_cursor(position)
            if hit_cursor is not None:
                # 单游尺 C 与 A/B 双游标均采用纯拖拽，空白区单击不再跳位。
                self._dragging_cursor = hit_cursor
                self._hovered_cursor = hit_cursor
                self.setCursor(Qt.CursorShape.SplitHCursor)
                self.update()
                event.accept()
                return
        shift_left = (event.button() == Qt.MouseButton.LeftButton
                      and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        if shift_left or event.button() == Qt.MouseButton.RightButton:
            # B：先判选框状态，再判平移 anchor；两个状态机互斥。
            self._drag_anchor = None
            self._drag_moved = False
            self._select_anchor = position
            self._select_pos = position
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            event.accept()
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._select_anchor = None
            self._select_pos = None
            self._drag_anchor = position
            self._drag_moved = False
            self._drag_view = [self._view[0], self._view[1]]
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if self._dragging_cursor is not None:
            rect = self._time_rect()
            if rect.width() > 1:
                fraction = max(0.0, min(1.0, (position.x() - rect.left()) / rect.width()))
                t_val = self._view[0] + fraction * (self._view[1] - self._view[0])
                if self._dragging_cursor == "C":
                    self._cursor_c = t_val
                elif self._dragging_cursor == "A":
                    self._cursor_a = t_val
                elif self._dragging_cursor == "B":
                    self._cursor_b = t_val
                self._readout_t = t_val
                self._publish_readout()
                self.update()
            event.accept()
            return
        if self._select_anchor is not None:
            # 框选期间只画框，绝不动 _view（否则每次 move 都重建全部 QPainterPath）。
            self._select_pos = position
            self.update()
            return
        if self._drag_anchor is not None:
            dx = position.x() - self._drag_anchor.x()
            dy = position.y() - self._drag_anchor.y()
            if not self._drag_moved:
                if abs(dx) < 3.0 and abs(dy) < 3.0:
                    return
                self._drag_moved = True
                self._push_undo()
            rect = self._time_rect()
            if rect.width() > 1:
                span = self._drag_view[1] - self._drag_view[0]
                shift = -dx / rect.width() * span
                self._view = [self._drag_view[0] + shift, self._drag_view[1] + shift]
                self._prune_view()
                self._schedule_coarse_fetch()
                self._schedule_refine(140)
            return
        hit_cursor = self._hit_test_cursor(position)
        hit_act = self._hit_lane_action(position) if hit_cursor is None else None
        hit_pill = self._hit_unit_pill_key(position) if (hit_cursor is None and hit_act is None) else None
        if hit_cursor != self._hovered_cursor:
            self._hovered_cursor = hit_cursor
        if hit_cursor is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        elif hit_act is not None or hit_pill is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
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
        if self._dragging_cursor is not None and release == Qt.MouseButton.LeftButton:
            self._dragging_cursor = None
            hit = self._hit_test_cursor(event.position())
            self._hovered_cursor = hit
            self.setCursor(
                Qt.CursorShape.SplitHCursor if hit is not None
                else Qt.CursorShape.ArrowCursor
            )
            self._publish_readout()
            self.update()
            event.accept()
            return
        if self._select_anchor is not None and release in (
                Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            anchor = self._select_anchor
            position = self._select_pos if self._select_pos is not None else anchor
            self._select_anchor = None
            self._select_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if (release == Qt.MouseButton.RightButton
                    and abs(position.x() - anchor.x()) < 4.0
                    and abs(position.y() - anchor.y()) < 4.0):
                self._last_context_pos = QPointF(position)
                self.update()
                self.context_menu_requested.emit(event.globalPosition().toPoint())
                event.accept()
                return
            self._commit_selection(anchor, position)
            self.update()
            event.accept()
            return
        if release in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            was_dragging = self._drag_anchor is not None
            did_move = self._drag_moved
            self._drag_anchor = None
            self._drag_moved = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_dragging and did_move:
                # A3：松手后用实际像素宽度精化一次（取消还在排队的粗粒度精化）。
                self._pan_timer.stop()
                self._pending_coarse_fetch = False
                self._refine_timer.stop()
                self._coarse = False
                self._request_view(self._actual_width(), force=True)
                self._publish_readout()
            elif release == Qt.MouseButton.LeftButton and was_dragging and not did_move:
                # 纯点击（无拖动）：在车道/同单位模式下选中该曲线并通知外部样式面板。
                hit_key = self._hit_lane_key(event.position())
                if hit_key:
                    self.set_selected_key(hit_key)
                    self.series_clicked.emit(hit_key)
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
        box = QRectF(left, top, width, height)
        self._view = [t0, t1]
        self._prune_view()
        if not self._selection_is_x_only(box):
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
            if self._is_stacked_mode():
                plot_top, plot_bottom = self._lane_plot_bounds(band)
            else:
                plot_top, plot_bottom = band.top(), band.bottom()
            plot_h = max(1.0, plot_bottom - plot_top)
            band_top = max(plot_top, top)
            band_bottom = min(plot_bottom, bottom)
            if band_bottom - band_top < 4:
                continue
            lo, hi = self._y_range(keys[0])
            if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
                continue
            y_lo = lo + (plot_bottom - band_bottom) / plot_h * (hi - lo)
            y_hi = lo + (plot_bottom - band_top) / plot_h * (hi - lo)
            if not (math.isfinite(y_lo) and math.isfinite(y_hi)) or y_hi <= y_lo:
                continue
            for key in keys:
                self._y_override[key] = (y_lo, y_hi)
            changed = True
        if changed:
            self._invalidate_layout()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._single_cursor_enabled:
                rect = self._time_rect()
                if rect.width() > 1 and rect.left() <= pos.x() <= rect.right():
                    fraction = max(0.0, min(1.0, (pos.x() - rect.left()) / rect.width()))
                    t_val = self._view[0] + fraction * (self._view[1] - self._view[0])
                    self._cursor_c = t_val
                    self._readout_t = t_val
                    self._publish_readout()
                    self.update()
                    event.accept()
                    return
            self._refine_timer.stop()
            self._coarse = False
            self.fit_all()
            # Qt 的默认实现会把双击转发成一次 mousePressEvent：那会让 _drag_anchor 被设上、
            # 光标变抓手，并在随后的抬起里多触发一次 view() 取数。双击语义已完成，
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
        width_changed = width != self._last_canvas_width
        self._last_canvas_width = width
        scroll = self._find_scroll_area()
        container_w = int(scroll.width()) if scroll is not None else width
        container_changed = (self._last_container_width == 0
                             or container_w != self._last_container_width)
        self._last_container_width = container_w
        self._invalidate_layout()
        # 嵌入模式兼容：拖拽分割线 / 展开收起右侧抽屉改变画布宽度时正常精化，
        # 滚动条显隐引起的宽度微调（外层容器宽度未变）及模式切换抑制期绝不触发额外 view()。
        if (width_changed and container_changed and width > 0
                and self._session is not None
                and not self._suppress_resize_refine):
            if self._resize_deferred:
                self._deferred_resize_pending = True
            else:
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
        self.setMaximumWidth(520)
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


class _ColorTileButton(QToolButton):
    """支持单击选中与双击确认的颜色色块按钮。"""

    double_clicked = Signal(str)

    def __init__(self, hex_color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hex = str(hex_color)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self._hex)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CurveColorPickerDialog(QDialog):
    """双标签页曲线取色对话框：
    * 第 1 页「配色方案」：列出当前选中配色方案的全部颜色（亦可切换浏览 21 套方案），单击预览、双击立选；
    * 第 2 页「自定义颜色」：内嵌完整自定义调色板（色轮 / HSV / RGB / HTML 十六进制），与既有体验一致。
    """

    def __init__(
        self,
        current_color: QColor | str,
        *,
        palette_id: str | None = None,
        title: str = "选择曲线颜色",
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("curveColorPickerDialog")
        self.setWindowTitle(title)
        self.resize(520, 470)
        self.setMinimumSize(460, 420)

        col = QColor(current_color) if isinstance(current_color, str) else QColor(current_color)
        if not col.isValid():
            col = QColor(series_color(0, palette_id))
        self._color: QColor = col
        self._palette_id: str = color_palettes.get_palette(palette_id).id
        self._guard: bool = False
        self._swatch_buttons: list[tuple[str, _ColorTileButton]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # ---- 顶部当前选中颜色预览条 ----
        preview_row = QHBoxLayout()
        preview_row.setSpacing(10)
        self._preview_swatch = QLabel(self)
        self._preview_swatch.setFixedSize(28, 22)
        preview_row.addWidget(self._preview_swatch, 0)

        self._preview_hex = QLabel("", self)
        self._preview_hex.setStyleSheet("font-family: monospace; font-weight: 600;")
        preview_row.addWidget(self._preview_hex, 0)

        self._preview_desc = QLabel("", self)
        self._preview_desc.setObjectName("hintLabel")
        preview_row.addWidget(self._preview_desc, 1)
        root.addLayout(preview_row)

        # ---- 双标签页 ----
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("colorPickerTabs")

        # Tab 1：配色方案色板
        tab_pal = QWidget(self.tabs)
        tp_lay = QVBoxLayout(tab_pal)
        tp_lay.setContentsMargins(10, 10, 10, 10)
        tp_lay.setSpacing(10)

        pal_hdr = QHBoxLayout()
        pal_hdr.setSpacing(8)
        lbl_pal = QLabel("配色方案：", tab_pal)
        lbl_pal.setObjectName("styleFieldLabel")
        pal_hdr.addWidget(lbl_pal, 0)

        self.combo_palette = QComboBox(tab_pal)
        self.combo_palette.setObjectName("styleTimeCombo")
        self.combo_palette.setIconSize(QSize(56, 12))
        self._populate_palettes()
        self.combo_palette.currentIndexChanged.connect(self._on_palette_combo_changed)
        pal_hdr.addWidget(self.combo_palette, 1)
        tp_lay.addLayout(pal_hdr)

        self._lbl_pal_info = QLabel("", tab_pal)
        self._lbl_pal_info.setObjectName("hintLabel")
        self._lbl_pal_info.setWordWrap(True)
        tp_lay.addWidget(self._lbl_pal_info)

        self._swatch_scroll = QScrollArea(tab_pal)
        self._swatch_scroll.setWidgetResizable(True)
        self._swatch_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._swatch_host = QWidget(self._swatch_scroll)
        self._swatch_grid = QGridLayout(self._swatch_host)
        self._swatch_grid.setContentsMargins(2, 2, 2, 2)
        self._swatch_grid.setSpacing(8)
        self._swatch_scroll.setWidget(self._swatch_host)
        tp_lay.addWidget(self._swatch_scroll, 1)

        hint_pal = QLabel("提示：单击选中颜色，双击色块直接确认；可切换上方下拉浏览全部 21 套方案。", tab_pal)
        hint_pal.setObjectName("hintLabel")
        hint_pal.setWordWrap(True)
        tp_lay.addWidget(hint_pal)
        self.tabs.addTab(tab_pal, "配色方案")

        # Tab 2：自定义颜色（内嵌完整 QColorDialog）
        tab_custom = QWidget(self.tabs)
        tc_lay = QVBoxLayout(tab_custom)
        tc_lay.setContentsMargins(4, 6, 4, 4)
        tc_lay.setSpacing(0)
        self.custom_dialog = QColorDialog(self._color, tab_custom)
        self.custom_dialog.setWindowFlags(Qt.WindowType.Widget)
        self.custom_dialog.setOptions(
            QColorDialog.ColorDialogOption.NoButtons
            | QColorDialog.ColorDialogOption.DontUseNativeDialog
        )
        self.custom_dialog.currentColorChanged.connect(self._on_custom_color_changed)
        tc_lay.addWidget(self.custom_dialog, 1)
        self.tabs.addTab(tab_custom, "自定义颜色")

        self.tabs.setCurrentIndex(1 if initial_tab == 1 else 0)
        root.addWidget(self.tabs, 1)

        # ---- 底部确认 / 取消 ----
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("ghostButton")
        self.btn_cancel.setFixedHeight(30)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setFixedHeight(30)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        footer.addWidget(self.btn_cancel)
        footer.addWidget(self.btn_ok)
        root.addLayout(footer)

        self._rebuild_palette_swatches()
        self._sync_preview()

    def _populate_palettes(self) -> None:
        self._guard = True
        try:
            self.combo_palette.clear()
            mode = theme_tokens.get_mode()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=56, height=12)
                label = f"{spec.category} · {spec.name}（{len(spec.colors)}色）"
                self.combo_palette.addItem(icon, label, spec.id)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def _on_palette_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if pid:
            self._palette_id = color_palettes.get_palette(pid).id
            self._rebuild_palette_swatches()

    def _rebuild_palette_swatches(self) -> None:
        while self._swatch_grid.count() > 0:
            item = self._swatch_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._swatch_buttons.clear()

        spec = color_palettes.get_palette(self._palette_id)
        mode = theme_tokens.get_mode()
        colors = color_palettes.palette_colors(spec.id, mode)
        self._lbl_pal_info.setText(
            f"{spec.name} · 共 {len(colors)} 色"
            + (f" — {spec.description}" if spec.description else "")
        )

        cols = 8
        for idx, hex_col in enumerate(colors):
            btn = _ColorTileButton(hex_col, self._swatch_host)
            btn.setFixedSize(44, 34)
            btn.setToolTip(f"#{idx + 1} · {hex_col.upper()}（单击选中，双击确认）")
            btn.clicked.connect(lambda _c=False, h=hex_col: self._select_palette_color(h))
            btn.double_clicked.connect(self._accept_palette_color)
            self._swatch_grid.addWidget(btn, idx // cols, idx % cols)
            self._swatch_buttons.append((hex_col.upper(), btn))
        self._swatch_grid.setRowStretch((len(colors) + cols - 1) // cols + 1, 1)
        self._refresh_swatch_borders()

    def _refresh_swatch_borders(self) -> None:
        cur_hex = self._color.name().upper()
        pal = theme_tokens.current()
        for hex_col, btn in self._swatch_buttons:
            active = hex_col == cur_hex
            border = f"2.5px solid {pal.text_primary}" if active else f"1px solid {pal.border}"
            btn.setStyleSheet(
                f"QToolButton {{ background-color: {hex_col}; border: {border}; border-radius: 6px; }}"
                f"QToolButton:hover {{ border: 2px solid {pal.accent}; }}"
            )

    def _select_palette_color(self, hex_col: str) -> None:
        c = QColor(hex_col)
        if not c.isValid():
            return
        self._color = c
        self._guard = True
        try:
            self.custom_dialog.setCurrentColor(c)
        finally:
            self._guard = False
        self._refresh_swatch_borders()
        self._sync_preview(source="来自当前配色方案")

    def _accept_palette_color(self, hex_col: str) -> None:
        self._select_palette_color(hex_col)
        self.accept()

    def _on_custom_color_changed(self, color: QColor) -> None:
        if self._guard or not color.isValid():
            return
        self._color = QColor(color)
        self._refresh_swatch_borders()
        self._sync_preview(source="自定义颜色")

    def _sync_preview(self, *, source: str = "") -> None:
        hex_txt = self._color.name().upper()
        pal = theme_tokens.current()
        self._preview_swatch.setStyleSheet(
            f"background-color: {hex_txt}; border: 1px solid {pal.border}; border-radius: 4px;"
        )
        self._preview_hex.setText(hex_txt)
        if source:
            self._preview_desc.setText(source)
        else:
            spec = color_palettes.get_palette(self._palette_id)
            in_pal = any(h == hex_txt for h, _ in self._swatch_buttons)
            self._preview_desc.setText(f"当前配色方案：{spec.name}" if in_pal else "当前颜色")

    def selected_color(self) -> QColor:
        return QColor(self._color)

    @classmethod
    def pick_color(
        cls,
        current_color: QColor | str,
        *,
        palette_id: str | None = None,
        title: str = "选择曲线颜色",
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> QColor | None:
        dlg = cls(
            current_color,
            palette_id=palette_id,
            title=title,
            initial_tab=initial_tab,
            parent=parent,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            col = dlg.selected_color()
            return col if col.isValid() else None
        return None


class ReferenceLineDialog(QDialog):
    """添加 / 编辑平行判定参考线对话框（目标信号、Y 数值、标签、颜色、线型、粗细）。"""

    def __init__(self, series_items: list[dict], *,
                 existing: ReferenceLine | None = None,
                 default_target: str | None = None,
                 default_value: float | None = None,
                 allow_x_axis: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("refLineDialog")
        self.setWindowTitle("编辑平行参考线" if existing is not None else "添加平行参考线")
        self.setMinimumWidth(340)
        self._existing = existing
        self._color: str = existing.color if existing is not None else theme_tokens.current().error
        self._pen_style: str = existing.pen_style if existing is not None else "dash"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # 目标信号/曲线窗口
        lbl_t = QLabel("所属曲线 / 窗口", self)
        lbl_t.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_t)
        self.combo_target = QComboBox(self)
        self.combo_target.setIconSize(QSize(10, 10))
        target_sel = existing.target_key if existing is not None else (default_target or "")
        sel_idx = 0
        for idx, item in enumerate(series_items):
            key = str(item.get("key") or "")
            name = str(item.get("name") or key)
            unit = str(item.get("unit") or "").strip()
            lbl = f"{name} [{unit}]" if unit else name
            col = str(item.get("color") or theme_tokens.current().accent)
            self.combo_target.addItem(_color_dot_icon(col, 10), lbl, key)
            if target_sel and key == target_sel:
                sel_idx = idx
        self.combo_target.addItem("全部窗口（全局）", "")
        if existing is not None and not target_sel:
            sel_idx = self.combo_target.count() - 1
        self.combo_target.setCurrentIndex(sel_idx)
        lay.addWidget(self.combo_target)

        # 方向（仅 X-Y 模式时可选垂直 X 轴）
        self.combo_axis = QComboBox(self)
        self.combo_axis.addItem("水平平行线（Y 阈值）", "y")
        self.combo_axis.addItem("垂直平行线（X 阈值）", "x")
        if existing is not None and existing.axis == "x":
            self.combo_axis.setCurrentIndex(1)
        if allow_x_axis:
            lbl_ax = QLabel("方向", self)
            lbl_ax.setObjectName("styleFieldLabel")
            lay.addWidget(lbl_ax)
            lay.addWidget(self.combo_axis)
        else:
            self.combo_axis.setVisible(False)

        # 数值 + 标签
        val_grid = QGridLayout()
        val_grid.setContentsMargins(0, 0, 0, 0)
        val_grid.setHorizontalSpacing(8)
        val_grid.setVerticalSpacing(4)
        val_grid.addWidget(QLabel("判定数值", self), 0, 0)
        val_grid.addWidget(QLabel("标注文字（可选）", self), 0, 1)
        self.edit_value = QLineEdit(self)
        val_check = QDoubleValidator(self.edit_value)
        val_check.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_value.setValidator(val_check)
        init_val = existing.value if existing is not None else default_value
        self.edit_value.setText(_fmt_num(init_val, 6) if (init_val is not None and math.isfinite(init_val)) else "0")
        self.edit_label = QLineEdit(self)
        self.edit_label.setPlaceholderText("如：过温上限")
        self.edit_label.setText(existing.label if existing is not None else "")
        val_grid.addWidget(self.edit_value, 1, 0)
        val_grid.addWidget(self.edit_label, 1, 1)
        val_grid.setColumnStretch(0, 1)
        val_grid.setColumnStretch(1, 1)
        lay.addLayout(val_grid)

        # 颜色选择（2×6 规整色板 + 自定义）
        col_hdr = QHBoxLayout()
        col_hdr.setContentsMargins(0, 0, 0, 0)
        col_hdr.addWidget(QLabel("参考线颜色", self))
        col_hdr.addStretch(1)
        self._btn_custom = QToolButton(self)
        self._btn_custom.setObjectName("styleCustomColorBtn")
        self._btn_custom.setText("自定义…")
        self._btn_custom.setFixedHeight(22)
        self._btn_custom.clicked.connect(self._pick_custom_color)
        col_hdr.addWidget(self._btn_custom)
        lay.addLayout(col_hdr)

        sw_wrap = QWidget(self)
        sw_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sw_grid = QGridLayout(sw_wrap)
        sw_grid.setContentsMargins(2, 4, 2, 4)
        sw_grid.setHorizontalSpacing(7)
        sw_grid.setVerticalSpacing(7)
        self._swatches: list[tuple[QToolButton, str]] = []
        pal_cols = theme_tokens.current().series_palette
        for idx, hex_col in enumerate(pal_cols):
            b = QToolButton(sw_wrap)
            b.setObjectName("styleColorSwatch")
            b.setFixedSize(24, 24)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, c=hex_col: self._set_color(c))
            r_i, c_i = idx // 6, idx % 6
            sw_grid.addWidget(b, r_i, c_i)
            sw_grid.setRowMinimumHeight(r_i, 26)
            self._swatches.append((b, hex_col))
        sw_grid.setColumnStretch(6, 1)
        lay.addWidget(sw_wrap)
        self._refresh_swatches()

        # 线型分段
        lay.addWidget(QLabel("线型", self))
        seg = QFrame(self)
        seg.setObjectName("styleSegGroup")
        s_row = QHBoxLayout(seg)
        s_row.setContentsMargins(2, 2, 2, 2)
        s_row.setSpacing(2)
        self._pen_btns: dict[str, QToolButton] = {}
        for lbl, val in REF_PEN_STYLES:
            b = QToolButton(seg)
            b.setObjectName("styleSegBtn")
            b.setText(lbl)
            b.setCheckable(True)
            b.setChecked(val == self._pen_style)
            b.setFixedHeight(26)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _c=False, v=val: self._set_pen_style(v))
            s_row.addWidget(b, 1)
            self._pen_btns[val] = b
        lay.addWidget(seg)

        # 线宽滑条
        w_hdr = QHBoxLayout()
        w_hdr.setContentsMargins(0, 0, 0, 0)
        w_hdr.addWidget(QLabel("线宽", self))
        w_hdr.addStretch(1)
        init_w = float(existing.width) if existing is not None else 1.6
        self._lbl_w = QLabel(f"{init_w:.1f} px", self)
        w_hdr.addWidget(self._lbl_w)
        lay.addLayout(w_hdr)
        self.slider_w = QSlider(Qt.Orientation.Horizontal, self)
        self.slider_w.setRange(8, 40)
        self.slider_w.setValue(int(round(init_w * 10)))
        self.slider_w.valueChanged.connect(lambda v: self._lbl_w.setText(f"{v / 10.0:.1f} px"))
        lay.addWidget(self.slider_w)

        # 确定 / 取消
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("保存" if existing is not None else "添加", self)
        btn_ok.setObjectName("primaryButton")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _set_color(self, hex_col: str) -> None:
        self._color = str(hex_col)
        self._refresh_swatches()

    def _pick_custom_color(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._color), self, "选择参考线颜色")
        if chosen.isValid():
            self._set_color(chosen.name())

    def _refresh_swatches(self) -> None:
        pal = theme_tokens.current()
        ring = "rgba(0, 0, 0, 0.16)" if pal.mode == theme_tokens.LIGHT_MODE else "rgba(255, 255, 255, 0.22)"
        sel_ring = pal.text_primary
        cur = self._color.strip().lower()
        for b, hex_col in self._swatches:
            is_sel = hex_col.lower() == cur
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            b.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )

    def _set_pen_style(self, val: str) -> None:
        self._pen_style = val
        for k, b in self._pen_btns.items():
            b.setChecked(k == val)

    def _on_accept(self) -> None:
        try:
            v = float(self.edit_value.text().strip())
        except ValueError:
            self.edit_value.setFocus()
            return
        if not math.isfinite(v):
            self.edit_value.setFocus()
            return
        self.accept()

    def result_line(self) -> ReferenceLine:
        rid = self._existing.id if self._existing is not None else f"ref_{int(time.time() * 1000)}_{os.getpid() % 1000}"
        return ReferenceLine(
            id=rid,
            target_key=str(self.combo_target.currentData() or ""),
            value=float(self.edit_value.text().strip()),
            label=self.edit_label.text().strip(),
            color=self._color,
            pen_style=self._pen_style,
            width=round(self.slider_w.value() / 10.0, 1),
            visible=self._existing.visible if self._existing is not None else True,
            axis=str(self.combo_axis.currentData() or "y"),
        )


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
    ref_line_deleted = Signal(object)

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
        self._session_gen: int = 0
        self._add_worker: AddSignalsWorker | None = None
        self._pending_keys: list[str] = []
        self._prefetch_idle_ticks = 0
        self._loading_keys: set[str] = set()
        self._cancelled_loading_keys: set[str] = set()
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
        headers = [_csv_timestamp_header(self._time_format, self.canvas._t_min_str)]  # noqa: SLF001
        for k, _c in caches:
            headers.extend([f"{k}_min", f"{k}_max", f"{k}_mean"])
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                for idx, t in enumerate(base_times):
                    t_out = _format_csv_timestamp(
                        t, self._time_format, self.canvas._raw_min, self.canvas._t_min_str  # noqa: SLF001
                    )
                    row: list = [t_out]
                    for _k, c in caches:
                        dec_k = self.canvas.effective_decimals(_k)
                        for arr in (c.mins, c.maxs, c.means):
                            v = arr[idx] if idx < len(arr) else ""
                            if dec_k is not None and isinstance(v, (int, float)) and _finite(v):
                                row.append(f"{float(v):.{dec_k}f}")
                            else:
                                row.append(v)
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

    def _reap_add_worker(self) -> None:
        worker = self._add_worker
        self._add_worker = None
        self._pending_keys.clear()
        self._loading_keys.clear()
        self._cancelled_loading_keys.clear()
        if worker is not None:
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if worker.isRunning():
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
            else:
                try:
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    config: dict | None = None,
                    initial_keys: list[str] | None = None, *,
                    format_meta: dict | None = None,
                    settings: dict | None = None) -> None:
        self._session_gen += 1
        self._reap_add_worker()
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
            settings=settings or self._view_settings,
            max_initial=3)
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
        self._session_gen += 1
        self._reap_add_worker()
        self._session = None
        self._static_data = dict(data or {})
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._cache_bytes = 0
        self._cache_hit = False
        self.canvas.set_static_data(self._static_data, self._time_format,
                                    settings=settings or self._view_settings,
                                    max_initial=3)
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
        """隐藏信号时通知内核释放激活集，并同步取消待加载/加载中的信号。"""
        if self._session is None or not keys:
            return
        remove_set = {str(k) for k in keys}
        in_flight = (
            set(self._add_worker._keys)  # noqa: SLF001
            if (self._add_worker is not None and self._add_worker.isRunning())
            else set()
        )
        loading_changed = False
        if self._pending_keys:
            removed_pending = [k for k in self._pending_keys if k in remove_set]
            if removed_pending:
                self._pending_keys = [k for k in self._pending_keys if k not in remove_set]
                for k in removed_pending:
                    if k not in in_flight:
                        self._loading_keys.discard(k)
                loading_changed = True
        for k in remove_set:
            if k in self._loading_keys:
                self._cancelled_loading_keys.add(k)
        active = set(self.canvas.active_keys())
        to_remove = [k for k in keys if k in active]
        if to_remove:
            try:
                self._session.remove_signals(to_remove)
            except Exception:  # noqa: BLE001
                pass
            remaining = [k for k in self.canvas.active_keys() if k not in set(to_remove)]
            self.canvas.set_active_keys(remaining)
        if loading_changed:
            self._update_loading_text()

    def _on_solo_requested(self, key: str) -> None:
        """双击信号行：独奏该信号；再次双击恢复独奏前的可见性集合。"""
        if self._solo_key == key and self._solo_backup is not None:
            backup = dict(self._solo_backup)
            self._solo_backup = None
            self._solo_key = None
            self.canvas.set_series_visible_bulk(backup)
            for k, vis in backup.items():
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
            updates = {k: (k == key) for k in self.canvas.keys()}
            self.canvas.set_series_visible_bulk(updates)
            for k, vis in updates.items():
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
        for key in keys:
            self._cancelled_loading_keys.discard(str(key))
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
        gen = self._session_gen
        worker = AddSignalsWorker(self._session, keys, self)
        self._add_worker = worker
        worker.done.connect(
            lambda payload, g=gen, w=worker: self._on_add_done(payload, gen=g, worker=w)
        )
        worker.failed.connect(
            lambda message, g=gen, w=worker: self._on_add_failed(message, gen=g, worker=w)
        )
        worker.finished.connect(
            lambda g=gen, w=worker: self._on_add_finished(gen=g, worker=w)
        )
        worker.start()
        self._update_loading_text()

    def _on_add_done(self, payload: dict, *, gen: int | None = None,
                     worker: AddSignalsWorker | None = None) -> None:
        del worker
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        keys = [str(key) for key in (payload.get("keys") or [])]
        for key in keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        kept = [k for k in keys if self.canvas._visible.get(k, False)]  # noqa: SLF001
        stale = [k for k in keys if not self.canvas._visible.get(k, False)]  # noqa: SLF001
        if stale and self._session is not None:
            try:
                self._session.remove_signals(stale)
            except Exception:  # noqa: BLE001
                pass
        if kept:
            self.canvas.set_active_keys(self.canvas.active_keys() + kept)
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
        if kept:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
        self._update_top_info()
        if self._pending_keys:
            self._start_add_worker()

    def _on_add_failed(self, message: str, *, gen: int | None = None,
                       worker: AddSignalsWorker | None = None) -> None:
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        failed_keys = (
            [str(k) for k in worker._keys]  # noqa: SLF001
            if worker is not None
            else list(self._loading_keys)
        )
        for key in failed_keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        self.lbl_loading.setText(f"加载新信号失败：{message}")
        self.lbl_loading.setVisible(True)
        print(f"[preview] 加载新信号失败：{message}", file=sys.stderr)

    def _on_add_finished(self, *, gen: int | None = None,
                         worker: AddSignalsWorker | None = None) -> None:
        worker_ref = worker if worker is not None else self._add_worker
        if self._add_worker is worker_ref:
            self._add_worker = None
        if worker_ref is not None:
            try:
                worker_ref.deleteLater()
            except RuntimeError:
                pass
        if self._closed or (gen is not None and gen != self._session_gen):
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
        line_widths = {key: round(float(style.line_width), 2)
                       for key, style in self.canvas._styles.items()
                       if abs(float(style.line_width) - 1.5) > 1e-3}
        result = {
            "mode": self.canvas.mode,
            "styles": styles,
            "visible": self.canvas.visible_keys(),
            "order": self.canvas.keys(),
        }
        if line_widths:
            result["line_widths"] = line_widths
        return result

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
        self._session_gen += 1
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

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt 命名
        super().scrollContentsBy(dx, dy)
        canvas = self.widget()
        if dy and isinstance(canvas, PlotCanvas) and canvas.mode == "lanes":
            canvas.update()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        canvas = self.widget()
        if isinstance(canvas, PlotCanvas):
            if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                super().wheelEvent(event)
                return
            # 竖向滚动条可能把画布推上去：滚轮坐标是 viewport 坐标，必须换算。
            position = canvas.mapFrom(self.viewport(), event.position().toPoint())
            dy = event.angleDelta().y() or event.pixelDelta().y()
            canvas.wheel_at(QPointF(position), dy)
            event.accept()
            return
        super().wheelEvent(event)


# ---------------------------------------------------------------------------
# 辅助：小色点图标 & SlideDrawer 兼容加载
# ---------------------------------------------------------------------------
_COLOR_DOT_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def _color_dot_icon(color_hex: str, size: int = 10) -> QIcon:
    """生成 2x HiDPI 圆形色点图标（带内存缓存，避免切页/刷新时重复创建数百个 QPixmap）。"""
    px = max(6, int(size))
    cache_key = (str(color_hex or "").strip().lower(), px)
    cached = _COLOR_DOT_ICON_CACHE.get(cache_key)
    if cached is not None:
        return cached
    dpr = 2
    pm = QPixmap(px * dpr, px * dpr)
    pm.setDevicePixelRatio(float(dpr))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex))
    margin = 1.0
    painter.drawEllipse(QRectF(margin, margin, px - 2.0 * margin, px - 2.0 * margin))
    painter.end()
    icon = QIcon(pm)
    if len(_COLOR_DOT_ICON_CACHE) > 256:
        _COLOR_DOT_ICON_CACHE.clear()
    _COLOR_DOT_ICON_CACHE[cache_key] = icon
    return icon


class _FallbackSlideDrawer(QWidget):
    """当 ``gui/ui_kit.py`` 尚未就绪时的同契约最小抽屉容器（优先使用 ``ui_kit.SlideDrawer``）。"""

    visibility_changed = Signal(bool)
    page_changed = Signal(str)
    close_requested = Signal()
    width_changed = Signal(int)

    def __init__(self, target_width: int = 304, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("slideDrawer")
        self._target_width = max(200, int(target_width))
        self._pages: dict[str, tuple[str, QWidget]] = {}
        self._active: str | None = None
        self._open = False
        self.setFixedWidth(self._target_width)
        self.setVisible(False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("drawerHeader")
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(12, 8, 8, 8)
        h_row.setSpacing(6)
        self._title = QLabel("", self._header)
        self._title.setObjectName("drawerTitle")
        h_row.addWidget(self._title, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setToolTip("关闭抽屉")
        self._btn_close.clicked.connect(self._on_close_clicked)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack, 1)
        self.apply_theme()

    def register_page(self, name: str, title: str, widget: QWidget) -> None:
        self._pages[name] = (title, widget)
        self._stack.addWidget(widget)

    def open_page(self, name: str) -> None:
        if name not in self._pages:
            return
        title, widget = self._pages[name]
        self._title.setText(title)
        self._stack.setCurrentWidget(widget)
        page_diff = (self._active != name)
        was_open = self._open
        self._active = name
        self._open = True
        self.setVisible(True)
        self.width_changed.emit(int(self._target_width))
        if page_diff:
            self.page_changed.emit(name)
        if not was_open:
            self.visibility_changed.emit(True)

    def close_drawer(self) -> None:
        if not self._open:
            return
        self._open = False
        self.setVisible(False)
        self.width_changed.emit(0)
        self.visibility_changed.emit(False)

    def toggle_page(self, name: str) -> None:
        if self._open and self._active == name:
            self.close_drawer()
        else:
            self.open_page(name)

    def active_page(self) -> str | None:
        return self._active if self._open else None

    def is_open(self) -> bool:
        return self._open

    def is_animating(self) -> bool:
        return False

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=13))
        self.setStyleSheet(
            f"QWidget#slideDrawer {{ background: {pal.surface}; border-left: 1px solid {pal.border}; }}"
            f"QFrame#drawerHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#drawerTitle {{ color: {pal.text_primary}; font-weight: 600; font-size: 12px; }}"
        )

    def _on_close_clicked(self) -> None:
        self.close_drawer()
        self.close_requested.emit()


def _create_slide_drawer(target_width: int = 304, parent: QWidget | None = None):
    global ui_kit
    if ui_kit is None:
        try:
            import ui_kit as _uk  # type: ignore
            ui_kit = _uk
        except ImportError:
            try:
                from gui import ui_kit as _uk  # type: ignore
                ui_kit = _uk
            except ImportError:
                pass
    if ui_kit is not None and hasattr(ui_kit, "SlideDrawer"):
        return ui_kit.SlideDrawer(target_width=target_width, parent=parent)
    return _FallbackSlideDrawer(target_width=target_width, parent=parent)


# ---------------------------------------------------------------------------
# 新增组件 1：MinimapScrubber（28px 概览缩略条）
# ---------------------------------------------------------------------------
class MinimapScrubber(QWidget):
    """28px 高度的时间概览缩略条：淡色波形轮廓 + 视口选框平移/两端缩放/双击复位。"""

    window_requested = Signal(float, float, bool)
    fit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("minimapScrubber")
        self.setFixedHeight(28)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._full: list[float] = [0.0, 1.0]
        self._view: list[float] = [0.0, 1.0]
        self._overview: list[dict] = []
        self._drag_mode: str | None = None  # "move" | "left" | "right"
        self._drag_anchor_x: float = 0.0
        self._drag_start_view: list[float] = [0.0, 1.0]

    def set_range(self, full_t0: float, full_t1: float,
                  view_t0: float, view_t1: float) -> None:
        try:
            f0, f1 = float(full_t0), float(full_t1)
            v0, v1 = float(view_t0), float(view_t1)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(f0) and math.isfinite(f1) and f1 > f0):
            f0, f1 = 0.0, 1.0
        if not (math.isfinite(v0) and math.isfinite(v1) and v1 > v0):
            v0, v1 = f0, f1
        self._full = [f0, f1]
        self._view = [max(f0, min(f1, v0)), max(f0, min(f1, v1))]
        self.update()

    def set_overview(self, series_list: list[dict]) -> None:
        self._overview = list(series_list[:3]) if series_list else []
        self.update()

    def clear_overview(self) -> None:
        self._overview.clear()
        self.update()

    def apply_theme(self) -> None:
        for item in self._overview:
            if item.get("color"):
                item["color"] = _remap_theme_color(str(item["color"]))
        self.update()

    def _track_rect(self) -> QRectF:
        return QRectF(8.0, 3.0, max(16.0, self.width() - 16.0), max(8.0, self.height() - 6.0))

    def _selection_x_bounds(self, track: QRectF) -> tuple[float, float]:
        full_span = max(1e-12, self._full[1] - self._full[0])
        f0 = max(0.0, min(1.0, (self._view[0] - self._full[0]) / full_span))
        f1 = max(0.0, min(1.0, (self._view[1] - self._full[0]) / full_span))
        x0 = track.left() + f0 * track.width()
        x1 = track.left() + f1 * track.width()
        min_w = 12.0
        if x1 - x0 < min_w:
            mid = (x0 + x1) * 0.5
            x0 = max(track.left(), min(track.right() - min_w, mid - min_w * 0.5))
            x1 = min(track.right(), x0 + min_w)
        return x0, x1

    def _hit_mode(self, x: float) -> str:
        track = self._track_rect()
        x0, x1 = self._selection_x_bounds(track)
        handle_tol = 6.0
        if x1 - x0 <= 16.0:
            if x0 - 2.0 <= x <= x1 + 2.0:
                return "move"
            return "jump"
        if abs(x - x0) <= handle_tol:
            return "left"
        if abs(x - x1) <= handle_tol:
            return "right"
        if x0 < x < x1:
            return "move"
        return "jump"

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        del event
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        painter.fillRect(self.rect(), QColor(pal.surface_header))
        painter.setPen(QPen(QColor(pal.border), 1.0))
        painter.drawLine(QPointF(0.0, self.height() - 0.5),
                         QPointF(self.width(), self.height() - 0.5))

        track = self._track_rect()
        if track.width() <= 8:
            painter.end()
            return

        # 底层淡色概览波形（最多前 3 条）
        full_t0, full_t1 = self._full
        full_span = max(1e-12, full_t1 - full_t0)
        painter.save()
        painter.setClipRect(track)
        for item in self._overview:
            times = item.get("times") or []
            means = item.get("means") or []
            mins = item.get("mins") or []
            maxs = item.get("maxs") or []
            if not times:
                continue
            lo, hi = _safe_range(item.get("lo", 0.0), item.get("hi", 1.0))
            span_y = hi - lo
            col = QColor(str(item.get("color") or pal.accent))
            col.setAlpha(92 if is_light else 110)
            pen = QPen(col, 1.0)
            pen.setCosmetic(True)
            painter.setPen(pen)
            path = QPainterPath()
            started = False
            n = len(times)
            step = max(1, n // max(60, int(track.width())))
            for idx in range(0, n, step):
                val = means[idx] if idx < len(means) and _finite(means[idx]) else None
                if val is None:
                    vlo = mins[idx] if idx < len(mins) and _finite(mins[idx]) else None
                    vhi = maxs[idx] if idx < len(maxs) and _finite(maxs[idx]) else None
                    if vlo is not None and vhi is not None:
                        val = (float(vlo) + float(vhi)) * 0.5
                    elif vlo is not None:
                        val = float(vlo)
                    elif vhi is not None:
                        val = float(vhi)
                if val is None or not _finite(val):
                    continue
                px = track.left() + (float(times[idx]) - full_t0) / full_span * track.width()
                py = track.bottom() - (float(val) - lo) / span_y * track.height()
                py = max(track.top() + 1.0, min(track.bottom() - 1.0, py))
                if not started:
                    path.moveTo(px, py)
                    started = True
                else:
                    path.lineTo(px, py)
            if started:
                painter.drawPath(path)
        painter.restore()

        # 选框与两侧淡暗遮罩
        x0, x1 = self._selection_x_bounds(track)
        scrim = QColor(15, 23, 42, 22) if is_light else QColor(0, 0, 0, 86)
        if x0 > track.left():
            painter.fillRect(QRectF(track.left(), track.top(), x0 - track.left(), track.height()), scrim)
        if x1 < track.right():
            painter.fillRect(QRectF(x1, track.top(), track.right() - x1, track.height()), scrim)

        sel_rect = QRectF(x0, track.top(), max(2.0, x1 - x0), track.height())
        accent = QColor(pal.accent)
        sel_fill = QColor(accent)
        sel_fill.setAlpha(28 if is_light else 40)
        painter.setPen(QPen(accent, 1.2))
        painter.setBrush(sel_fill)
        painter.drawRoundedRect(sel_rect, 3.0, 3.0)

        # 左右拉伸把手
        handle_h = min(12.0, max(6.0, track.height() - 6.0))
        handle_y = track.center().y() - handle_h * 0.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(x0 - 1.5, handle_y, 3.5, handle_h), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(x1 - 2.0, handle_y, 3.5, handle_h), 1.5, 1.5)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        track = self._track_rect()
        if track.width() <= 4:
            return
        x = float(event.position().x())
        mode = self._hit_mode(x)
        full_span = max(1e-12, self._full[1] - self._full[0])
        if mode == "jump":
            frac = max(0.0, min(1.0, (x - track.left()) / track.width()))
            center = self._full[0] + frac * full_span
            span = self._view[1] - self._view[0]
            new_t0 = max(self._full[0], min(self._full[1] - span, center - span * 0.5))
            new_t1 = min(self._full[1], new_t0 + span)
            self._view = [new_t0, new_t1]
            self._drag_mode = "move"
            self._drag_anchor_x = x
            self._drag_start_view = [new_t0, new_t1]
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            self.window_requested.emit(new_t0, new_t1, True)
            event.accept()
            return
        self._drag_mode = mode
        self._drag_anchor_x = x
        self._drag_start_view = [self._view[0], self._view[1]]
        if mode == "move":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        track = self._track_rect()
        if track.width() <= 4:
            return
        x = float(event.position().x())
        if self._drag_mode is None:
            mode = self._hit_mode(x)
            if mode in ("left", "right"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif mode == "move":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        full_t0, full_t1 = self._full
        full_span = max(1e-12, full_t1 - full_t0)
        min_span = min(1e-4, full_span * MIN_SPAN_RATIO)
        dt = (x - self._drag_anchor_x) / track.width() * full_span
        s0, s1 = self._drag_start_view
        if self._drag_mode == "move":
            span = s1 - s0
            n0 = max(full_t0, min(full_t1 - span, s0 + dt))
            n1 = min(full_t1, n0 + span)
        elif self._drag_mode == "left":
            n1 = s1
            n0 = max(full_t0, min(n1 - min_span, s0 + dt))
        else:
            n0 = s0
            n1 = min(full_t1, max(n0 + min_span, s1 + dt))
        self._view = [n0, n1]
        self.update()
        self.window_requested.emit(n0, n1, True)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._drag_mode = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.window_requested.emit(self._view[0], self._view[1], False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.fit_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


# ---------------------------------------------------------------------------
# 新增组件 2：CursorReadoutDrawer（A/B 游标读数抽屉）
# ---------------------------------------------------------------------------
class _CursorReadoutRow(QFrame):
    """单条可见信号的游标读数行（悬停高亮对应曲线，零额外内核查询）。"""

    hovered = Signal(str)

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("cursorReadoutRow")
        self.setMouseTracking(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._dot = QLabel(self)
        self._dot.setFixedSize(8, 8)
        top.addWidget(self._dot, 0)

        self._name = QLabel(self)
        self._name.setObjectName("cursorRowName")
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        self._name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self._name, 1)

        self._unit = QLabel(self)
        self._unit.setObjectName("cursorRowUnit")
        self._unit.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self._unit, 0)
        root.addLayout(top)

        vals = QHBoxLayout()
        vals.setContentsMargins(14, 0, 0, 0)
        vals.setSpacing(6)
        self._val_a = QLabel("—", self)
        self._val_b = QLabel("—", self)
        self._val_d = QLabel("—", self)
        for lbl, obj in ((self._val_a, "cursorVal"),
                         (self._val_b, "cursorVal"),
                         (self._val_d, "cursorDelta")):
            lbl.setObjectName(obj)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            vals.addWidget(lbl, 1)
        root.addLayout(vals)

    def update_row(self, row: dict, *, show_hover: bool = False) -> None:
        color = str(row.get("color") or theme_tokens.current().accent)
        self._dot.setStyleSheet(
            f"background-color: {color}; border-radius: 4px; "
            f"min-width: 8px; max-width: 8px; min-height: 8px; max-height: 8px;"
        )
        self._name.setText(str(row.get("name") or self.key))
        unit = str(row.get("unit") or "").strip()
        self._unit.setText(unit)
        self._unit.setVisible(bool(unit))

        dec = row.get("decimals")
        dec_i = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None

        def _fv(v, *, signed: bool = False) -> str:
            if v is None or not _finite(v):
                return "—"
            if dec_i is not None:
                return f"{float(v):+.{dec_i}f}" if signed else f"{float(v):.{dec_i}f}"
            if signed:
                s = "+" if float(v) > 0 else ""
                return f"{s}{_fmt_num(v, 4)}"
            return _fmt_num(v, 4)

        if show_hover:
            hv = row.get("hover_val")
            self._val_a.setText(_fv(hv))
            self._val_b.setText("—")
            self._val_d.setText("—")
        else:
            va = row.get("val_a")
            vb = row.get("val_b")
            vd = row.get("delta")
            self._val_a.setText(_fv(va))
            self._val_b.setText(_fv(vb))
            self._val_d.setText(_fv(vd, signed=True))

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit(self.key)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit("")
        super().leaveEvent(event)


class CursorReadoutDrawer(QWidget):
    """右侧 A/B 游标结构化读数面板（适配 ~304px SlideDrawer，展示全部可见信号）。"""

    row_hovered = Signal(str)
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cursorReadoutDrawer")
        self._rows: dict[str, _CursorReadoutRow] = {}
        self._row_order: list[str] = []
        self._last_payload: dict = {}
        self._dirty: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        # 顶部 Δt / 频率摘要卡片
        self._summary_card = QFrame(self)
        self._summary_card.setObjectName("cursorSummaryCard")
        s_lay = QVBoxLayout(self._summary_card)
        s_lay.setContentsMargins(10, 8, 10, 8)
        s_lay.setSpacing(4)

        s_top = QHBoxLayout()
        s_top.setContentsMargins(0, 0, 0, 0)
        s_top.setSpacing(6)
        self._lbl_dt = QLabel("点击波形放置 A / B 游标", self._summary_card)
        self._lbl_dt.setObjectName("cursorDtValue")
        s_top.addWidget(self._lbl_dt, 1)

        self._lbl_freq = QLabel("", self._summary_card)
        self._lbl_freq.setObjectName("cursorFreqValue")
        self._lbl_freq.setVisible(False)
        s_top.addWidget(self._lbl_freq, 0)

        self._btn_clear = QToolButton(self._summary_card)
        self._btn_clear.setObjectName("cursorClearBtn")
        self._btn_clear.setText("清除")
        self._btn_clear.setVisible(False)
        self._btn_clear.clicked.connect(self.clear_requested.emit)
        s_top.addWidget(self._btn_clear, 0)
        s_lay.addLayout(s_top)

        self._lbl_ab_meta = QLabel("", self._summary_card)
        self._lbl_ab_meta.setObjectName("cursorAbMeta")
        self._lbl_ab_meta.setVisible(False)
        s_lay.addWidget(self._lbl_ab_meta)
        outer.addWidget(self._summary_card, 0)

        # 表头：A · <tA> / B · <tB> / Δ
        self._hdr = QFrame(self)
        self._hdr.setObjectName("cursorTableHeader")
        h_lay = QHBoxLayout(self._hdr)
        h_lay.setContentsMargins(24, 4, 10, 4)
        h_lay.setSpacing(6)
        self._col_a = QLabel("A", self._hdr)
        self._col_b = QLabel("B", self._hdr)
        self._col_d = QLabel("Δ", self._hdr)
        for lbl in (self._col_a, self._col_b, self._col_d):
            lbl.setObjectName("cursorColHeader")
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            h_lay.addWidget(lbl, 1)
        outer.addWidget(self._hdr, 0)

        # 可滚动读数表体
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("cursorTableScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._body = QWidget(self._scroll)
        self._body.setObjectName("cursorTableBody")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(2)
        self._empty_lbl = QLabel("暂无可见信号", self._body)
        self._empty_lbl.setObjectName("cursorEmptyLabel")
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setVisible(False)
        self._body_layout.addWidget(self._empty_lbl)
        self._body_layout.addStretch(1)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll, 1)

        self.apply_theme()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self._dirty:
            self._dirty = False
            self._apply_rows(self._last_payload)

    def update_data(self, payload: dict) -> None:
        self._last_payload = dict(payload or {})
        ca = self._last_payload.get("cursor_a")
        cb = self._last_payload.get("cursor_b")
        dt = self._last_payload.get("dt")
        freq = self._last_payload.get("freq_hz")
        hover_t = self._last_payload.get("hover_t")
        fmt = str(self._last_payload.get("time_format") or "relative_s")
        t_min_str = str(self._last_payload.get("t_min_str") or "")
        raw_min = float(self._last_payload.get("raw_min") or 0.0)

        def _fmt_t(val: float | None) -> str:
            if val is None or not _finite(val):
                return "—"
            return format_tick_time(float(val), fmt, t_min_str or None, decimals=3, raw_min=raw_min)

        has_a = ca is not None and _finite(ca)
        has_b = cb is not None and _finite(cb)
        if has_a and has_b and dt is not None and _finite(dt):
            dt_text = _format_delta_time(float(dt))
            self._lbl_dt.setText(f"Δt  {dt_text}")
            if freq is not None and _finite(freq):
                f_val = float(freq)
                self._lbl_freq.setText(f"{f_val:.3f} Hz" if f_val < 100.0 else f"{f_val:.1f} Hz")
                self._lbl_freq.setVisible(True)
            else:
                self._lbl_freq.setVisible(False)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setText(f"A {_fmt_t(ca)}  →  B {_fmt_t(cb)}")
            self._lbl_ab_meta.setVisible(True)
            self._col_a.setText(f"A · {_fmt_t(ca)}")
            self._col_b.setText(f"B · {_fmt_t(cb)}")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        elif has_a:
            self._lbl_dt.setText(f"A · {_fmt_t(ca)}")
            self._lbl_freq.setText("点击放置 B")
            self._lbl_freq.setVisible(True)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setVisible(False)
            self._col_a.setText(f"A · {_fmt_t(ca)}")
            self._col_b.setText("B · —")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        elif has_b:
            self._lbl_dt.setText(f"B · {_fmt_t(cb)}")
            self._lbl_freq.setText("点击放置 A")
            self._lbl_freq.setVisible(True)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setVisible(False)
            self._col_a.setText("A · —")
            self._col_b.setText(f"B · {_fmt_t(cb)}")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        else:
            self._lbl_dt.setText("点击波形放置 A / B 游标")
            self._lbl_freq.setVisible(False)
            self._btn_clear.setVisible(False)
            if hover_t is not None and _finite(hover_t):
                self._lbl_ab_meta.setText(f"当前光标 t = {_fmt_t(hover_t)}")
                self._lbl_ab_meta.setVisible(True)
                self._col_a.setText(f"光标 · {_fmt_t(hover_t)}")
            else:
                self._lbl_ab_meta.setVisible(False)
                self._col_a.setText("A")
            self._col_b.setText("B")
            self._col_d.setText("Δ")
            self._last_show_hover = (hover_t is not None and _finite(hover_t))

        if self.parentWidget() is not None and not self.isVisible():
            self._dirty = True
            return
        self._dirty = False
        self._apply_rows(self._last_payload)

    def _apply_rows(self, payload: dict) -> None:
        rows = list(payload.get("rows") or [])
        show_hover = bool(getattr(self, "_last_show_hover", False))
        keys = [str(r.get("key") or "") for r in rows if r.get("key")]
        if keys != self._row_order:
            self._rebuild_rows(keys)
        self._empty_lbl.setVisible(not keys)
        for item in rows:
            key = str(item.get("key") or "")
            widget = self._rows.get(key)
            if widget is not None:
                widget.update_row(item, show_hover=show_hover)

    def _rebuild_rows(self, keys: list[str]) -> None:
        for old in self._rows.values():
            self._body_layout.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        self._rows.clear()
        self._row_order = list(keys)
        for idx, key in enumerate(self._row_order):
            row = _CursorReadoutRow(key, self._body)
            row.hovered.connect(self.row_hovered.emit)
            # 插入到 empty_lbl 之后、stretch 之前
            self._body_layout.insertWidget(idx + 1, row)
            self._rows[key] = row

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.setStyleSheet(
            f"QWidget#cursorReadoutDrawer {{ background: {pal.surface}; }}"
            f"QFrame#cursorSummaryCard {{ background: {pal.surface_header}; "
            f"border: 1px solid {pal.border}; border-radius: 8px; }}"
            f"QLabel#cursorDtValue {{ color: {pal.text_primary}; font-size: 13px; font-weight: 700; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorFreqValue {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorAbMeta {{ color: {pal.text_secondary}; font-size: 11px; "
            f"font-family: {mono}; }}"
            f"QToolButton#cursorClearBtn {{ color: {pal.text_secondary}; background: transparent; "
            f"border: 1px solid {pal.border}; border-radius: 4px; padding: 1px 6px; font-size: 11px; }}"
            f"QToolButton#cursorClearBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; "
            f"border-color: {pal.border_hover}; }}"
            f"QFrame#cursorTableHeader {{ border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#cursorColHeader {{ color: {pal.text_muted}; font-size: 10px; font-weight: 600; "
            f"font-family: {mono}; }}"
            f"QScrollArea#cursorTableScroll, QWidget#cursorTableBody {{ background: transparent; }}"
            f"QFrame#cursorReadoutRow {{ background: transparent; border-radius: 6px; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QFrame#cursorReadoutRow:hover {{ background: {pal.row_hover}; }}"
            f"QLabel#cursorRowName {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
            f"QLabel#cursorRowUnit {{ color: {pal.text_muted}; font-size: 11px; }}"
            f"QLabel#cursorVal {{ color: {pal.text_secondary}; font-size: 11px; font-family: {mono}; }}"
            f"QLabel#cursorDelta {{ color: {pal.accent}; font-size: 11px; font-weight: 600; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorEmptyLabel {{ color: {pal.text_muted}; font-size: 12px; padding: 24px 8px; }}"
        )
        if self._last_payload:
            self.update_data(self._last_payload)


# ---------------------------------------------------------------------------
# 新增组件 3：ChartStyleDrawer（Excel 式右侧曲线与图表样式抽屉）
# ---------------------------------------------------------------------------
class ChartStyleDrawer(QWidget):
    """右侧曲线与图表格式设置面板（目标曲线 / 配色 / 线型 / 线宽 / Y 轴 / 时间轴）。"""

    color_changed = Signal(str, str)
    line_style_changed = Signal(str, str)
    pen_style_changed = Signal(str, str)
    line_width_changed = Signal(str, float)
    palette_changed = Signal(str, bool)
    mean_toggled = Signal(bool)
    y_range_changed = Signal(str, object, object)
    outlier_filter_changed = Signal(str, object)
    time_format_changed = Signal(str)
    minimap_toggled = Signal(bool)
    target_changed = Signal(str)

    def __init__(self, *, time_choices: list[tuple[str, str]] | None = None,
                 include_global: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chartStyleDrawer")
        self._series_items: list[dict] = []
        self._series_by_key: dict[str, dict] = {}
        self._selected_key: str | None = None
        self._time_choices = list(time_choices or TIME_FORMAT_CHOICES)
        self._include_global = bool(include_global)
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._pending_palette_id: str | None = None
        self._recent_colors: list[str] = []
        self._guard = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setObjectName("chartStyleScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll = scroll
        outer.addWidget(scroll, 1)

        body = QWidget(scroll)
        body.setObjectName("chartStyleBody")
        body.setMinimumWidth(0)
        self._body = body
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 10, 12, 14)
        lay.setSpacing(9)

        # ---- Section 0: 配色方案（多风格学术/统计/多信号色板） ----
        pal_hdr = QHBoxLayout()
        pal_hdr.setContentsMargins(0, 0, 0, 0)
        pal_hdr.setSpacing(6)
        sec_pal = QLabel("配色方案", body)
        sec_pal.setObjectName("drawerSectionTitle")
        pal_hdr.addWidget(sec_pal, 0)
        pal_hdr.addStretch(1)
        self._btn_recolor_all = QToolButton(body)
        self._btn_recolor_all.setObjectName("styleCustomColorBtn")
        self._btn_recolor_all.setText("重绘全部")
        self._btn_recolor_all.setFixedHeight(21)
        self._btn_recolor_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_recolor_all.setToolTip("使用当前配色方案重新着色所有已有曲线（信号多时自动组合虚线/点划线）")
        self._btn_recolor_all.clicked.connect(self._on_recolor_all_clicked)
        pal_hdr.addWidget(self._btn_recolor_all, 0)
        lay.addLayout(pal_hdr)

        self.combo_palette = QComboBox(body)
        self.combo_palette.setObjectName("styleTargetCombo")
        self.combo_palette.setIconSize(QSize(56, 12))
        self.combo_palette.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_palette.setMinimumContentsLength(8)
        self.combo_palette.setMinimumWidth(0)
        self.combo_palette.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_palette_choices()
        self.combo_palette.currentIndexChanged.connect(self._on_palette_combo_changed)
        lay.addWidget(self.combo_palette)

        # 切换配色后的轻量内联选择条：「重绘全部信号」 / 「仅用于新加入」
        self._palette_apply_bar = QFrame(body)
        self._palette_apply_bar.setObjectName("paletteApplyBar")
        pa_lay = QHBoxLayout(self._palette_apply_bar)
        pa_lay.setContentsMargins(6, 4, 6, 4)
        pa_lay.setSpacing(4)
        self._lbl_pal_apply = QLabel("应用到：", self._palette_apply_bar)
        self._lbl_pal_apply.setObjectName("styleFieldLabel")
        pa_lay.addWidget(self._lbl_pal_apply, 0)
        self._btn_pal_apply_all = QToolButton(self._palette_apply_bar)
        self._btn_pal_apply_all.setObjectName("styleCustomColorBtn")
        self._btn_pal_apply_all.setText("全部信号")
        self._btn_pal_apply_all.setFixedHeight(22)
        self._btn_pal_apply_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pal_apply_all.clicked.connect(lambda: self._commit_pending_palette(True))
        pa_lay.addWidget(self._btn_pal_apply_all, 1)
        self._btn_pal_apply_new = QToolButton(self._palette_apply_bar)
        self._btn_pal_apply_new.setObjectName("styleCustomColorBtn")
        self._btn_pal_apply_new.setText("仅新信号")
        self._btn_pal_apply_new.setFixedHeight(22)
        self._btn_pal_apply_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pal_apply_new.clicked.connect(lambda: self._commit_pending_palette(False))
        pa_lay.addWidget(self._btn_pal_apply_new, 1)
        self._palette_apply_bar.setVisible(False)
        lay.addWidget(self._palette_apply_bar)

        lay.addWidget(self._make_divider(body))

        # ---- Section 1: 当前选中曲线 ----
        sec1 = QLabel("当前选中曲线", body)
        sec1.setObjectName("drawerSectionTitle")
        lay.addWidget(sec1)

        self.combo_target = QComboBox(body)
        self.combo_target.setObjectName("styleTargetCombo")
        self.combo_target.setIconSize(QSize(10, 10))
        self.combo_target.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_target.setMinimumContentsLength(8)
        self.combo_target.setMinimumWidth(0)
        self.combo_target.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_target.currentIndexChanged.connect(self._on_target_index_changed)
        lay.addWidget(self.combo_target)

        # 颜色色板（动态展示当前配色方案的全部颜色，支持 8~64 色滚动 + 最近使用 + 自定义取色）
        col_hdr = QHBoxLayout()
        col_hdr.setContentsMargins(0, 0, 0, 0)
        col_hdr.setSpacing(6)
        lbl_col = QLabel("曲线颜色", body)
        lbl_col.setObjectName("styleFieldLabel")
        col_hdr.addWidget(lbl_col, 0)
        self._lbl_pal_count = QLabel("", body)
        self._lbl_pal_count.setObjectName("styleOutlierHint")
        col_hdr.addWidget(self._lbl_pal_count, 0)
        col_hdr.addStretch(1)
        self._btn_custom_color = QToolButton(body)
        self._btn_custom_color.setObjectName("styleCustomColorBtn")
        self._btn_custom_color.setText("自定义…")
        self._btn_custom_color.setFixedHeight(22)
        self._btn_custom_color.setToolTip("打开取色器选择自定义曲线颜色")
        self._btn_custom_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_custom_color.clicked.connect(self._on_pick_custom_color)
        col_hdr.addWidget(self._btn_custom_color, 0)
        lay.addLayout(col_hdr)

        self._swatch_scroll = QScrollArea(body)
        self._swatch_scroll.setObjectName("styleSwatchScroll")
        self._swatch_scroll.setWidgetResizable(True)
        self._swatch_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._swatch_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._swatch_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._swatch_wrap = QWidget(self._swatch_scroll)
        self._swatch_wrap.setMinimumWidth(0)
        self._swatch_grid = QGridLayout(self._swatch_wrap)
        self._swatch_grid.setContentsMargins(2, 4, 2, 4)
        self._swatch_grid.setHorizontalSpacing(5)
        self._swatch_grid.setVerticalSpacing(5)
        self._swatch_scroll.setWidget(self._swatch_wrap)
        self._swatch_buttons: list[tuple[QToolButton, str]] = []
        lay.addWidget(self._swatch_scroll)

        # 最近自定义颜色行（默认隐藏，选过自定义颜色后出现）
        self._recent_wrap = QWidget(body)
        rec_v = QVBoxLayout(self._recent_wrap)
        rec_v.setContentsMargins(0, 0, 0, 0)
        rec_v.setSpacing(3)
        lbl_rec = QLabel("最近使用", self._recent_wrap)
        lbl_rec.setObjectName("styleOutlierHint")
        rec_v.addWidget(lbl_rec)
        self._recent_row = QHBoxLayout()
        self._recent_row.setContentsMargins(2, 0, 2, 0)
        self._recent_row.setSpacing(5)
        rec_v.addLayout(self._recent_row)
        self._recent_buttons: list[tuple[QToolButton, str]] = []
        self._recent_wrap.setVisible(False)
        lay.addWidget(self._recent_wrap)

        self._rebuild_swatches()

        # 线型分段按钮：折线 | 阶梯 | 散点
        lbl_ls = QLabel("绘制方式", body)
        lbl_ls.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_ls)

        seg_frame = QFrame(body)
        seg_frame.setObjectName("styleSegGroup")
        seg_row = QHBoxLayout(seg_frame)
        seg_row.setContentsMargins(2, 2, 2, 2)
        seg_row.setSpacing(2)
        self._line_style_btns: dict[str, QToolButton] = {}
        for short_label, value in (("折线", "line"), ("阶梯", "step"), ("散点", "scatter")):
            b = QToolButton(seg_frame)
            b.setObjectName("styleSegBtn")
            b.setText(short_label)
            b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(26)
            b.clicked.connect(lambda _c=False, v=value: self._on_line_style_clicked(v))
            seg_row.addWidget(b, 1)
            self._line_style_btns[value] = b
        lay.addWidget(seg_frame)

        # 线条样式分段按钮：实线 | 虚线 | 点划线 | 点线
        lbl_ps = QLabel("线条样式", body)
        lbl_ps.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_ps)

        pen_frame = QFrame(body)
        pen_frame.setObjectName("styleSegGroup")
        pen_row = QHBoxLayout(pen_frame)
        pen_row.setContentsMargins(2, 2, 2, 2)
        pen_row.setSpacing(2)
        self._pen_style_btns: dict[str, QToolButton] = {}
        for short_label, value in (("实线", "solid"), ("虚线", "dash"), ("点划线", "dashdot"), ("点线", "dot")):
            b = QToolButton(pen_frame)
            b.setObjectName("styleSegBtn")
            b.setText(short_label)
            b.setCheckable(True)
            b.setChecked(value == "solid")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, v=value: self._on_pen_style_clicked(v))
            pen_row.addWidget(b, 1)
            self._pen_style_btns[value] = b
        lay.addWidget(pen_frame)

        # 线宽滑条（1.0 - 3.5 px）
        lw_hdr = QHBoxLayout()
        lw_hdr.setContentsMargins(0, 0, 0, 0)
        lbl_lw = QLabel("线宽", body)
        lbl_lw.setObjectName("styleFieldLabel")
        lw_hdr.addWidget(lbl_lw)
        lw_hdr.addStretch(1)
        self._lbl_lw_val = QLabel("1.5 px", body)
        self._lbl_lw_val.setObjectName("styleMonoVal")
        lw_hdr.addWidget(self._lbl_lw_val)
        lay.addLayout(lw_hdr)

        self.slider_width = QSlider(Qt.Orientation.Horizontal, body)
        self.slider_width.setObjectName("styleWidthSlider")
        self.slider_width.setMinimumWidth(0)
        self.slider_width.setFixedHeight(22)
        self.slider_width.setRange(10, 35)  # 1.0 .. 3.5 px
        self.slider_width.setSingleStep(1)
        self.slider_width.setPageStep(5)
        self.slider_width.setValue(15)
        self.slider_width.valueChanged.connect(self._on_width_slider_changed)
        lay.addWidget(self.slider_width)

        lay.addWidget(self._make_divider(body))

        # ---- Section 2: 该曲线 Y 轴量程 ----
        sec2 = QLabel("曲线 Y 轴范围", body)
        sec2.setObjectName("drawerSectionTitle")
        lay.addWidget(sec2)

        self.chk_y_auto = QCheckBox("自动适配", body)
        self.chk_y_auto.setChecked(True)
        self.chk_y_auto.toggled.connect(self._on_y_auto_toggled)
        lay.addWidget(self.chk_y_auto)

        self._y_manual_wrap = QWidget(body)
        self._y_manual_wrap.setMinimumWidth(0)
        y_grid = QGridLayout(self._y_manual_wrap)
        y_grid.setContentsMargins(0, 2, 0, 0)
        y_grid.setHorizontalSpacing(8)
        y_grid.setVerticalSpacing(4)
        lbl_ymin = QLabel("最小值", self._y_manual_wrap)
        lbl_ymin.setObjectName("styleFieldLabel")
        lbl_ymax = QLabel("最大值", self._y_manual_wrap)
        lbl_ymax.setObjectName("styleFieldLabel")
        self.edit_y_min = QLineEdit(self._y_manual_wrap)
        self.edit_y_min.setObjectName("styleNumInput")
        self.edit_y_min.setMinimumWidth(0)
        self.edit_y_max = QLineEdit(self._y_manual_wrap)
        self.edit_y_max.setObjectName("styleNumInput")
        self.edit_y_max.setMinimumWidth(0)
        for edit in (self.edit_y_min, self.edit_y_max):
            val = QDoubleValidator(edit)
            val.setNotation(QDoubleValidator.Notation.StandardNotation)
            edit.setValidator(val)
            edit.editingFinished.connect(self._apply_manual_y_range)
            edit.returnPressed.connect(self._apply_manual_y_range)
        y_grid.addWidget(lbl_ymin, 0, 0)
        y_grid.addWidget(lbl_ymax, 0, 1)
        y_grid.addWidget(self.edit_y_min, 1, 0)
        y_grid.addWidget(self.edit_y_max, 1, 1)
        y_grid.setColumnStretch(0, 1)
        y_grid.setColumnStretch(1, 1)
        self._y_manual_wrap.setVisible(False)
        lay.addWidget(self._y_manual_wrap)

        lay.addWidget(self._make_divider(body))

        # ---- Section 3: 按信号异常值剔除（可手动调阈值） ----
        sec_out = QLabel("异常值剔除", body)
        sec_out.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_out)

        out_seg = QFrame(body)
        out_seg.setObjectName("styleSegGroup")
        out_row = QHBoxLayout(out_seg)
        out_row.setContentsMargins(2, 2, 2, 2)
        out_row.setSpacing(2)
        self._outlier_mode_btns: dict[str, QToolButton] = {}
        for short_lbl, mode_val, tip in (
            ("关闭", "off", "不过滤，保留全部原始采样"),
            ("区间", "range", "设定有效数值上下限，剔除超界错误码/失效值"),
            ("尖峰", "spike", "按 5 点局部中值偏离 Δy 剔除单/双帧突变毛刺（保留真实阶跃）"),
            ("离群", "mad", "按鲁棒中位数 ± k×MAD 自动剔除统计离群点"),
        ):
            b = QToolButton(out_seg)
            b.setObjectName("styleSegBtn")
            b.setText(short_lbl)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setChecked(mode_val == "off")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, m=mode_val: self._on_outlier_mode_clicked(m))
            out_row.addWidget(b, 1)
            self._outlier_mode_btns[mode_val] = b
        lay.addWidget(out_seg)

        # (a) 有效区间上下限
        self._out_range_wrap = QWidget(body)
        self._out_range_wrap.setMinimumWidth(0)
        or_grid = QGridLayout(self._out_range_wrap)
        or_grid.setContentsMargins(0, 2, 0, 0)
        or_grid.setHorizontalSpacing(6)
        or_grid.setVerticalSpacing(4)
        lbl_omin = QLabel("下限 (≥)", self._out_range_wrap)
        lbl_omin.setObjectName("styleFieldLabel")
        lbl_omax = QLabel("上限 (≤)", self._out_range_wrap)
        lbl_omax.setObjectName("styleFieldLabel")
        self.edit_out_min = QLineEdit(self._out_range_wrap)
        self.edit_out_min.setObjectName("styleNumInput")
        self.edit_out_min.setPlaceholderText("不限")
        self.edit_out_min.setMinimumWidth(0)
        self.edit_out_max = QLineEdit(self._out_range_wrap)
        self.edit_out_max.setObjectName("styleNumInput")
        self.edit_out_max.setPlaceholderText("不限")
        self.edit_out_max.setMinimumWidth(0)
        for edit in (self.edit_out_min, self.edit_out_max):
            val = QDoubleValidator(edit)
            val.setNotation(QDoubleValidator.Notation.StandardNotation)
            edit.setValidator(val)
            edit.returnPressed.connect(self._apply_outlier_range)
        self.btn_out_range_apply = QToolButton(self._out_range_wrap)
        self.btn_out_range_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_range_apply.setText("应用")
        self.btn_out_range_apply.setFixedHeight(24)
        self.btn_out_range_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_range_apply.clicked.connect(self._apply_outlier_range)
        or_grid.addWidget(lbl_omin, 0, 0)
        or_grid.addWidget(lbl_omax, 0, 1)
        or_grid.addWidget(self.edit_out_min, 1, 0)
        or_grid.addWidget(self.edit_out_max, 1, 1)
        or_grid.addWidget(self.btn_out_range_apply, 1, 2)
        or_grid.setColumnStretch(0, 1)
        or_grid.setColumnStretch(1, 1)
        self._out_range_wrap.setVisible(False)
        lay.addWidget(self._out_range_wrap)

        # (b) 尖峰突变阈值 Δy
        self._out_spike_wrap = QWidget(body)
        self._out_spike_wrap.setMinimumWidth(0)
        os_lay = QVBoxLayout(self._out_spike_wrap)
        os_lay.setContentsMargins(0, 2, 0, 0)
        os_lay.setSpacing(4)
        os_row = QHBoxLayout()
        os_row.setContentsMargins(0, 0, 0, 0)
        os_row.setSpacing(6)
        lbl_spk = QLabel("跳变阈值 Δy", self._out_spike_wrap)
        lbl_spk.setObjectName("styleFieldLabel")
        self.edit_out_spike = QLineEdit(self._out_spike_wrap)
        self.edit_out_spike.setObjectName("styleNumInput")
        self.edit_out_spike.setPlaceholderText("例如 20")
        self.edit_out_spike.setMinimumWidth(0)
        spk_val = QDoubleValidator(1e-9, 1e18, 6, self.edit_out_spike)
        spk_val.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_out_spike.setValidator(spk_val)
        self.edit_out_spike.returnPressed.connect(self._apply_outlier_spike)
        self.btn_out_spike_apply = QToolButton(self._out_spike_wrap)
        self.btn_out_spike_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_spike_apply.setText("应用")
        self.btn_out_spike_apply.setFixedHeight(24)
        self.btn_out_spike_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_spike_apply.clicked.connect(self._apply_outlier_spike)
        os_row.addWidget(lbl_spk, 0)
        os_row.addWidget(self.edit_out_spike, 1)
        os_row.addWidget(self.btn_out_spike_apply, 0)
        os_lay.addLayout(os_row)
        lbl_spk_hint = QLabel("偏离 5 点局部中值超过 Δy 视为尖峰，保留真实阶跃", self._out_spike_wrap)
        lbl_spk_hint.setObjectName("styleOutlierHint")
        lbl_spk_hint.setWordWrap(True)
        os_lay.addWidget(lbl_spk_hint)
        self._out_spike_wrap.setVisible(False)
        lay.addWidget(self._out_spike_wrap)

        # (c) 统计离群 MAD 倍数 k（滑条 + 手动精确输入）
        self._out_mad_wrap = QWidget(body)
        self._out_mad_wrap.setMinimumWidth(0)
        om_lay = QVBoxLayout(self._out_mad_wrap)
        om_lay.setContentsMargins(0, 2, 0, 0)
        om_lay.setSpacing(4)
        om_hdr = QHBoxLayout()
        om_hdr.setContentsMargins(0, 0, 0, 0)
        om_hdr.setSpacing(6)
        lbl_mad = QLabel("阈值倍数 k", self._out_mad_wrap)
        lbl_mad.setObjectName("styleFieldLabel")
        om_hdr.addWidget(lbl_mad, 0)
        om_hdr.addStretch(1)
        self._lbl_mad_val = QLabel("3.5 × MAD", self._out_mad_wrap)
        self._lbl_mad_val.setObjectName("styleMonoVal")
        om_hdr.addWidget(self._lbl_mad_val, 0)
        om_lay.addLayout(om_hdr)

        self.slider_out_mad = QSlider(Qt.Orientation.Horizontal, self._out_mad_wrap)
        self.slider_out_mad.setObjectName("styleWidthSlider")
        self.slider_out_mad.setMinimumWidth(0)
        self.slider_out_mad.setFixedHeight(22)
        self.slider_out_mad.setRange(5, 150)  # 0.5 .. 15.0
        self.slider_out_mad.setSingleStep(5)
        self.slider_out_mad.setPageStep(10)
        self.slider_out_mad.setValue(35)
        self.slider_out_mad.valueChanged.connect(self._on_mad_slider_changed)
        om_lay.addWidget(self.slider_out_mad)

        om_in = QHBoxLayout()
        om_in.setContentsMargins(0, 0, 0, 0)
        om_in.setSpacing(6)
        self.edit_out_mad = QLineEdit(self._out_mad_wrap)
        self.edit_out_mad.setObjectName("styleNumInput")
        self.edit_out_mad.setText("3.5")
        self.edit_out_mad.setMinimumWidth(0)
        mad_val = QDoubleValidator(0.1, 1000.0, 3, self.edit_out_mad)
        mad_val.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_out_mad.setValidator(mad_val)
        self.edit_out_mad.returnPressed.connect(self._apply_outlier_mad_from_edit)
        self.btn_out_mad_apply = QToolButton(self._out_mad_wrap)
        self.btn_out_mad_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_mad_apply.setText("应用")
        self.btn_out_mad_apply.setFixedHeight(24)
        self.btn_out_mad_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_mad_apply.clicked.connect(self._apply_outlier_mad_from_edit)
        om_in.addWidget(self.edit_out_mad, 1)
        om_in.addWidget(self.btn_out_mad_apply, 0)
        om_lay.addLayout(om_in)
        self._out_mad_wrap.setVisible(False)
        lay.addWidget(self._out_mad_wrap)

        self._mad_debounce = QTimer(self)
        self._mad_debounce.setSingleShot(True)
        self._mad_debounce.setInterval(140)
        self._mad_debounce.timeout.connect(self._emit_outlier_mad_slider)

        self._lbl_outlier_status = QLabel("", body)
        self._lbl_outlier_status.setObjectName("styleOutlierStatus")
        self._lbl_outlier_status.setWordWrap(True)
        self._lbl_outlier_status.setVisible(False)
        lay.addWidget(self._lbl_outlier_status)

        # ---- 可选全局控件（已迁移至右侧平级「坐标轴与视图」栏，仅在 include_global=True 时展示） ----
        self._global_wrap = QWidget(body)
        g_lay = QVBoxLayout(self._global_wrap)
        g_lay.setContentsMargins(0, 4, 0, 0)
        g_lay.setSpacing(8)
        g_lay.addWidget(self._make_divider(self._global_wrap))
        sec3 = QLabel("全局显示与时间轴", self._global_wrap)
        sec3.setObjectName("drawerSectionTitle")
        g_lay.addWidget(sec3)

        self.chk_mean = QCheckBox("叠加均值线", self._global_wrap)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(self._on_mean_toggled)
        g_lay.addWidget(self.chk_mean)

        lbl_tf = QLabel("时间口径", self._global_wrap)
        lbl_tf.setObjectName("styleFieldLabel")
        g_lay.addWidget(lbl_tf)

        self.combo_time = QComboBox(self._global_wrap)
        self.combo_time.setObjectName("styleTimeCombo")
        self.combo_time.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_time.setMinimumContentsLength(8)
        self.combo_time.setMinimumWidth(0)
        self.combo_time.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_time_choices()
        self.combo_time.currentIndexChanged.connect(self._on_time_combo_changed)
        g_lay.addWidget(self.combo_time)

        self.chk_minimap = QCheckBox("概览缩略条", self._global_wrap)
        self.chk_minimap.setChecked(False)
        self.chk_minimap.toggled.connect(self._on_minimap_toggled)
        g_lay.addWidget(self.chk_minimap)

        self._global_wrap.setVisible(self._include_global)
        lay.addWidget(self._global_wrap)

        lay.addStretch(1)
        scroll.setWidget(body)
        self.apply_theme()
        self._sync_controls_enabled()

    @staticmethod
    def _make_divider(parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setObjectName("drawerDivider")
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        return line

    def _populate_palette_choices(self) -> None:
        self._guard = True
        try:
            mode = theme_tokens.get_mode()
            self.combo_palette.clear()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                label = f"[{spec.category}] {spec.name}"
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=56, height=12)
                self.combo_palette.addItem(icon, label, spec.id)
                self.combo_palette.setItemData(idx, spec.description or label, Qt.ItemDataRole.ToolTipRole)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def set_palette_id(self, palette_id: str) -> None:
        spec = color_palettes.get_palette(palette_id)
        if spec.id == self._palette_id:
            return
        self._palette_id = spec.id
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self._guard = True
        try:
            for idx in range(self.combo_palette.count()):
                if self.combo_palette.itemData(idx) == spec.id:
                    self.combo_palette.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False
        self._rebuild_swatches()
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")

    def _on_palette_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if not pid:
            return
        spec = color_palettes.get_palette(pid)
        self._palette_id = spec.id
        self._rebuild_swatches()
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")
        if self._series_items:
            self._pending_palette_id = spec.id
            self._lbl_pal_apply.setText(f"{spec.name}：")
            self._palette_apply_bar.setVisible(True)
        else:
            self._pending_palette_id = None
            self._palette_apply_bar.setVisible(False)
            self.palette_changed.emit(spec.id, False)

    def _commit_pending_palette(self, recolor_all: bool) -> None:
        pid = self._pending_palette_id or self._palette_id
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self.palette_changed.emit(pid, bool(recolor_all))

    def _on_recolor_all_clicked(self) -> None:
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self.palette_changed.emit(self._palette_id, True)

    def _rebuild_swatches(self) -> None:
        while self._swatch_grid.count() > 0:
            it = self._swatch_grid.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.deleteLater()
        self._swatch_buttons.clear()
        colors = color_palettes.palette_colors(self._palette_id, theme_tokens.get_mode())
        self._lbl_pal_count.setText(f"（{len(colors)} 色）")
        cols = 8 if len(colors) > 12 else 6
        sw = 20 if cols == 8 else 22
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        for idx, hex_col in enumerate(colors):
            btn = QToolButton(self._swatch_wrap)
            btn.setObjectName("styleColorSwatch")
            btn.setFixedSize(sw, sw)
            btn.setAutoRaise(False)
            btn.setEnabled(has_target)
            btn.setToolTip(hex_col)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, i=idx: self._on_swatch_clicked(i))
            row_i, col_i = idx // cols, idx % cols
            self._swatch_grid.addWidget(btn, row_i, col_i)
            self._swatch_grid.setRowMinimumHeight(row_i, sw + 2)
            self._swatch_buttons.append((btn, hex_col))
        self._swatch_grid.setColumnStretch(cols, 1)
        rows = max(1, (len(colors) + cols - 1) // cols)
        natural_h = rows * (sw + 5) + 10
        self._swatch_scroll.setFixedHeight(min(116, natural_h))

    def _add_recent_color(self, hex_col: str) -> None:
        norm = str(hex_col or "").strip().upper()
        if not QColor(norm).isValid():
            return
        self._recent_colors = [norm, *[c for c in self._recent_colors if c != norm]][:8]
        self._rebuild_recent_colors()

    def _rebuild_recent_colors(self) -> None:
        while self._recent_row.count() > 0:
            it = self._recent_row.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.deleteLater()
        self._recent_buttons.clear()
        if not self._recent_colors:
            self._recent_wrap.setVisible(False)
            return
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        for hx in self._recent_colors:
            btn = QToolButton(self._recent_wrap)
            btn.setObjectName("styleColorSwatch")
            btn.setFixedSize(20, 20)
            btn.setEnabled(has_target)
            btn.setToolTip(f"最近使用：{hx}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, c=hx: self._on_recent_color_clicked(c))
            self._recent_row.addWidget(btn, 0)
            self._recent_buttons.append((btn, hx))
        self._recent_row.addStretch(1)
        self._recent_wrap.setVisible(True)
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")

    def _on_recent_color_clicked(self, hex_col: str) -> None:
        if self._guard or not self._selected_key:
            return
        self.sync_series_state(self._selected_key, color=hex_col)
        self.color_changed.emit(self._selected_key, hex_col)

    def _populate_time_choices(self) -> None:
        self._guard = True
        try:
            self.combo_time.clear()
            for label, value in self._time_choices:
                self.combo_time.addItem(label, value)
        finally:
            self._guard = False

    def set_time_choices(self, choices: list[tuple[str, str]]) -> None:
        current = self.combo_time.currentData()
        self._time_choices = list(choices or TIME_FORMAT_CHOICES)
        self._populate_time_choices()
        if current:
            self.set_global_state(time_format=str(current))

    def set_series_list(self, series_items: list[dict],
                        selected_key: str | None = None) -> None:
        self._series_items = [dict(item) for item in (series_items or [])]
        self._series_by_key = {str(item["key"]): item for item in self._series_items if item.get("key")}
        if selected_key and selected_key in self._series_by_key:
            self._selected_key = selected_key
        elif self._selected_key not in self._series_by_key:
            self._selected_key = self._series_items[0]["key"] if self._series_items else None
        self._guard = True
        try:
            self.combo_target.clear()
            if not self._series_items:
                self.combo_target.addItem("暂无可见曲线", "")
            else:
                target_idx = 0
                for idx, item in enumerate(self._series_items):
                    key = str(item["key"])
                    name = str(item.get("name") or key)
                    unit = str(item.get("unit") or "").strip()
                    label = f"{name} [{unit}]" if unit else name
                    color = str(item.get("color") or theme_tokens.current().accent)
                    self.combo_target.addItem(_color_dot_icon(color, 10), label, key)
                    if key == self._selected_key:
                        target_idx = idx
                self.combo_target.setCurrentIndex(target_idx)
        finally:
            self._guard = False
        self._sync_controls_enabled()
        self._load_selected_into_controls()

    def select_series(self, key: str | None) -> None:
        if not key or key not in self._series_by_key:
            return
        self._selected_key = key
        self._guard = True
        try:
            for idx in range(self.combo_target.count()):
                if self.combo_target.itemData(idx) == key:
                    self.combo_target.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False
        self._load_selected_into_controls()

    def sync_series_state(self, key: str, *, color: str | None = None,
                          line_style: str | None = None,
                          pen_style: str | None = None,
                          line_width: float | None = None,
                          y_override: tuple[float, float] | None = None,
                          y_auto: tuple[float, float] | None = None,
                          update_override: bool = False,
                          outlier_filter: dict | None = None,
                          update_outlier: bool = False) -> None:
        item = self._series_by_key.get(key)
        if item is None:
            return
        if color is not None:
            item["color"] = color
            for idx in range(self.combo_target.count()):
                if self.combo_target.itemData(idx) == key:
                    self.combo_target.setItemIcon(idx, _color_dot_icon(color, 10))
                    break
        if line_style is not None:
            item["line_style"] = line_style
        if pen_style is not None:
            item["pen_style"] = pen_style
        if line_width is not None:
            item["line_width"] = float(line_width)
        if y_auto is not None:
            item["y_auto"] = y_auto
        if update_override:
            item["y_override"] = y_override
        if update_outlier:
            item["outlier_filter"] = dict(outlier_filter) if outlier_filter else None
        if key == self._selected_key:
            self._load_selected_into_controls()

    def set_global_state(self, *, show_mean: bool | None = None,
                         time_format: str | None = None,
                         minimap_visible: bool | None = None) -> None:
        self._guard = True
        try:
            if show_mean is not None:
                self.chk_mean.setChecked(bool(show_mean))
            if time_format is not None:
                for idx in range(self.combo_time.count()):
                    if self.combo_time.itemData(idx) == time_format:
                        self.combo_time.setCurrentIndex(idx)
                        break
            if minimap_visible is not None:
                self.chk_minimap.setChecked(bool(minimap_visible))
        finally:
            self._guard = False

    def _sync_controls_enabled(self) -> None:
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        self.combo_target.setEnabled(has_target)
        for btn, _c in self._swatch_buttons:
            btn.setEnabled(has_target)
        for btn, _c in self._recent_buttons:
            btn.setEnabled(has_target)
        self._btn_custom_color.setEnabled(has_target)
        for btn in self._line_style_btns.values():
            btn.setEnabled(has_target)
        for btn in self._pen_style_btns.values():
            btn.setEnabled(has_target)
        self.slider_width.setEnabled(has_target)
        self.chk_y_auto.setEnabled(has_target)
        self._y_manual_wrap.setEnabled(has_target)
        for btn in self._outlier_mode_btns.values():
            btn.setEnabled(has_target)
        self._out_range_wrap.setEnabled(has_target)
        self._out_spike_wrap.setEnabled(has_target)
        self._out_mad_wrap.setEnabled(has_target)

    def _load_selected_into_controls(self) -> None:
        item = self._series_by_key.get(self._selected_key or "")
        self._guard = True
        try:
            if item is None:
                self._refresh_swatch_styles("")
                for val, btn in self._line_style_btns.items():
                    btn.setChecked(val == "line")
                for val, btn in self._pen_style_btns.items():
                    btn.setChecked(val == "solid")
                self.slider_width.setValue(15)
                self._lbl_lw_val.setText("1.5 px")
                self.chk_y_auto.setChecked(True)
                self._y_manual_wrap.setVisible(False)
                self._set_outlier_ui_mode("off")
                self._lbl_outlier_status.setVisible(False)
                return
            color = str(item.get("color") or "")
            self._refresh_swatch_styles(color)
            ls = str(item.get("line_style") or "line")
            for val, btn in self._line_style_btns.items():
                btn.setChecked(val == ls)
            ps = str(item.get("pen_style") or "solid")
            for val, btn in self._pen_style_btns.items():
                btn.setChecked(val == ps)
            lw = max(1.0, min(3.5, float(item.get("line_width", 1.5) or 1.5)))
            self.slider_width.setValue(int(round(lw * 10)))
            self._lbl_lw_val.setText(f"{lw:.1f} px")
            y_ov = item.get("y_override")
            is_auto = (y_ov is None)
            self.chk_y_auto.setChecked(is_auto)
            self._y_manual_wrap.setVisible(not is_auto)
            lo_hi = y_ov if y_ov is not None else item.get("y_auto")
            if lo_hi and len(lo_hi) == 2:
                self.edit_y_min.setText(_fmt_num(lo_hi[0], 6))
                self.edit_y_max.setText(_fmt_num(lo_hi[1], 6))
            else:
                self.edit_y_min.setText("")
                self.edit_y_max.setText("")
            flt = item.get("outlier_filter") if isinstance(item.get("outlier_filter"), dict) else None
            mode = str(flt.get("mode") or "off") if flt else "off"
            if mode not in ("off", "range", "spike", "mad"):
                mode = "off"
            self._set_outlier_ui_mode(mode)
            if flt and mode == "range":
                lo_v = flt.get("min")
                hi_v = flt.get("max")
                self.edit_out_min.setText(_fmt_num(lo_v, 6) if _finite(lo_v) else "")
                self.edit_out_max.setText(_fmt_num(hi_v, 6) if _finite(hi_v) else "")
            elif flt and mode == "spike":
                thr = flt.get("threshold")
                self.edit_out_spike.setText(_fmt_num(thr, 6) if _finite(thr) else "")
            elif flt and mode == "mad":
                k = float(flt.get("threshold") or 3.5)
                self.slider_out_mad.setValue(max(5, min(150, int(round(k * 10.0)))))
                self._lbl_mad_val.setText(f"{k:.1f} × MAD")
                self.edit_out_mad.setText(_fmt_num(k, 3))
            self._update_outlier_status_label(flt)
        finally:
            self._guard = False

    def _refresh_swatch_styles(self, active_color: str) -> None:
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        active_norm = active_color.strip().lower()
        ring = "rgba(0, 0, 0, 0.16)" if is_light else "rgba(255, 255, 255, 0.22)"
        sel_ring = pal.text_primary
        colors = color_palettes.palette_colors(self._palette_id, pal.mode)
        for idx, (btn, _old_col) in enumerate(self._swatch_buttons):
            hex_col = colors[idx % len(colors)] if colors else _old_col
            self._swatch_buttons[idx] = (btn, hex_col)
            btn.setProperty("swatchColor", hex_col)
            btn.setToolTip(hex_col)
            is_sel = (hex_col.lower() == active_norm)
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            btn.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 0px; min-height: 0px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )
        for btn, hex_col in self._recent_buttons:
            is_sel = (hex_col.lower() == active_norm)
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            btn.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 0px; min-height: 0px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )

    def _on_target_index_changed(self, index: int) -> None:
        if self._guard:
            return
        key = str(self.combo_target.itemData(index) or "")
        if key and key in self._series_by_key:
            self._selected_key = key
            self._load_selected_into_controls()
            self.target_changed.emit(key)

    def _on_swatch_clicked(self, index: int) -> None:
        if self._guard or not self._selected_key or index >= len(self._swatch_buttons):
            return
        hex_col = self._swatch_buttons[index][1]
        self.sync_series_state(self._selected_key, color=hex_col)
        self.color_changed.emit(self._selected_key, hex_col)

    def _on_pick_custom_color(self) -> None:
        if self._guard or not self._selected_key:
            return
        item = self._series_by_key.get(self._selected_key) or {}
        current = QColor(str(item.get("color") or series_color(0, self._palette_id)))
        chosen = CurveColorPickerDialog.pick_color(
            current,
            palette_id=self._palette_id,
            title="选择曲线颜色",
            initial_tab=1,
            parent=self,
        )
        if chosen is not None and chosen.isValid():
            hex_col = chosen.name().upper()
            self._add_recent_color(hex_col)
            self.sync_series_state(self._selected_key, color=hex_col)
            self.color_changed.emit(self._selected_key, hex_col)

    def _on_pen_style_clicked(self, value: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            for k, btn in self._pen_style_btns.items():
                btn.setChecked(k == value)
        finally:
            self._guard = False
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["pen_style"] = value
        self.pen_style_changed.emit(self._selected_key, value)

    def _on_line_style_clicked(self, value: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            for k, btn in self._line_style_btns.items():
                btn.setChecked(k == value)
        finally:
            self._guard = False
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["line_style"] = value
        self.line_style_changed.emit(self._selected_key, value)

    def _on_width_slider_changed(self, raw_value: int) -> None:
        width = round(float(raw_value) / 10.0, 1)
        self._lbl_lw_val.setText(f"{width:.1f} px")
        if self._guard or not self._selected_key:
            return
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["line_width"] = width
        self.line_width_changed.emit(self._selected_key, width)

    def _on_mean_toggled(self, checked: bool) -> None:
        if not self._guard:
            self.mean_toggled.emit(bool(checked))

    def _on_y_auto_toggled(self, checked: bool) -> None:
        self._y_manual_wrap.setVisible(not checked)
        if self._guard or not self._selected_key:
            return
        if checked:
            if self._selected_key in self._series_by_key:
                self._series_by_key[self._selected_key]["y_override"] = None
            self.y_range_changed.emit(self._selected_key, None, None)
        else:
            item = self._series_by_key.get(self._selected_key) or {}
            lo_hi = item.get("y_override") or item.get("y_auto")
            if lo_hi and len(lo_hi) == 2:
                self.edit_y_min.setText(_fmt_num(lo_hi[0], 6))
                self.edit_y_max.setText(_fmt_num(lo_hi[1], 6))
                self._apply_manual_y_range()

    def _apply_manual_y_range(self) -> None:
        if self._guard or not self._selected_key or self.chk_y_auto.isChecked():
            return
        try:
            lo = float(self.edit_y_min.text().strip())
            hi = float(self.edit_y_max.text().strip())
        except ValueError:
            return
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
            return
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["y_override"] = (lo, hi)
        self.y_range_changed.emit(self._selected_key, lo, hi)

    def _on_time_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        value = self.combo_time.itemData(index)
        if value:
            self.time_format_changed.emit(str(value))

    def _on_minimap_toggled(self, checked: bool) -> None:
        if not self._guard:
            self.minimap_toggled.emit(bool(checked))

    def _set_outlier_ui_mode(self, mode: str) -> None:
        for k, btn in self._outlier_mode_btns.items():
            btn.setChecked(k == mode)
        self._out_range_wrap.setVisible(mode == "range")
        self._out_spike_wrap.setVisible(mode == "spike")
        self._out_mad_wrap.setVisible(mode == "mad")

    def _update_outlier_status_label(self, flt: dict | None) -> None:
        if not isinstance(flt, dict) or str(flt.get("mode") or "off") == "off":
            self._lbl_outlier_status.setVisible(False)
            self._lbl_outlier_status.setText("")
            return
        removed = int(flt.get("removed") or 0)
        kept = int(flt.get("kept") or 0)
        mode = str(flt.get("mode") or "")
        lo = flt.get("lo")
        hi = flt.get("hi")
        parts = [f"已剔除 {removed:,} 点"]
        if kept > 0:
            parts.append(f"保留 {kept:,} 点")
        if mode == "mad" and _finite(lo) and _finite(hi):
            parts.append(f"有效 [{_fmt_num(lo, 4)}, {_fmt_num(hi, 4)}]")
        self._lbl_outlier_status.setText(" · ".join(parts))
        self._lbl_outlier_status.setVisible(True)

    def _on_outlier_mode_clicked(self, mode: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._mad_debounce.stop()
        self._guard = True
        try:
            self._set_outlier_ui_mode(mode)
            item = self._series_by_key.get(self._selected_key) or {}
            lo_hi = item.get("y_auto")
            if mode == "range":
                if not self.edit_out_min.text().strip() and not self.edit_out_max.text().strip():
                    if lo_hi and len(lo_hi) == 2 and _finite(lo_hi[0]) and _finite(lo_hi[1]):
                        self.edit_out_min.setText(_fmt_num(lo_hi[0], 6))
                        self.edit_out_max.setText(_fmt_num(lo_hi[1], 6))
            elif mode == "spike":
                if not self.edit_out_spike.text().strip():
                    span = 10.0
                    if lo_hi and len(lo_hi) == 2 and _finite(lo_hi[0]) and _finite(lo_hi[1]):
                        raw_span = abs(float(lo_hi[1]) - float(lo_hi[0]))
                        if raw_span > 1e-6:
                            span = round(max(1e-3, raw_span * 0.15), 4)
                    self.edit_out_spike.setText(_fmt_num(span, 4))
            elif mode == "mad":
                if not self.edit_out_mad.text().strip():
                    self.edit_out_mad.setText("3.5")
                    self.slider_out_mad.setValue(35)
                    self._lbl_mad_val.setText("3.5 × MAD")
        finally:
            self._guard = False

        if mode == "off":
            self._lbl_outlier_status.setVisible(False)
            self.outlier_filter_changed.emit(self._selected_key, None)
        elif mode == "range":
            self._apply_outlier_range()
        elif mode == "spike":
            self._apply_outlier_spike()
        elif mode == "mad":
            self._apply_outlier_mad_from_edit()

    def _apply_outlier_range(self) -> None:
        if self._guard or not self._selected_key:
            return
        lo_txt = self.edit_out_min.text().strip()
        hi_txt = self.edit_out_max.text().strip()
        lo = None
        hi = None
        try:
            if lo_txt:
                lo = float(lo_txt)
            if hi_txt:
                hi = float(hi_txt)
        except ValueError:
            return
        if lo is not None and hi is not None and lo > hi:
            self._lbl_outlier_status.setText("下限不能大于上限")
            self._lbl_outlier_status.setVisible(True)
            return
        if lo is None and hi is None:
            self.outlier_filter_changed.emit(self._selected_key, None)
            return
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "range", "min": lo, "max": hi},
        )

    def _apply_outlier_spike(self) -> None:
        if self._guard or not self._selected_key:
            return
        try:
            thr = float(self.edit_out_spike.text().strip())
        except ValueError:
            return
        if not math.isfinite(thr) or thr <= 0.0:
            self._lbl_outlier_status.setText("跳变阈值 Δy 必须大于 0")
            self._lbl_outlier_status.setVisible(True)
            return
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "spike", "threshold": thr},
        )

    def _on_mad_slider_changed(self, raw_value: int) -> None:
        k = round(float(raw_value) / 10.0, 1)
        self._lbl_mad_val.setText(f"{k:.1f} × MAD")
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            self.edit_out_mad.setText(f"{k:.1f}")
        finally:
            self._guard = False
        self._mad_debounce.start()

    def _emit_outlier_mad_slider(self) -> None:
        if self._guard or not self._selected_key:
            return
        if not self._outlier_mode_btns["mad"].isChecked():
            return
        k = round(float(self.slider_out_mad.value()) / 10.0, 1)
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "mad", "threshold": k},
        )

    def _apply_outlier_mad_from_edit(self) -> None:
        if self._guard or not self._selected_key:
            return
        self._mad_debounce.stop()
        try:
            k = float(self.edit_out_mad.text().strip())
        except ValueError:
            return
        if not math.isfinite(k) or k <= 0.0:
            self._lbl_outlier_status.setText("离群系数 k 必须大于 0")
            self._lbl_outlier_status.setVisible(True)
            return
        self._guard = True
        try:
            self.slider_out_mad.setValue(max(5, min(150, int(round(k * 10.0)))))
            self._lbl_mad_val.setText(f"{k:.1f} × MAD")
        finally:
            self._guard = False
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "mad", "threshold": k},
        )

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.setStyleSheet(
            f"QWidget#chartStyleDrawer, QScrollArea#chartStyleScroll, QWidget#chartStyleBody "
            f"{{ background: {pal.surface}; }}"
            f"QLabel#drawerSectionTitle {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-weight: 700; letter-spacing: 0.4px; }}"
            f"QLabel#styleFieldLabel {{ color: {pal.text_secondary}; font-size: 12px; }}"
            f"QLabel#styleMonoVal {{ color: {pal.text_primary}; font-size: 11px; font-family: {mono}; }}"
            f"QFrame#drawerDivider {{ background: {pal.border}; border: none; }}"
            f"QFrame#styleSegGroup {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 6px; }}"
            f"QToolButton#styleSegBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: none; border-radius: 4px; font-size: 12px; font-weight: 500; }}"
            f"QToolButton#styleSegBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QToolButton#styleSegBtn:checked {{ background: {pal.surface}; color: {pal.accent}; "
            f"border: 1px solid {pal.border}; font-weight: 600; }}"
            f"QToolButton#styleCustomColorBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; font-size: 11px; padding: 0px 8px; }}"
            f"QToolButton#styleCustomColorBtn:hover {{ border-color: {pal.border_hover}; "
            f"color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QComboBox#styleTargetCombo, QComboBox#styleTimeCombo {{ min-width: 0px; }}"
            f"QLineEdit#styleNumInput {{ background: {pal.control}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; padding: 4px 6px; "
            f"font-family: {mono}; font-size: 11px; }}"
            f"QLineEdit#styleNumInput:focus {{ border-color: {pal.accent}; }}"
            f"QLabel#styleOutlierHint {{ color: {pal.text_muted}; font-size: 10.5px; }}"
            f"QLabel#styleOutlierStatus {{ color: {pal.accent}; font-size: 11px; font-family: {mono}; }}"
            f"QFrame#paletteApplyBar {{ background: {pal.accent_soft_bg}; "
            f"border: 1px solid {pal.accent_soft_border}; border-radius: 5px; }}"
            f"QScrollArea#styleSwatchScroll {{ background: transparent; border: none; }}"
        )
        self._populate_palette_choices()
        self._rebuild_swatches()
        for s_item in self._series_by_key.values():
            if s_item.get("color") and not s_item.get("custom_color"):
                s_item["color"] = _remap_theme_color(str(s_item["color"]))
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")
        for idx in range(self.combo_target.count()):
            key = str(self.combo_target.itemData(idx) or "")
            s_item = self._series_by_key.get(key)
            if s_item is not None and s_item.get("color"):
                self.combo_target.setItemIcon(idx, _color_dot_icon(str(s_item["color"]), 10))


class CurveStylePopover(QFrame):
    """点击图例行内 ⚙ 齿轮弹出的轻量气泡浮层：专注单曲线样式（颜色 / 线型 / 线宽 / Y 范围）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("curveStylePopover")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(296)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("popoverHeader")
        self._header.setFixedHeight(32)
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(12, 0, 6, 0)
        h_row.setSpacing(6)
        self._title = QLabel("曲线样式设置", self._header)
        self._title.setObjectName("dockDrawerTitle")
        h_row.addWidget(self._title, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setIconSize(QSize(14, 14))
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setToolTip("关闭")
        self._btn_close.clicked.connect(self.hide)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self.style_panel = ChartStyleDrawer(include_global=False, parent=self)
        outer.addWidget(self.style_panel, 1)
        self.resize(284, 344)
        self.apply_theme()

    def show_near(self, global_pos: QPoint) -> None:
        """在目标行齿轮左侧弹出并自动避让屏幕边缘。"""
        self.adjustSize()
        w = max(296, self.width())
        h = max(380, min(560, self.sizeHint().height() + 4))
        self.resize(w, h)
        x = global_pos.x() - w - 10
        y = global_pos.y() - 28
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if x < avail.left() + 8:
                x = min(avail.right() - w - 8, global_pos.x() + 14)
            x = max(avail.left() + 8, min(x, avail.right() - w - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - h - 8))
        self.move(int(x), int(y))
        self.show()
        self.raise_()

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=14))
        self.setStyleSheet(
            f"QFrame#curveStylePopover {{ background: {pal.surface}; "
            f"border: 1px solid {pal.border_hover}; border-radius: 8px; }}"
            f"QFrame#popoverHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; border-top-left-radius: 7px; border-top-right-radius: 7px; }}"
            f"QLabel#dockDrawerTitle {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
        )
        self.style_panel.apply_theme()


class _RefLineRow(QFrame):
    """支持双击直接编辑的参考线条目卡片。"""

    double_clicked = Signal(str)

    def __init__(self, ref_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ref_id = str(ref_id)
        self.setObjectName("axisRefRow")

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.double_clicked.emit(self._ref_id)
        super().mouseDoubleClickEvent(event)


class AxisViewPanel(QFrame):
    """右侧栏平级可折叠分区：坐标轴与视图（X 轴时间口径 / X-Y 自定义轴 / 视图显示 / 平行参考线）。"""

    collapse_toggled = Signal(bool)
    time_format_changed = Signal(str)
    minimap_toggled = Signal(bool)
    mean_toggled = Signal(bool)
    show_units_toggled = Signal(bool)
    palette_changed = Signal(str, bool)
    x_mode_changed = Signal(str)           # "time" | "xy"
    xy_signal_changed = Signal(str)        # x_key
    xy_y_signal_changed = Signal(str)      # primary y_key
    xy_swap_requested = Signal()           # swap X <-> Y
    xy_plot_requested = Signal()           # explicit draw/recompute X-Y
    xy_align_changed = Signal(str)         # "zoh" | "linear"
    xy_style_changed = Signal(str)         # "scatter" | "line"
    add_ref_line_requested = Signal()
    ref_line_toggled = Signal(str, bool)
    ref_line_edit_requested = Signal(str)
    ref_line_delete_requested = Signal(str)

    def __init__(self, *, time_choices: list[tuple[str, str]] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("axisViewPanel")
        self._time_choices = list(time_choices or TIME_FORMAT_CHOICES)
        self._collapsed: bool = False
        self._guard: bool = False
        self._x_mode: str = "time"
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._pending_palette_id: str | None = None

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
        self.btn_collapse.setText("坐标轴与视图")
        self.btn_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_collapse.setIconSize(QSize(15, 15))
        self.btn_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setToolTip("折叠或展开「坐标轴与视图」栏")
        self.btn_collapse.clicked.connect(lambda: self.set_collapsed(not self._collapsed, emit=True))
        h_row.addWidget(self.btn_collapse, 0)
        h_row.addStretch(1)
        outer.addWidget(header, 0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("axisViewScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll, 1)

        body = QWidget(self._scroll)
        body.setObjectName("axisViewBody")
        body.setMinimumWidth(0)
        self._body = body
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 10, 12, 14)
        lay.setSpacing(8)

        # ---- 1. X 轴 ----
        sec_x = QLabel("X 轴", body)
        sec_x.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_x)

        xmode_frame = QFrame(body)
        xmode_frame.setObjectName("styleSegGroup")
        xm_row = QHBoxLayout(xmode_frame)
        xm_row.setContentsMargins(2, 2, 2, 2)
        xm_row.setSpacing(2)
        self._x_mode_btns: dict[str, QToolButton] = {}
        for lbl, val in (("时间轴 (T-Y)", "time"), ("信号 (X-Y)", "xy")):
            b = QToolButton(xmode_frame)
            b.setObjectName("styleSegBtn")
            b.setText(lbl)
            b.setCheckable(True)
            b.setChecked(val == "time")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, v=val: self._on_x_mode_clicked(v))
            xm_row.addWidget(b, 1)
            self._x_mode_btns[val] = b
        lay.addWidget(xmode_frame)

        # T-Y 时间口径子区
        self._time_wrap = QWidget(body)
        tw_lay = QVBoxLayout(self._time_wrap)
        tw_lay.setContentsMargins(0, 2, 0, 0)
        tw_lay.setSpacing(4)
        lbl_tf = QLabel("时间口径", self._time_wrap)
        lbl_tf.setObjectName("styleFieldLabel")
        tw_lay.addWidget(lbl_tf)
        self.combo_time = QComboBox(self._time_wrap)
        self.combo_time.setObjectName("styleTimeCombo")
        self.combo_time.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_time.setMinimumContentsLength(8)
        self.combo_time.setMinimumWidth(0)
        self.combo_time.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_time_choices()
        self.combo_time.currentIndexChanged.connect(self._on_time_combo_changed)
        tw_lay.addWidget(self.combo_time)
        lay.addWidget(self._time_wrap)

        # X-Y 自定义信号子区（默认隐藏，切换至 X-Y 模式时显身：先选 X 轴，再选 Y 轴，支持一键互换）
        self._xy_wrap = QWidget(body)
        xy_lay = QVBoxLayout(self._xy_wrap)
        xy_lay.setContentsMargins(0, 2, 0, 0)
        xy_lay.setSpacing(6)
        x_hdr = QHBoxLayout()
        x_hdr.setContentsMargins(0, 0, 0, 0)
        x_hdr.setSpacing(4)
        lbl_xsig = QLabel("1. X 轴信号（横轴）", self._xy_wrap)
        lbl_xsig.setObjectName("styleFieldLabel")
        x_hdr.addWidget(lbl_xsig, 1)
        self.btn_xy_swap = QToolButton(self._xy_wrap)
        self.btn_xy_swap.setObjectName("axisRefActionBtn")
        self.btn_xy_swap.setText("⇄ 互换")
        self.btn_xy_swap.setFixedHeight(20)
        self.btn_xy_swap.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_swap.setToolTip("一键互换 X 轴与 Y 轴信号")
        self.btn_xy_swap.clicked.connect(self.xy_swap_requested.emit)
        x_hdr.addWidget(self.btn_xy_swap, 0)
        xy_lay.addLayout(x_hdr)

        self.combo_x_signal = QComboBox(self._xy_wrap)
        self.combo_x_signal.setObjectName("styleTargetCombo")
        self.combo_x_signal.setIconSize(QSize(10, 10))
        self.combo_x_signal.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_x_signal.setMinimumContentsLength(8)
        self.combo_x_signal.setMinimumWidth(0)
        self.combo_x_signal.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_x_signal.currentIndexChanged.connect(self._on_x_signal_changed)
        xy_lay.addWidget(self.combo_x_signal)

        lbl_ysig = QLabel("2. Y 轴信号（纵轴）", self._xy_wrap)
        lbl_ysig.setObjectName("styleFieldLabel")
        xy_lay.addWidget(lbl_ysig)
        self.combo_y_signal = QComboBox(self._xy_wrap)
        self.combo_y_signal.setObjectName("styleTargetCombo")
        self.combo_y_signal.setIconSize(QSize(10, 10))
        self.combo_y_signal.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_y_signal.setMinimumContentsLength(8)
        self.combo_y_signal.setMinimumWidth(0)
        self.combo_y_signal.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_y_signal.currentIndexChanged.connect(self._on_y_signal_changed)
        xy_lay.addWidget(self.combo_y_signal)

        xy_opt_row = QHBoxLayout()
        xy_opt_row.setContentsMargins(0, 0, 0, 0)
        xy_opt_row.setSpacing(6)
        self.combo_xy_align = QComboBox(self._xy_wrap)
        self.combo_xy_align.setObjectName("styleTimeCombo")
        self.combo_xy_align.addItem("零阶保持 (ZOH)", "zoh")
        self.combo_xy_align.addItem("线性插值", "linear")
        self.combo_xy_align.currentIndexChanged.connect(self._on_xy_align_changed)
        xy_opt_row.addWidget(self.combo_xy_align, 1)

        self.combo_xy_style = QComboBox(self._xy_wrap)
        self.combo_xy_style.setObjectName("styleTimeCombo")
        self.combo_xy_style.addItem("散点", "scatter")
        self.combo_xy_style.addItem("轨迹连线", "line")
        self.combo_xy_style.currentIndexChanged.connect(self._on_xy_style_changed)
        xy_opt_row.addWidget(self.combo_xy_style, 1)
        xy_lay.addLayout(xy_opt_row)

        self.btn_xy_plot = QPushButton("绘制 X-Y 图", self._xy_wrap)
        self.btn_xy_plot.setObjectName("primaryButton")
        self.btn_xy_plot.setFixedHeight(28)
        self.btn_xy_plot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_plot.setToolTip("按当前所选 X 轴与 Y 轴信号计算并绘制 X-Y 关系图")
        self.btn_xy_plot.clicked.connect(self.xy_plot_requested.emit)
        xy_lay.addWidget(self.btn_xy_plot)

        self._xy_wrap.setVisible(False)
        lay.addWidget(self._xy_wrap)

        self.chk_minimap = QCheckBox("显示概览缩略条", body)
        self.chk_minimap.setChecked(False)
        self.chk_minimap.toggled.connect(lambda c: (not self._guard) and self.minimap_toggled.emit(bool(c)))
        lay.addWidget(self.chk_minimap)

        lay.addWidget(ChartStyleDrawer._make_divider(body))

        # ---- 2. Y 轴与显示 ----
        sec_y = QLabel("Y 轴与显示", body)
        sec_y.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_y)

        self.chk_mean = QCheckBox("叠加均值线", body)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(lambda c: (not self._guard) and self.mean_toggled.emit(bool(c)))
        lay.addWidget(self.chk_mean)

        self.chk_show_units = QCheckBox("图例 Y 值后显示单位", body)
        self.chk_show_units.setChecked(True)
        self.chk_show_units.toggled.connect(
            lambda c: (not self._guard) and self.show_units_toggled.emit(bool(c))
        )
        lay.addWidget(self.chk_show_units)

        # 曲线配色方案（直接置于视图栏，便于一键切换风格）
        pal_hdr = QHBoxLayout()
        pal_hdr.setContentsMargins(0, 4, 0, 0)
        pal_hdr.setSpacing(6)
        lbl_pal = QLabel("曲线配色方案", body)
        lbl_pal.setObjectName("styleFieldLabel")
        pal_hdr.addWidget(lbl_pal, 0)
        pal_hdr.addStretch(1)
        self.btn_axis_recolor = QToolButton(body)
        self.btn_axis_recolor.setObjectName("styleCustomColorBtn")
        self.btn_axis_recolor.setText("重绘全部")
        self.btn_axis_recolor.setFixedHeight(21)
        self.btn_axis_recolor.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_axis_recolor.setToolTip("按所选配色方案重新着色全部曲线")
        self.btn_axis_recolor.clicked.connect(
            lambda: self._commit_axis_palette(True)
        )
        pal_hdr.addWidget(self.btn_axis_recolor, 0)
        lay.addLayout(pal_hdr)

        self.combo_palette = QComboBox(body)
        self.combo_palette.setObjectName("styleTargetCombo")
        self.combo_palette.setIconSize(QSize(52, 11))
        self.combo_palette.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_palette.setMinimumContentsLength(8)
        self.combo_palette.setMinimumWidth(0)
        self.combo_palette.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_axis_palettes()
        self.combo_palette.currentIndexChanged.connect(self._on_axis_palette_changed)
        lay.addWidget(self.combo_palette)

        self._axis_pal_bar = QFrame(body)
        self._axis_pal_bar.setObjectName("paletteApplyBar")
        ap_lay = QHBoxLayout(self._axis_pal_bar)
        ap_lay.setContentsMargins(6, 4, 6, 4)
        ap_lay.setSpacing(4)
        ap_lbl = QLabel("应用：", self._axis_pal_bar)
        ap_lbl.setObjectName("styleFieldLabel")
        ap_lay.addWidget(ap_lbl, 0)
        btn_ap_all = QToolButton(self._axis_pal_bar)
        btn_ap_all.setObjectName("styleCustomColorBtn")
        btn_ap_all.setText("全部信号")
        btn_ap_all.setFixedHeight(21)
        btn_ap_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ap_all.clicked.connect(lambda: self._commit_axis_palette(True))
        ap_lay.addWidget(btn_ap_all, 1)
        btn_ap_new = QToolButton(self._axis_pal_bar)
        btn_ap_new.setObjectName("styleCustomColorBtn")
        btn_ap_new.setText("仅新信号")
        btn_ap_new.setFixedHeight(21)
        btn_ap_new.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ap_new.clicked.connect(lambda: self._commit_axis_palette(False))
        ap_lay.addWidget(btn_ap_new, 1)
        self._axis_pal_bar.setVisible(False)
        lay.addWidget(self._axis_pal_bar)

        lay.addWidget(ChartStyleDrawer._make_divider(body))

        # ---- 3. 平行参考线（测试判定阈值线） ----
        ref_hdr = QHBoxLayout()
        ref_hdr.setContentsMargins(0, 0, 0, 0)
        ref_hdr.setSpacing(6)
        sec_ref = QLabel("平行参考线", body)
        sec_ref.setObjectName("drawerSectionTitle")
        ref_hdr.addWidget(sec_ref, 0)
        ref_hdr.addStretch(1)
        self.btn_add_ref = QToolButton(body)
        self.btn_add_ref.setObjectName("styleCustomColorBtn")
        self.btn_add_ref.setText("+ 添加")
        self.btn_add_ref.setFixedHeight(22)
        self.btn_add_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_ref.setToolTip("为指定曲线窗口添加水平判定参考线（也可在画布右键快速添加）")
        self.btn_add_ref.clicked.connect(self.add_ref_line_requested.emit)
        ref_hdr.addWidget(self.btn_add_ref, 0)
        lay.addLayout(ref_hdr)

        self._ref_list_wrap = QWidget(body)
        self._ref_list_lay = QVBoxLayout(self._ref_list_wrap)
        self._ref_list_lay.setContentsMargins(0, 0, 0, 0)
        self._ref_list_lay.setSpacing(4)
        self._ref_empty = QLabel("暂无参考线（可在画布右键或点上方「+ 添加」）", self._ref_list_wrap)
        self._ref_empty.setObjectName("axisRefEmpty")
        self._ref_empty.setWordWrap(True)
        self._ref_list_lay.addWidget(self._ref_empty)
        lay.addWidget(self._ref_list_wrap)

        lay.addStretch(1)
        self._scroll.setWidget(body)
        self.apply_theme()

    def _populate_axis_palettes(self) -> None:
        self._guard = True
        try:
            mode = theme_tokens.get_mode()
            self.combo_palette.clear()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                label = f"[{spec.category}] {spec.name}"
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=52, height=11)
                self.combo_palette.addItem(icon, label, spec.id)
                self.combo_palette.setItemData(idx, spec.description or label, Qt.ItemDataRole.ToolTipRole)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def set_palette_id(self, palette_id: str) -> None:
        spec = color_palettes.get_palette(palette_id)
        self._palette_id = spec.id
        self._pending_palette_id = None
        self._axis_pal_bar.setVisible(False)
        self._guard = True
        try:
            for idx in range(self.combo_palette.count()):
                if self.combo_palette.itemData(idx) == spec.id:
                    self.combo_palette.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False

    def _on_axis_palette_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if not pid:
            return
        self._palette_id = color_palettes.get_palette(pid).id
        self._pending_palette_id = self._palette_id
        self._axis_pal_bar.setVisible(True)

    def _commit_axis_palette(self, recolor_all: bool) -> None:
        pid = self._pending_palette_id or self._palette_id
        self._pending_palette_id = None
        self._axis_pal_bar.setVisible(False)
        self.palette_changed.emit(pid, bool(recolor_all))

    def _populate_time_choices(self) -> None:
        self._guard = True
        try:
            self.combo_time.clear()
            for label, value in self._time_choices:
                self.combo_time.addItem(label, value)
        finally:
            self._guard = False

    def set_time_choices(self, choices: list[tuple[str, str]]) -> None:
        current = self.combo_time.currentData()
        self._time_choices = list(choices or TIME_FORMAT_CHOICES)
        self._populate_time_choices()
        if current:
            self.set_state(time_format=str(current))

    def set_state(self, *, time_format: str | None = None,
                  minimap_visible: bool | None = None,
                  show_mean: bool | None = None,
                  show_units: bool | None = None,
                  x_mode: str | None = None,
                  xy_align: str | None = None,
                  xy_style: str | None = None) -> None:
        self._guard = True
        try:
            if time_format is not None:
                for idx in range(self.combo_time.count()):
                    if self.combo_time.itemData(idx) == time_format:
                        self.combo_time.setCurrentIndex(idx)
                        break
            if minimap_visible is not None:
                self.chk_minimap.setChecked(bool(minimap_visible))
            if show_mean is not None:
                self.chk_mean.setChecked(bool(show_mean))
            if show_units is not None:
                self.chk_show_units.setChecked(bool(show_units))
            if x_mode in ("time", "xy"):
                self._x_mode = x_mode
                for k, b in self._x_mode_btns.items():
                    b.setChecked(k == x_mode)
                self._time_wrap.setVisible(x_mode == "time")
                self._xy_wrap.setVisible(x_mode == "xy")
            if xy_align is not None:
                for idx in range(self.combo_xy_align.count()):
                    if self.combo_xy_align.itemData(idx) == xy_align:
                        self.combo_xy_align.setCurrentIndex(idx)
                        break
            if xy_style is not None:
                for idx in range(self.combo_xy_style.count()):
                    if self.combo_xy_style.itemData(idx) == xy_style:
                        self.combo_xy_style.setCurrentIndex(idx)
                        break
        finally:
            self._guard = False

    def set_x_signal_options(
        self,
        series_items: list[dict],
        selected_x_key: str | None = None,
        selected_y_key: str | None = None,
    ) -> None:
        self._guard = True
        try:
            self.combo_x_signal.clear()
            self.combo_y_signal.clear()
            if not series_items:
                self.combo_x_signal.addItem("暂无可选信号", "")
                self.combo_x_signal.setEnabled(False)
                self.combo_y_signal.addItem("暂无可选信号", "")
                self.combo_y_signal.setEnabled(False)
                self.btn_xy_swap.setEnabled(False)
                self.btn_xy_plot.setEnabled(False)
                return
            self.combo_x_signal.setEnabled(True)
            has_two = len(series_items) >= 2
            self.combo_y_signal.setEnabled(has_two)
            self.btn_xy_swap.setEnabled(has_two)
            self.btn_xy_plot.setEnabled(has_two)
            x_idx = 0
            y_idx = -1
            if len(series_items) < 2:
                self.combo_y_signal.addItem("请再添加 1 个信号作为 Y 轴", "")
            for idx, item in enumerate(series_items):
                key = str(item.get("key") or "")
                name = str(item.get("name") or key)
                unit = str(item.get("unit") or "").strip()
                label = f"{name} [{unit}]" if unit else name
                color = str(item.get("color") or theme_tokens.current().accent)
                icon = _color_dot_icon(color, 10)
                self.combo_x_signal.addItem(icon, label, key)
                if selected_x_key and key == selected_x_key:
                    x_idx = idx
                if len(series_items) >= 2:
                    self.combo_y_signal.addItem(icon, label, key)
                    if selected_y_key and key == selected_y_key:
                        y_idx = idx
            self.combo_x_signal.setCurrentIndex(x_idx)
            if len(series_items) >= 2:
                if y_idx < 0:
                    y_idx = 1 if x_idx == 0 else 0
                self.combo_y_signal.setCurrentIndex(y_idx)
        finally:
            self._guard = False

    def set_reference_lines(self, lines: list[dict]) -> None:
        """刷新参考线列表 UI。每项含 id/target_label/value/unit/label/color/pen_style/width/visible。"""
        while self._ref_list_lay.count() > 0:
            item = self._ref_list_lay.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._ref_empty:
                w.deleteLater()
        if not lines:
            self._ref_empty.setVisible(True)
            self._ref_list_lay.addWidget(self._ref_empty)
            return
        self._ref_empty.setVisible(False)
        pal = theme_tokens.current()
        for entry in lines:
            rid = str(entry.get("id") or "")
            row = _RefLineRow(rid, self._ref_list_wrap)
            row.double_clicked.connect(self.ref_line_edit_requested.emit)
            row.setToolTip("双击整行可编辑此参考线")
            v_lay = QVBoxLayout(row)
            v_lay.setContentsMargins(6, 5, 6, 5)
            v_lay.setSpacing(4)

            top_lay = QHBoxLayout()
            top_lay.setContentsMargins(0, 0, 0, 0)
            top_lay.setSpacing(6)

            chk = QCheckBox(row)
            chk.setChecked(bool(entry.get("visible", True)))
            chk.setToolTip("显示/隐藏此参考线")
            chk.toggled.connect(lambda c, i=rid: self.ref_line_toggled.emit(i, bool(c)))
            top_lay.addWidget(chk, 0)

            swatch = QLabel(row)
            swatch.setFixedSize(10, 10)
            col = str(entry.get("color") or pal.error)
            swatch.setStyleSheet(f"background-color: {col}; border-radius: 2px;")
            top_lay.addWidget(swatch, 0)

            val = entry.get("value")
            unit = str(entry.get("unit") or "").strip()
            lbl_txt = str(entry.get("label") or "").strip()
            t_lbl = str(entry.get("target_label") or "全局")
            val_txt = f"{_fmt_num(float(val), 6)}{(' ' + unit) if unit else ''}" if val is not None else "—"
            desc_text = f"{lbl_txt} ({val_txt})" if lbl_txt else val_txt
            info_lbl = QLabel(desc_text, row)
            info_lbl.setObjectName("axisRefText")
            info_lbl.setWordWrap(False)
            info_lbl.setToolTip(f"{desc_text} · 目标：{t_lbl}（双击编辑）")
            top_lay.addWidget(info_lbl, 1)
            v_lay.addLayout(top_lay)

            bot_lay = QHBoxLayout()
            bot_lay.setContentsMargins(20, 0, 0, 0)
            bot_lay.setSpacing(4)
            target_lbl = QLabel(t_lbl, row)
            target_lbl.setObjectName("axisRefTarget")
            target_lbl.setWordWrap(False)
            target_lbl.setToolTip(f"目标曲线：{t_lbl}")
            bot_lay.addWidget(target_lbl, 1)

            btn_edit = QToolButton(row)
            btn_edit.setObjectName("axisRefActionBtn")
            btn_edit.setText("编辑")
            btn_edit.setFixedHeight(20)
            btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_edit.setToolTip("编辑参考线的数值、标签、颜色或目标曲线")
            btn_edit.clicked.connect(lambda _c=False, i=rid: self.ref_line_edit_requested.emit(i))
            bot_lay.addWidget(btn_edit, 0)

            btn_del = QToolButton(row)
            btn_del.setObjectName("axisRefDangerBtn")
            btn_del.setText("删除")
            btn_del.setFixedHeight(20)
            btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_del.setToolTip("删除此参考线（可在通知栏一键撤销）")
            btn_del.clicked.connect(lambda _c=False, i=rid: self.ref_line_delete_requested.emit(i))
            bot_lay.addWidget(btn_del, 0)
            v_lay.addLayout(bot_lay)

            self._ref_list_lay.addWidget(row)

    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def set_collapsed(self, collapsed: bool, *, emit: bool = False) -> None:
        flag = bool(collapsed)
        if flag == self._collapsed:
            return
        self._collapsed = flag
        self._scroll.setVisible(not flag)
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if flag else "chevron-down", size=15)
        )
        if emit:
            self.collapse_toggled.emit(flag)

    def _on_x_mode_clicked(self, mode: str) -> None:
        if self._guard:
            return
        self.set_state(x_mode=mode)
        self.x_mode_changed.emit(mode)

    def _on_time_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        val = self.combo_time.itemData(index)
        if val:
            self.time_format_changed.emit(str(val))

    def _on_x_signal_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_x_signal.itemData(index) or "")
        if val:
            self.xy_signal_changed.emit(val)

    def _on_y_signal_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_y_signal.itemData(index) or "")
        if val:
            self.xy_y_signal_changed.emit(val)

    def _on_xy_align_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_xy_align.itemData(index) or "zoh")
        self.xy_align_changed.emit(val)

    def _on_xy_style_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_xy_style.itemData(index) or "scatter")
        self.xy_style_changed.emit(val)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._collapsed else "chevron-down", size=15)
        )
        self.setStyleSheet(
            f"QFrame#axisViewPanel, QScrollArea#axisViewScroll, QWidget#axisViewBody "
            f"{{ background: {pal.surface}; border: none; }}"
            f"QFrame#axisViewPanel {{ border-top: 1px solid {pal.border}; }}"
            f"QLabel#drawerSectionTitle {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-weight: 700; letter-spacing: 0.4px; }}"
            f"QLabel#styleFieldLabel {{ color: {pal.text_secondary}; font-size: 12px; }}"
            f"QLabel#axisRefEmpty {{ color: {pal.text_muted}; font-size: 11px; padding: 4px 0px; }}"
            f"QFrame#axisRefRow {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 5px; }}"
            f"QLabel#axisRefText {{ color: {pal.text_primary}; font-size: 11px; font-weight: 500; }}"
            f"QLabel#axisRefTarget {{ color: {pal.text_muted}; font-size: 10.5px; }}"
            f"QToolButton#axisRefActionBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 4px; font-size: 10.5px; padding: 0px 6px; }}"
            f"QToolButton#axisRefActionBtn:hover {{ color: {pal.text_primary}; border-color: {pal.border_hover}; "
            f"background: {pal.hover}; }}"
            f"QToolButton#axisRefDangerBtn {{ background: transparent; color: {pal.error}; "
            f"border: 1px solid {pal.border}; border-radius: 4px; font-size: 10.5px; padding: 0px 6px; }}"
            f"QToolButton#axisRefDangerBtn:hover {{ background: {pal.error}; color: #FFFFFF; "
            f"border-color: {pal.error}; }}"
            f"QFrame#paletteApplyBar {{ background: {pal.accent_soft_bg}; "
            f"border: 1px solid {pal.accent_soft_border}; border-radius: 5px; }}"
            f"QFrame#drawerDivider {{ background: {pal.border}; border: none; }}"
            f"QFrame#styleSegGroup {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 6px; }}"
            f"QToolButton#styleSegBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: none; border-radius: 4px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#styleSegBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QToolButton#styleSegBtn:checked {{ background: {pal.surface}; color: {pal.accent}; "
            f"border: 1px solid {pal.border}; font-weight: 600; }}"
            f"QToolButton#styleCustomColorBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; font-size: 11px; padding: 0px 8px; }}"
            f"QToolButton#styleCustomColorBtn:hover {{ border-color: {pal.border_hover}; "
            f"color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QComboBox#styleTargetCombo, QComboBox#styleTimeCombo {{ min-width: 0px; }}"
        )
        self._populate_axis_palettes()


# ---------------------------------------------------------------------------
# 新增组件 3.5：SelectedSignalsPanel（右侧 CANalyzer 风格交互图例：正方形色块 + Y 值列 + 按需样式入口）
# ---------------------------------------------------------------------------
_SEL_KEY_ROLE = Qt.ItemDataRole.UserRole + 1
_SEL_NAME_ROLE = Qt.ItemDataRole.UserRole + 2
_SEL_UNIT_ROLE = Qt.ItemDataRole.UserRole + 3
_SEL_CTX_ROLE = Qt.ItemDataRole.UserRole + 4
_SEL_COLOR_ROLE = Qt.ItemDataRole.UserRole + 5
_SEL_VIS_ROLE = Qt.ItemDataRole.UserRole + 6
_SEL_PENDING_ROLE = Qt.ItemDataRole.UserRole + 7
_SEL_VAL_ROLE = Qt.ItemDataRole.UserRole + 8
_SEL_BASE_TIP_ROLE = Qt.ItemDataRole.UserRole + 9
_SEL_LINE_STYLE_ROLE = Qt.ItemDataRole.UserRole + 10
_SEL_LOADING_ROLE = Qt.ItemDataRole.UserRole + 11
_SEL_GROUP_ROLE = Qt.ItemDataRole.UserRole + 12
_SEL_GROUP_COLOR_ROLE = Qt.ItemDataRole.UserRole + 13
_SEL_COMPUTED_ROLE = Qt.ItemDataRole.UserRole + 14
_SEL_MISSING_REASON_ROLE = Qt.ItemDataRole.UserRole + 15


COMMON_UNIT_SUGGESTIONS: tuple[str, ...] = (
    "", "V", "mV", "A", "mA", "°C", "K", "rpm", "rad/s",
    "km/h", "m/s", "Nm", "kW", "W", "bar", "kPa", "MPa",
    "%", "ms", "s", "Hz", "deg", "Ah", "kWh", "Ω",
)


class SignalDisplayDialog(QDialog):
    """按信号自定义显示单位与小数位数（参考 CANalyzer 显示设置，不做数值换算）。"""

    def __init__(
        self,
        *,
        signal_name: str,
        original_unit: str = "",
        current_unit_override: str | None = None,
        current_decimals: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"显示设置 · {signal_name}")
        self.setMinimumWidth(340)
        self._original_unit = str(original_unit or "").strip()
        self._use_original_unit = (current_unit_override is None)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl_sig = QLabel(f"信号：{signal_name}", self)
        lbl_sig.setStyleSheet("font-weight: 600;")
        lay.addWidget(lbl_sig)

        orig_text = self._original_unit or "无（DBC 未定义）"
        lbl_orig = QLabel(f"DBC 原始单位：{orig_text}", self)
        lbl_orig.setObjectName("hintLabel")
        lay.addWidget(lbl_orig)

        # 显示单位行
        u_row = QHBoxLayout()
        u_row.setSpacing(6)
        u_row.addWidget(QLabel("显示单位：", self), 0)
        self.combo_unit = QComboBox(self)
        self.combo_unit.setEditable(True)
        for u in COMMON_UNIT_SUGGESTIONS:
            self.combo_unit.addItem(u)
        initial_unit = self._original_unit if current_unit_override is None else str(current_unit_override)
        self.combo_unit.setEditText(initial_unit)
        self.combo_unit.editTextChanged.connect(self._on_unit_edited)
        u_row.addWidget(self.combo_unit, 1)

        self.btn_reset_unit = QPushButton("恢复原单位", self)
        self.btn_reset_unit.setObjectName("ghostButton")
        self.btn_reset_unit.clicked.connect(self._reset_unit)
        u_row.addWidget(self.btn_reset_unit, 0)
        lay.addLayout(u_row)

        # 小数位数行
        d_row = QHBoxLayout()
        d_row.setSpacing(6)
        d_row.addWidget(QLabel("小数位数：", self), 0)
        self.combo_decimals = QComboBox(self)
        self.combo_decimals.addItem("自动（按量程自适应）", None)
        for d in range(0, 7):
            self.combo_decimals.addItem(f"{d} 位小数", d)
        if isinstance(current_decimals, int) and 0 <= current_decimals <= 6:
            self.combo_decimals.setCurrentIndex(current_decimals + 1)
        else:
            self.combo_decimals.setCurrentIndex(0)
        d_row.addWidget(self.combo_decimals, 1)
        lay.addLayout(d_row)

        hint = QLabel("注：自定义单位仅影响图例、坐标轴、同单位分组、游标与窗口 CSV 导出的显示，不改变原始采样数值。", self)
        hint.setWordWrap(True)
        hint.setObjectName("hintLabel")
        lay.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("确定", self)
        btn_ok.setDefault(True)
        btn_ok.setObjectName("primaryButton")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _on_unit_edited(self, _text: str) -> None:
        self._use_original_unit = False

    def _reset_unit(self) -> None:
        self.combo_unit.blockSignals(True)
        try:
            self.combo_unit.setEditText(self._original_unit)
        finally:
            self.combo_unit.blockSignals(False)
        self._use_original_unit = True

    def result_overrides(self) -> tuple[str | None, int | None]:
        """返回 ``(unit_override, decimals_override)``；``unit_override=None`` 表示恢复 DBC 原单位。"""
        text = self.combo_unit.currentText().strip()
        if self._use_original_unit or text == self._original_unit:
            unit_ov: str | None = None
        else:
            unit_ov = text
        dec = self.combo_decimals.currentData()
        dec_ov = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None
        return unit_ov, dec_ov


def _fmt_legend_val(value: float | None, *, signed: bool = False,
                    decimals: int | None = None) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    if decimals is not None:
        d = max(0, min(6, int(decimals)))
        return f"{v:+.{d}f}" if signed else f"{v:.{d}f}"
    av = abs(v)
    if av == 0.0:
        return "+0" if signed else "0"
    if av >= 1e6 or av < 1e-3:
        return f"{v:+.2e}" if signed else f"{v:.2e}"
    if av >= 1000.0:
        return f"{v:+.1f}" if signed else f"{v:.1f}"
    if av >= 100.0:
        return f"{v:+.2f}" if signed else f"{v:.2f}"
    if av >= 1.0:
        return f"{v:+.3f}" if signed else f"{v:.3f}"
    return f"{v:+.4f}" if signed else f"{v:.4f}"


class _SelectedSignalDelegate(QStyledItemDelegate):
    """高性能自绘委托：颜色+线型徽标 + 紧凑信号名 + 右侧等宽 Y 值（含可选单位） + ⚙/× 热区。"""

    ROW_H = 31
    CHK_X = 6
    CHK_SIZE = 14
    DOT_X = 25
    DOT_W = 20
    DOT_H = 14
    GEAR_SIZE = 22
    RM_SIZE = 22
    RM_RIGHT_PAD = 4

    @classmethod
    def check_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.CHK_SIZE) // 2
        return QRect(rect.left() + cls.CHK_X, top, cls.CHK_SIZE, cls.CHK_SIZE)

    @classmethod
    def dot_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.DOT_H) // 2
        return QRect(rect.left() + cls.DOT_X, top, cls.DOT_W, cls.DOT_H)

    @classmethod
    def remove_rect(cls, rect: QRect) -> QRect:
        top = rect.top() + (rect.height() - cls.RM_SIZE) // 2
        left = rect.right() - cls.RM_RIGHT_PAD - cls.RM_SIZE + 1
        return QRect(left, top, cls.RM_SIZE, cls.RM_SIZE)

    @classmethod
    def gear_rect(cls, rect: QRect) -> QRect:
        rr = cls.remove_rect(rect)
        top = rect.top() + (rect.height() - cls.GEAR_SIZE) // 2
        return QRect(rr.left() - cls.GEAR_SIZE - 2, top, cls.GEAR_SIZE, cls.GEAR_SIZE)

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), self.ROW_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # noqa: N802
        pal = theme_tokens.current()
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        r = opt.rect
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 行背景
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.row_selected))
            painter.drawRoundedRect(QRectF(r).adjusted(2, 1, -2, -1), 5.0, 5.0)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.row_hover))
            painter.drawRoundedRect(QRectF(r).adjusted(2, 1, -2, -1), 5.0, 5.0)

        visible = bool(index.data(_SEL_VIS_ROLE))
        pending = bool(index.data(_SEL_PENDING_ROLE))
        loading = bool(index.data(_SEL_LOADING_ROLE))
        color_hex = str(index.data(_SEL_COLOR_ROLE) or "").strip()
        line_style = str(index.data(_SEL_LINE_STYLE_ROLE) or "line").strip()
        group_name = str(index.data(_SEL_GROUP_ROLE) or "").strip()
        group_col_hex = str(index.data(_SEL_GROUP_COLOR_ROLE) or "").strip()
        name = str(index.data(_SEL_NAME_ROLE) or index.data(_SEL_KEY_ROLE) or "")
        unit = str(index.data(_SEL_UNIT_ROLE) or "").strip()
        val_text = str(index.data(_SEL_VAL_ROLE) or "").strip()

        view = opt.widget
        show_units = bool(getattr(view, "_show_units", True)) if view is not None else True

        # Common Axis 共轴分组左侧细色条标识
        if group_name:
            bar_col = QColor(group_col_hex) if (group_col_hex and QColor(group_col_hex).isValid()) else QColor(pal.accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bar_col)
            painter.drawRoundedRect(QRectF(r.left() + 1.5, r.top() + 3.0, 2.5, r.height() - 6.0), 1.2, 1.2)

        # 1) 左侧可见性复选框
        cr = self.check_rect(r)
        if visible:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_hover if hovered else pal.accent))
            painter.drawRoundedRect(QRectF(cr).adjusted(0.5, 0.5, -0.5, -0.5), 3.5, 3.5)
            mark_pen = QPen(QColor(pal.chk_mark), 1.8)
            mark_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            mark_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(mark_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            mark = QPainterPath()
            mark.moveTo(cr.left() + 3.0, cr.center().y() + 0.4)
            mark.lineTo(cr.center().x() - 0.6, cr.bottom() - 3.0)
            mark.lineTo(cr.right() - 2.6, cr.top() + 3.0)
            painter.drawPath(mark)
        else:
            painter.setPen(QPen(QColor(pal.chk_border_hover if hovered else pal.chk_border_unchecked), 1.4))
            painter.setBrush(QColor(pal.chk_bg_unchecked))
            painter.drawRoundedRect(QRectF(cr).adjusted(0.75, 0.75, -0.75, -0.75), 3.5, 3.5)

        # 2) 颜色 + 线型图例徽标（折线 / 阶梯 / 散点）
        dr = self.dot_rect(r)
        dot_color = QColor(color_hex) if (color_hex and QColor(color_hex).isValid()) else QColor(pal.border_hover)
        painter.save()
        if not visible:
            painter.setOpacity(0.32)
        badge_bg = QColor(dot_color)
        badge_bg.setAlpha(28 if pal.mode == theme_tokens.LIGHT_MODE else 38)
        painter.setPen(QPen(QColor(pal.border), 0.7))
        painter.setBrush(badge_bg)
        painter.drawRoundedRect(QRectF(dr), 3.0, 3.0)

        x0 = dr.left() + 3.0
        x1 = dr.right() - 2.0
        xm = (x0 + x1) * 0.5
        yt = dr.top() + 3.2
        yb = dr.bottom() - 2.2
        ym = (yt + yb) * 0.5
        if line_style == "scatter":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            for px, py in ((x0 + 1.5, yb - 1.2), (xm, yt + 1.5), (x1 - 1.5, ym + 0.6)):
                painter.drawEllipse(QPointF(px, py), 2.0, 2.0)
        elif line_style == "step":
            spen = QPen(dot_color, 1.8)
            spen.setCapStyle(Qt.PenCapStyle.RoundCap)
            spen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(spen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            sp = QPainterPath()
            sp.moveTo(x0, yb)
            sp.lineTo(x0 + (x1 - x0) * 0.36, yb)
            sp.lineTo(x0 + (x1 - x0) * 0.36, yt)
            sp.lineTo(x0 + (x1 - x0) * 0.72, yt)
            sp.lineTo(x0 + (x1 - x0) * 0.72, ym + 1.0)
            sp.lineTo(x1, ym + 1.0)
            painter.drawPath(sp)
        else:
            lpen = QPen(dot_color, 1.9)
            lpen.setCapStyle(Qt.PenCapStyle.RoundCap)
            lpen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(lpen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            lp = QPainterPath()
            lp.moveTo(x0, yb - 0.5)
            lp.lineTo(x0 + (x1 - x0) * 0.38, yt + 0.5)
            lp.lineTo(x0 + (x1 - x0) * 0.68, yb - 1.0)
            lp.lineTo(x1, yt + 1.5)
            painter.drawPath(lp)
        painter.restore()

        # 3) 右侧 ⚙ 样式按钮 & × 移除按钮（放大至 14px，清晰可点）
        rr = self.remove_rect(r)
        gr = self.gear_rect(r)
        hover_part = getattr(view, "_hover_part", "") if view is not None else ""
        hover_row = getattr(view, "_hover_row", -1) if view is not None else -1
        hover_gear = (hovered and hover_part == "gear" and hover_row == index.row())
        hover_rm = (hovered and hover_part == "remove" and hover_row == index.row())

        if hover_gear:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(QRectF(gr), 4.0, 4.0)
        gear_col = pal.accent if hover_gear else (pal.text_primary if (hovered or selected) else pal.text_secondary)
        gear_pm = ui_icons.pixmap("gear", size=14, color=gear_col)
        painter.save()
        painter.setOpacity(1.0 if (hovered or selected) else 0.62)
        painter.drawPixmap(
            QPointF(gr.left() + (gr.width() - 14) * 0.5, gr.top() + (gr.height() - 14) * 0.5),
            gear_pm,
        )
        painter.restore()

        if hover_rm:
            painter.setPen(Qt.PenStyle.NoPen)
            err_bg = QColor(pal.error)
            err_bg.setAlpha(36)
            painter.setBrush(err_bg)
            painter.drawRoundedRect(QRectF(rr), 4.0, 4.0)
        rm_color = pal.error if hover_rm else (pal.text_primary if hovered else pal.text_secondary)
        pm = ui_icons.pixmap("x", size=14, color=rm_color)
        painter.save()
        painter.setOpacity(1.0 if hovered else 0.62)
        painter.drawPixmap(
            QPointF(rr.left() + (rr.width() - 14) * 0.5, rr.top() + (rr.height() - 14) * 0.5),
            pm,
        )
        painter.restore()

        # 4) 紧凑两列布局：左列信号名（可选共轴组标），右列等宽 Y 值 + 单位（或加载中/待加载标签）
        text_left = dr.right() + 7
        text_right = gr.left() - 4
        avail_w = max(0, text_right - text_left)
        if avail_w > 12:
            if loading or pending:
                tag_font = _scaled_font(opt.font, -2.5, weight=QFont.Weight.DemiBold)
                tag_fm = QFontMetrics(tag_font)
                tag_text = "加载中…" if loading else "待加载"
                tag_w = tag_fm.horizontalAdvance(tag_text) + 10
                if avail_w > tag_w + 36:
                    tag_rect = QRectF(text_right - tag_w, r.top() + (r.height() - 17) * 0.5, tag_w, 17)
                    painter.setPen(QPen(QColor(pal.warning if loading else pal.accent_soft_border), 0.9))
                    bg = QColor(pal.warning if loading else pal.accent_soft_bg)
                    if loading:
                        bg.setAlpha(28)
                    painter.setBrush(bg)
                    painter.drawRoundedRect(tag_rect, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(QColor(pal.warning if loading else pal.accent_soft_text))
                    painter.drawText(tag_rect, int(Qt.AlignmentFlag.AlignCenter), tag_text)
                    text_right -= int(tag_w) + 6
                    avail_w = max(0, text_right - text_left)
            elif avail_w >= 84:
                val_display = val_text if (visible and val_text) else "—"
                has_num = bool(visible and val_display != "—")
                unit_suffix = f" {unit}" if (show_units and unit and has_num) else ""
                val_font = QFont(opt.font)
                val_font.setFamily("JetBrains Mono")
                val_font.setStyleHint(QFont.StyleHint.Monospace)
                val_font = _scaled_font(val_font, -1.5, weight=QFont.Weight.Medium)
                val_fm = QFontMetrics(val_font)
                unit_font = _scaled_font(opt.font, -2.2, weight=QFont.Weight.Normal)
                unit_fm = QFontMetrics(unit_font)

                max_val_w = min(142 if unit_suffix else 116, max(56, int(avail_w * 0.50)))
                unit_w = min(46, unit_fm.horizontalAdvance(unit_suffix)) if unit_suffix else 0
                num_budget = max(36, max_val_w - unit_w)
                elided_num = val_fm.elidedText(val_display, Qt.TextElideMode.ElideLeft, num_budget)
                num_w = val_fm.horizontalAdvance(elided_num)
                total_w = min(max_val_w, max(40, num_w + unit_w + 4))

                right_cursor = text_right
                if unit_suffix and unit_w > 0:
                    elided_unit = unit_fm.elidedText(unit_suffix, Qt.TextElideMode.ElideRight, unit_w)
                    actual_uw = unit_fm.horizontalAdvance(elided_unit)
                    u_rect = QRect(right_cursor - actual_uw, r.top(), actual_uw, r.height())
                    painter.setFont(unit_font)
                    painter.setPen(QColor(pal.text_muted))
                    painter.drawText(
                        u_rect,
                        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                        elided_unit,
                    )
                    right_cursor -= actual_uw
                num_rect = QRect(right_cursor - num_w - 2, r.top(), num_w + 2, r.height())
                painter.setFont(val_font)
                painter.setPen(QColor(pal.text_primary if has_num else pal.text_muted))
                painter.drawText(
                    num_rect,
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    elided_num,
                )
                text_right -= total_w + 6
                avail_w = max(0, text_right - text_left)

            name_font = _scaled_font(
                opt.font, -0.5,
                weight=QFont.Weight.DemiBold if visible else QFont.Weight.Normal,
            )
            name_fm = QFontMetrics(name_font)
            is_computed = bool(index.data(_SEL_COMPUTED_ROLE))
            missing_reason = str(index.data(_SEL_MISSING_REASON_ROLE) or "")
            disp_name = f"ƒ {name}" if is_computed else name
            label = f"[{group_name}] {disp_name}" if group_name else disp_name
            painter.setFont(name_font)
            if missing_reason:
                painter.setPen(QColor(pal.text_muted))
            elif visible:
                painter.setPen(QColor(pal.text_primary))
            else:
                painter.setPen(QColor(pal.text_muted))
            painter.drawText(
                QRect(text_left, r.top(), avail_w, r.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                name_fm.elidedText(label, Qt.TextElideMode.ElideRight, avail_w),
            )

        painter.restore()


class _SelectedSignalList(QListWidget):
    """支持内部拖拽排序、从 DBC 树拖入信号、点击热区与 Delete 键移除的已选信号列表。"""

    visibility_toggled = Signal(str, bool)
    color_pick_requested = Signal(str)
    style_requested = Signal(str)
    style_requested_at = Signal(str, QPoint)
    remove_requested = Signal(list)
    signal_selected = Signal(str)
    signal_hovered = Signal(str)
    signal_double_clicked = Signal(str)
    signals_dropped = Signal(list, int)
    order_changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("selectedSignalsList")
        self.setItemDelegate(_SelectedSignalDelegate(self))
        self.setUniformItemSizes(True)
        self.setAlternatingRowColors(False)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._hover_row: int = -1
        self._hover_part: str = ""
        self._hovered_key: str = ""
        self._drop_active: bool = False
        self._show_units: bool = True
        self.model().rowsMoved.connect(self._on_internal_rows_moved)

    def _hit_part(self, item: QListWidgetItem, pos: QPoint) -> str:
        rect = self.visualItemRect(item)
        if _SelectedSignalDelegate.check_rect(rect).adjusted(-3, -4, 3, 4).contains(pos):
            return "check"
        if _SelectedSignalDelegate.dot_rect(rect).adjusted(-2, -4, 2, 4).contains(pos):
            return "dot"
        if _SelectedSignalDelegate.gear_rect(rect).adjusted(-2, -3, 2, 3).contains(pos):
            return "gear"
        if _SelectedSignalDelegate.remove_rect(rect).adjusted(-2, -3, 2, 3).contains(pos):
            return "remove"
        return "body"

    def _on_internal_rows_moved(self, *_args) -> None:
        keys = [
            str(self.item(i).data(_SEL_KEY_ROLE) or "")
            for i in range(self.count())
            if self.item(i) is not None
        ]
        keys = [k for k in keys if k]
        if keys:
            self.order_changed.emit(keys)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                key = str(item.data(_SEL_KEY_ROLE) or "")
                part = self._hit_part(item, pos)
                if part == "check" and key:
                    cur = bool(item.data(_SEL_VIS_ROLE))
                    self.visibility_toggled.emit(key, not cur)
                    event.accept()
                    return
                if part == "dot" and key:
                    self.color_pick_requested.emit(key)
                    event.accept()
                    return
                if part == "gear" and key:
                    self.signal_selected.emit(key)
                    rect = self.visualItemRect(item)
                    gr = _SelectedSignalDelegate.gear_rect(rect)
                    gpos = self.viewport().mapToGlobal(gr.center())
                    self.style_requested_at.emit(key, gpos)
                    self.style_requested.emit(key)
                    event.accept()
                    return
                if part == "remove" and key:
                    self.remove_requested.emit([key])
                    event.accept()
                    return
                if key:
                    self.signal_selected.emit(key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                part = self._hit_part(item, pos)
                key = str(item.data(_SEL_KEY_ROLE) or "")
                if part == "body" and key:
                    self.signal_double_clicked.emit(key)
                    event.accept()
                    return
                if part in ("check", "dot", "gear", "remove"):
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    _PART_TOOLTIPS: dict[str, str] = {
        "check": "显示 / 隐藏曲线",
        "dot": "点击快速修改曲线颜色",
        "gear": "曲线样式 / Y 轴 / 异常值设置",
        "remove": "移出已选信号",
    }

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            item = self.itemAt(pos)
            if item is not None:
                part = self._hit_part(item, pos)
                tip = self._PART_TOOLTIPS.get(part)
                if tip:
                    QToolTip.showText(event.globalPos(), tip, self.viewport())
                    return True
        return super().viewportEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        new_row = self.row(item) if item is not None else -1
        new_part = self._hit_part(item, pos) if item is not None else ""
        new_key = str(item.data(_SEL_KEY_ROLE) or "") if item is not None else ""
        if new_part in ("check", "dot", "gear", "remove"):
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if new_row != self._hover_row or new_part != self._hover_part:
            self._hover_row = new_row
            self._hover_part = new_part
            QToolTip.hideText()
            self.viewport().update()
        if new_key != self._hovered_key:
            self._hovered_key = new_key
            self.signal_hovered.emit(new_key)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if self._hover_row != -1 or self._hover_part:
            self._hover_row = -1
            self._hover_part = ""
            self.viewport().update()
        if self._hovered_key:
            self._hovered_key = ""
            self.signal_hovered.emit("")
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            keys = [
                str(it.data(_SEL_KEY_ROLE) or "")
                for it in self.selectedItems()
                if it is not None and it.data(_SEL_KEY_ROLE)
            ]
            if keys:
                self.remove_requested.emit(keys)
                event.accept()
                return
        super().keyPressEvent(event)

    @staticmethod
    def _decode_signal_mime(mime: QMimeData) -> list[str]:
        if not mime.hasFormat(SIGNAL_DRAG_MIME):
            return []
        try:
            raw = bytes(mime.data(SIGNAL_DRAG_MIME)).decode("utf-8")
            parsed = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return []
        if not isinstance(parsed, list):
            return []
        return [str(k) for k in parsed if k]

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            self._drop_active = True
            self.setProperty("dropActive", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()
            return
        if event.source() is self:
            super().dragEnterEvent(event)
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        if event.source() is self:
            super().dragMoveEvent(event)
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        if self._drop_active:
            self._drop_active = False
            self.setProperty("dropActive", False)
            self.style().unpolish(self)
            self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if self._drop_active:
            self._drop_active = False
            self.setProperty("dropActive", False)
            self.style().unpolish(self)
            self.style().polish(self)
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            keys = self._decode_signal_mime(event.mimeData())
            if keys:
                item = self.itemAt(event.position().toPoint())
                row = self.row(item) if item is not None else self.count()
                self.signals_dropped.emit(keys, row)
                event.acceptProposedAction()
                return
            event.ignore()
            return
        if event.source() is self:
            super().dropEvent(event)
            self._on_internal_rows_moved()
            return
        event.ignore()


class SelectedSignalsPanel(QFrame):
    """右侧 CANalyzer 风格交互图例：正方形色块 + 信号名 + Y 值列 + 按需展开样式设置。"""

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

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("selectedSignalsPanel")
        self.setAcceptDrops(True)
        self._items_by_key: dict[str, QListWidgetItem] = {}
        self._order: list[str] = []
        self._session_active: bool = False
        self._collapsed: bool = False
        self._guard: bool = False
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
        h_row.addWidget(self.btn_clear, 0)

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

        # CANalyzer 风格紧凑双列表头：信号名 | Y 值
        self._col_header = QFrame(self)
        self._col_header.setObjectName("legendColHeader")
        self._col_header.setFixedHeight(22)
        ch_row = QHBoxLayout(self._col_header)
        ch_row.setContentsMargins(10, 0, 44, 0)
        ch_row.setSpacing(6)
        self._lbl_name_col = QLabel("信号名", self._col_header)
        self._lbl_name_col.setObjectName("legendColLabel")
        ch_row.addWidget(self._lbl_name_col, 1)
        self._lbl_val_col = QLabel("Y 值", self._col_header)
        self._lbl_val_col.setObjectName("legendColLabel")
        self._lbl_val_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ch_row.addWidget(self._lbl_val_col, 0)
        outer.addWidget(self._col_header, 0)

        self.list = _SelectedSignalList(self)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.visibility_toggled.connect(self.visibility_toggled.emit)
        self.list.color_pick_requested.connect(self._pick_color)
        self.list.style_requested.connect(self.style_requested.emit)
        self.list.style_requested_at.connect(self.style_requested_at.emit)
        self.list.remove_requested.connect(self.remove_requested.emit)
        self.list.signal_selected.connect(self.signal_selected.emit)
        self.list.signal_hovered.connect(self.signal_hovered.emit)
        self.list.signal_double_clicked.connect(self.signal_double_clicked.emit)
        self.list.signals_dropped.connect(self.signals_dropped.emit)
        self.list.order_changed.connect(self._on_order_changed)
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

        self._sync_header()
        self.apply_theme()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.list.viewport() and event.type() == QEvent.Type.Resize:
            self._empty_label.setGeometry(self.list.viewport().rect().adjusted(10, 8, -10, -8))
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
                    li = QListWidgetItem(self.list)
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
                    self.list.addItem(li)
                    if key in selected_keys:
                        li.setSelected(True)
                    self._items_by_key[key] = li
                    self._order.append(key)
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
        for key, li in self._items_by_key.items():
            row = row_map.get(key)
            base_tip = str(li.data(_SEL_BASE_TIP_ROLE) or "")
            if row is None:
                li.setData(_SEL_VAL_ROLE, "")
                if base_tip:
                    li.setToolTip(base_tip)
                continue
            unit = str(row.get("unit") or "").strip()
            dec = row.get("decimals")
            dec_i = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None
            li.setData(_SEL_UNIT_ROLE, unit)
            u_sfx = f" {unit}" if unit else ""
            vc = row.get("val_c")
            va = row.get("val_a")
            vb = row.get("val_b")
            dv = row.get("delta")
            hv = row.get("hover_val")
            if single_on and ab_on and dv is not None:
                val_str = f"{_fmt_legend_val(vc, decimals=dec_i)} ({_fmt_legend_val(dv, signed=True, decimals=dec_i)})"
            elif single_on:
                val_str = _fmt_legend_val(vc, decimals=dec_i)
            elif ab_on:
                if dv is not None:
                    val_str = _fmt_legend_val(dv, signed=True, decimals=dec_i)
                elif va is not None:
                    val_str = _fmt_legend_val(va, decimals=dec_i)
                elif vb is not None:
                    val_str = _fmt_legend_val(vb, decimals=dec_i)
                else:
                    val_str = "—"
            else:
                val_str = _fmt_legend_val(hv, decimals=dec_i)
            li.setData(_SEL_VAL_ROLE, val_str)
            # Tooltip 展示完整 C / A / B / ΔY 数值
            extra: list[str] = []
            if single_on:
                extra.append(f"C: {_fmt_legend_val(vc, decimals=dec_i)}{u_sfx}")
            if ab_on:
                if va is not None:
                    extra.append(f"A: {_fmt_legend_val(va, decimals=dec_i)}{u_sfx}")
                if vb is not None:
                    extra.append(f"B: {_fmt_legend_val(vb, decimals=dec_i)}{u_sfx}")
                if dv is not None:
                    extra.append(f"ΔY: {_fmt_legend_val(dv, signed=True, decimals=dec_i)}{u_sfx}")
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

    def set_palette_id(self, palette_id: str | None) -> None:
        self._palette_id = color_palettes.get_palette(palette_id).id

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

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        act_units = menu.addAction("Y 值后显示单位")
        act_units.setCheckable(True)
        act_units.setChecked(self.show_units())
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
            act_group = None
            act_ungroup = None
            act_rename_grp = None
            if self._session_active:
                act_solo = menu.addAction(ui_icons.icon("waveform", size=14), "仅看此曲线（独奏）")
                act_style = menu.addAction(ui_icons.icon("gear", size=14), "曲线样式 / Y 轴 / 异常值剔除…")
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
            chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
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
            chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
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

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._collapsed else "chevron-down", size=15)
        )
        self.btn_style_toggle.setIcon(ui_icons.icon("gear", size=15))
        self.btn_clear.setIcon(ui_icons.icon("trash", size=15))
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
        self.list.viewport().update()


class _DockInspectorDrawer(QFrame):
    """右侧图例底部的按需展开设置抽屉（默认收起零占位，接口与 SlideDrawer 完全兼容）。"""

    visibility_changed = Signal(bool)
    page_changed = Signal(str)
    close_requested = Signal()
    width_changed = Signal(int)

    def __init__(self, *, target_width: int = 304, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dockInspectorDrawer")
        self._target_width = int(target_width)
        self._pages: dict[str, tuple[str, QWidget]] = {}
        self._active_page: str | None = None
        self._is_open: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("dockDrawerHeader")
        self._header.setFixedHeight(32)
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(10, 0, 6, 0)
        h_row.setSpacing(6)
        self._title_label = QLabel("", self._header)
        self._title_label.setObjectName("dockDrawerTitle")
        h_row.addWidget(self._title_label, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setIconSize(QSize(14, 14))
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setToolTip("收起设置面板")
        self._btn_close.clicked.connect(self._on_close_clicked)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack, 1)

        self.setVisible(False)
        self.apply_theme()

    def target_width(self) -> int:
        w = int(self.width())
        return w if (self.isVisible() and w >= 220) else self._target_width

    def is_animating(self) -> bool:
        return False

    def is_open(self) -> bool:
        return bool(self._is_open)

    def active_page(self) -> str | None:
        return self._active_page if self._is_open else None

    def register_page(self, name: str, title: str, widget: QWidget) -> None:
        self._pages[str(name)] = (str(title), widget)
        self._stack.addWidget(widget)

    def open_page(self, name: str, *, animate: bool = True) -> None:  # noqa: ARG002
        key = str(name)
        if key not in self._pages:
            return
        title, widget = self._pages[key]
        prev_open = self._is_open
        prev_page = self._active_page
        self._active_page = key
        self._is_open = True
        self._title_label.setText(title)
        self._stack.setCurrentWidget(widget)
        self.setVisible(True)
        if not prev_open:
            self.visibility_changed.emit(True)
        if prev_page != key or not prev_open:
            self.page_changed.emit(key)

    def close_drawer(self, *, animate: bool = True) -> None:  # noqa: ARG002
        if not self._is_open and not self.isVisible():
            return
        self._is_open = False
        self.setVisible(False)
        self.visibility_changed.emit(False)

    def _on_close_clicked(self) -> None:
        self.close_drawer()
        self.close_requested.emit()

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=14))
        self.setStyleSheet(
            f"QFrame#dockInspectorDrawer {{ background: {pal.surface}; "
            f"border-top: 1px solid {pal.border}; }}"
            f"QFrame#dockDrawerHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#dockDrawerTitle {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
        )


class XyPlotCanvas(QWidget):
    """自定义 X 轴信号 × Y 轴信号（类 CANalyzer X-Y Mode）交互画布。

    支持：散点云图 / 时序轨迹连线、滚轮双轴缩放、左键平移、右键框选放大、双击复位、
    水平(Y)/垂直(X)平行参考线、以及 PNG 截图导出。
    """

    context_menu_requested = Signal(QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("xyPlotCanvas")
        self.setMouseTracking(True)
        self._x_label: str = ""
        self._x_unit: str = ""
        self._y_unit: str = ""
        self._series: list[dict] = []  # [{key, name, unit, color, width, x, y, t, raw_count}]
        self._draw_style: str = "scatter"  # "scatter" | "line"
        self._align_mode: str = "zoh"
        self._ref_lines: list[ReferenceLine] = []
        self._full_x: list[float] = [0.0, 1.0]
        self._full_y: list[float] = [0.0, 1.0]
        self._view_x: list[float] = [0.0, 1.0]
        self._view_y: list[float] = [0.0, 1.0]
        self._empty_msg: str = "请在右侧「坐标轴与视图 → X 轴」选择 X 轴信号，并确保至少还有 1 条可见 Y 信号"
        self._hover_pos: QPointF | None = None
        self._drag_anchor: QPointF | None = None
        self._drag_orig_x: list[float] = [0.0, 1.0]
        self._drag_orig_y: list[float] = [0.0, 1.0]
        self._select_anchor: QPointF | None = None
        self._select_pos: QPointF | None = None
        self._last_context_pos: QPointF | None = None

    def set_xy_data(self, *, x_label: str, x_unit: str, series: list[dict],
                    draw_style: str = "scatter", align_mode: str = "zoh",
                    ref_lines: list[ReferenceLine] | None = None,
                    reset_view: bool = True,
                    empty_message: str | None = None) -> None:
        self._x_label = str(x_label or "")
        self._x_unit = str(x_unit or "").strip()
        self._series = list(series or [])
        self._draw_style = "line" if draw_style == "line" else "scatter"
        self._align_mode = str(align_mode or "zoh")
        if empty_message is not None:
            self._empty_msg = str(empty_message)
        elif not self._series:
            self._empty_msg = "请在上方分别选择 X 轴信号与 Y 轴信号"
        if ref_lines is not None:
            self._ref_lines = list(ref_lines)
        units = {str(s.get("unit") or "").strip() for s in self._series if str(s.get("unit") or "").strip()}
        self._y_unit = next(iter(units)) if len(units) == 1 else ("混合单位" if len(units) > 1 else "")

        xs: list[float] = []
        ys: list[float] = []
        for s in self._series:
            xs.extend(float(v) for v in (s.get("x") or []) if _finite(v))
            ys.extend(float(v) for v in (s.get("y") or []) if _finite(v))
        if xs and ys:
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            xpad = (x1 - x0) * 0.05 if x1 > x0 else max(1.0, abs(x0) * 0.1)
            ypad = (y1 - y0) * 0.06 if y1 > y0 else max(1.0, abs(y0) * 0.1)
            self._full_x = list(_safe_range(x0 - xpad, x1 + xpad))
            self._full_y = list(_safe_range(y0 - ypad, y1 + ypad))
        else:
            self._full_x = [0.0, 1.0]
            self._full_y = [0.0, 1.0]
        if reset_view:
            self._view_x = list(self._full_x)
            self._view_y = list(self._full_y)
        self.update()

    def set_draw_style(self, style: str) -> None:
        self._draw_style = "line" if style == "line" else "scatter"
        self.update()

    def set_reference_lines(self, lines: list[ReferenceLine]) -> None:
        self._ref_lines = list(lines or [])
        self.update()

    def series_data(self) -> list[dict]:
        return list(self._series)

    def fit_all(self) -> None:
        self._view_x = list(self._full_x)
        self._view_y = list(self._full_y)
        self.update()

    def fit_x(self) -> None:
        self._view_x = list(self._full_x)
        self.update()

    def fit_y(self) -> None:
        self._view_y = list(self._full_y)
        self.update()

    def _plot_area(self) -> QRectF:
        left = 74.0
        top = 34.0
        right = max(left + 20.0, self.width() - 22.0)
        bottom = max(top + 20.0, self.height() - 48.0)
        return QRectF(left, top, right - left, bottom - top)

    def hit_xy_at(self, pos: QPointF | None) -> tuple[float | None, float | None]:
        if pos is None:
            return None, None
        rect = self._plot_area()
        if rect.width() <= 2 or rect.height() <= 2 or not rect.contains(pos):
            return None, None
        fx = (pos.x() - rect.left()) / rect.width()
        fy = (rect.bottom() - pos.y()) / rect.height()
        xv = self._view_x[0] + fx * (self._view_x[1] - self._view_x[0])
        yv = self._view_y[0] + fy * (self._view_y[1] - self._view_y[0])
        return xv, yv

    def paintEvent(self, _event) -> None:  # noqa: N802
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.fillRect(self.rect(), QColor(pal.plot_bg))

        rect = self._plot_area()
        if not self._series or all(not (s.get("x") or []) for s in self._series):
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(self.rect().adjusted(24, 24, -24, -24),
                             int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                             self._empty_msg)
            painter.end()
            return

        painter.fillRect(rect, QColor(pal.plot_lane_even))
        x0, x1 = _safe_range(self._view_x[0], self._view_x[1])
        y0, y1 = _safe_range(self._view_y[0], self._view_y[1])
        xspan = max(1e-12, x1 - x0)
        yspan = max(1e-12, y1 - y0)

        def _px(xv: float) -> float:
            return rect.left() + (xv - x0) / xspan * rect.width()

        def _py(yv: float) -> float:
            return rect.bottom() - (yv - y0) / yspan * rect.height()

        # 网格与刻度
        tick_font = _scaled_font(self.font(), -1.8)
        painter.setFont(tick_font)
        grid_pen = QPen(QColor(pal.plot_grid), 1.0, Qt.PenStyle.DotLine)
        axis_text = QColor(pal.plot_axis_text)

        xticks, xdec = _nice_ticks(x0, x1, max(3, int(rect.width() // 110)))
        for xv in xticks:
            px = _px(xv)
            if rect.left() - 1 <= px <= rect.right() + 1:
                painter.setPen(grid_pen)
                painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
                painter.setPen(axis_text)
                painter.drawText(QRectF(px - 42.0, rect.bottom() + 4.0, 84.0, 16.0),
                                 int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                                 _fmt_num(xv, xdec))

        yticks, ydec = _nice_ticks(y0, y1, max(3, int(rect.height() // 70)))
        for yv in yticks:
            py = _py(yv)
            if rect.top() - 1 <= py <= rect.bottom() + 1:
                painter.setPen(grid_pen)
                painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
                painter.setPen(axis_text)
                painter.drawText(QRectF(4.0, py - 8.0, rect.left() - 10.0, 16.0),
                                 int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                                 _fmt_num(yv, ydec))

        # X 轴底部名称 + 单位
        title_font = _scaled_font(self.font(), -1.2, weight=QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(pal.text_secondary))
        x_title = f"X: {self._x_label}{f' [{self._x_unit}]' if self._x_unit else ''}"
        painter.drawText(QRectF(rect.left(), rect.bottom() + 22.0, rect.width(), 20.0),
                         int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), x_title)

        # 顶部摘要胶囊（Y 信号清单 + 点数 + 对齐模式）
        total_pts = sum(len(s.get("x") or []) for s in self._series)
        raw_pts = sum(int(s.get("raw_count") or len(s.get("x") or [])) for s in self._series)
        hdr_text = (
            f"X-Y 视图 · {'轨迹连线' if self._draw_style == 'line' else '散点'} · "
            f"{'线性插值' if self._align_mode == 'linear' else 'ZOH'} · "
            f"显示 {total_pts:,} / 原始 {raw_pts:,} 点"
        )
        if self._y_unit:
            hdr_text += f" · Y [{self._y_unit}]"
        painter.setFont(_scaled_font(self.font(), -1.8))
        painter.setPen(QColor(pal.text_muted))
        painter.drawText(QRectF(rect.left(), 6.0, rect.width(), 22.0),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), hdr_text)

        # 绘制各 Y 曲线（散点或轨迹）
        painter.save()
        painter.setClipRect(rect)
        for s in self._series:
            xs = s.get("x") or []
            ys = s.get("y") or []
            n = min(len(xs), len(ys))
            if n == 0:
                continue
            col = QColor(str(s.get("color") or pal.accent))
            lw = max(1.0, float(s.get("width", 1.6) or 1.6))
            if self._draw_style == "line" and n >= 2:
                pen = QPen(col, lw)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                path = QPainterPath()
                path.moveTo(_px(xs[0]), _py(ys[0]))
                for i in range(1, n):
                    path.lineTo(_px(xs[i]), _py(ys[i]))
                painter.drawPath(path)
                # 起止点标记：绿点起点、红点终点
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(pal.success))
                painter.drawEllipse(QPointF(_px(xs[0]), _py(ys[0])), 3.6, 3.6)
                painter.setBrush(QColor(pal.error))
                painter.drawEllipse(QPointF(_px(xs[-1]), _py(ys[-1])), 3.6, 3.6)
            else:
                dot_c = QColor(col)
                dot_c.setAlpha(210 if n < 2000 else 165)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(dot_c)
                rad = 2.4 if n < 1500 else (1.9 if n < 5000 else 1.5)
                for i in range(n):
                    px = _px(xs[i])
                    py = _py(ys[i])
                    if rect.left() - 3 <= px <= rect.right() + 3 and rect.top() - 3 <= py <= rect.bottom() + 3:
                        painter.drawEllipse(QPointF(px, py), rad, rad)

        # 绘制平行参考线（同时支持水平 Y 阈值与垂直 X 阈值）
        tag_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        tag_fm = QFontMetrics(tag_font)
        vis_y_keys = {str(s.get("key") or "") for s in self._series}
        for line in self._ref_lines:
            if not line.visible:
                continue
            col = QColor(line.color) if QColor(line.color).isValid() else QColor(pal.error)
            pen = QPen(col, max(0.8, float(line.width)))
            pen.setStyle(_qt_pen_style(line.pen_style))
            bg = QColor(255, 255, 255, 232) if is_light else QColor(22, 26, 33, 224)
            if line.axis == "x":
                if x0 <= line.value <= x1:
                    px = _px(line.value)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
                    txt = f"{line.label} · {_fmt_num(line.value, 6)}" if line.label else _fmt_num(line.value, 6)
                    tw = tag_fm.horizontalAdvance(txt) + 10.0
                    pill = QRectF(min(rect.right() - tw - 4.0, px + 4.0), rect.top() + 6.0, tw, 17.0)
                    painter.setPen(QPen(col, 1.0))
                    painter.setBrush(bg)
                    painter.drawRoundedRect(pill, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(col)
                    painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), txt)
            else:
                if line.target_key and line.target_key not in vis_y_keys:
                    continue
                if y0 <= line.value <= y1:
                    py = _py(line.value)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
                    txt = f"{line.label} · {_fmt_num(line.value, 6)}" if line.label else _fmt_num(line.value, 6)
                    tw = tag_fm.horizontalAdvance(txt) + 10.0
                    pill = QRectF(rect.right() - tw - 6.0, max(rect.top() + 4.0, py - 19.0), tw, 17.0)
                    painter.setPen(QPen(col, 1.0))
                    painter.setBrush(bg)
                    painter.drawRoundedRect(pill, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(col)
                    painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), txt)

        # 悬停十字准星与坐标 HUD
        if self._hover_pos is not None and rect.contains(self._hover_pos) and self._select_anchor is None:
            hx, hy = self._hover_pos.x(), self._hover_pos.y()
            cpen = QPen(QColor(pal.plot_crosshair), 1.0, Qt.PenStyle.DashLine)
            painter.setPen(cpen)
            painter.drawLine(QPointF(hx, rect.top()), QPointF(hx, rect.bottom()))
            painter.drawLine(QPointF(rect.left(), hy), QPointF(rect.right(), hy))
            xv, yv = self.hit_xy_at(self._hover_pos)
            if xv is not None and yv is not None:
                hud = f"X={_fmt_num(xv, 5)}  Y={_fmt_num(yv, 5)}"
                hw = tag_fm.horizontalAdvance(hud) + 14.0
                hr = QRectF(min(rect.right() - hw - 6.0, hx + 10.0),
                            max(rect.top() + 6.0, hy - 26.0), hw, 20.0)
                painter.setPen(QPen(QColor(pal.border_hover), 1.0))
                painter.setBrush(QColor(pal.surface))
                painter.drawRoundedRect(hr, 4.0, 4.0)
                painter.setFont(tag_font)
                painter.setPen(QColor(pal.text_primary))
                painter.drawText(hr, int(Qt.AlignmentFlag.AlignCenter), hud)

        # 框选放大选框
        if self._select_anchor is not None and self._select_pos is not None:
            sel = QRectF(self._select_anchor, self._select_pos).normalized()
            fill = QColor(pal.accent)
            fill.setAlpha(36)
            painter.setPen(QPen(QColor(pal.accent), 1.2))
            painter.setBrush(fill)
            painter.drawRect(sel)

        painter.restore()
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.end()

    def wheelEvent(self, event) -> None:  # noqa: N802
        rect = self._plot_area()
        pos = event.position()
        if not rect.contains(pos):
            return
        dy = event.angleDelta().y()
        if dy == 0:
            return
        factor = 0.82 if dy > 0 else 1.22
        fx = max(0.0, min(1.0, (pos.x() - rect.left()) / max(1.0, rect.width())))
        fy = max(0.0, min(1.0, (rect.bottom() - pos.y()) / max(1.0, rect.height())))
        cx = self._view_x[0] + fx * (self._view_x[1] - self._view_x[0])
        cy = self._view_y[0] + fy * (self._view_y[1] - self._view_y[0])
        nx_span = max(1e-12, (self._view_x[1] - self._view_x[0]) * factor)
        ny_span = max(1e-12, (self._view_y[1] - self._view_y[0]) * factor)
        self._view_x = [cx - fx * nx_span, cx + (1.0 - fx) * nx_span]
        self._view_y = [cy - fy * ny_span, cy + (1.0 - fy) * ny_span]
        self.update()
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            self._select_anchor = pos
            self._select_pos = pos
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            event.accept()
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._drag_anchor = pos
            self._drag_orig_x = list(self._view_x)
            self._drag_orig_y = list(self._view_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._select_anchor is not None:
            self._select_pos = pos
            self.update()
            return
        if self._drag_anchor is not None:
            rect = self._plot_area()
            dx = pos.x() - self._drag_anchor.x()
            dy = pos.y() - self._drag_anchor.y()
            xspan = self._drag_orig_x[1] - self._drag_orig_x[0]
            yspan = self._drag_orig_y[1] - self._drag_orig_y[0]
            sx = -dx / max(1.0, rect.width()) * xspan
            sy = dy / max(1.0, rect.height()) * yspan
            self._view_x = [self._drag_orig_x[0] + sx, self._drag_orig_x[1] + sx]
            self._view_y = [self._drag_orig_y[0] + sy, self._drag_orig_y[1] + sy]
            self.update()
            return
        self._hover_pos = pos
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._select_anchor is not None and event.button() == Qt.MouseButton.RightButton:
            anchor = self._select_anchor
            pos = self._select_pos or anchor
            self._select_anchor = None
            self._select_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if abs(pos.x() - anchor.x()) < 4.0 and abs(pos.y() - anchor.y()) < 4.0:
                self._last_context_pos = QPointF(pos)
                self.update()
                self.context_menu_requested.emit(event.globalPosition().toPoint())
                event.accept()
                return
            rect = self._plot_area()
            sel = QRectF(anchor, pos).normalized().intersected(rect)
            if sel.width() >= 6.0 and sel.height() >= 6.0:
                x0, y1 = self.hit_xy_at(sel.topLeft())
                x1, y0 = self.hit_xy_at(sel.bottomRight())
                if x0 is not None and x1 is not None and y0 is not None and y1 is not None:
                    self._view_x = list(_safe_range(min(x0, x1), max(x0, x1)))
                    self._view_y = list(_safe_range(min(y0, y1), max(y0, y1)))
            self.update()
            event.accept()
            return
        if self._drag_anchor is not None and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._drag_anchor = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.fit_all()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_pos = None
        self.update()
        super().leaveEvent(event)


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
        needle = str(query or "").strip().lower()
        self._guard = True
        try:
            self.list_widget.clear()
            for entry in self._all_items:
                key = str(entry.get("key") or "")
                sig = str(entry.get("signal") or key)
                msg = str(entry.get("message") or "")
                unit = str(entry.get("unit") or "").strip()
                in_other = bool(entry.get("in_other_tabs"))
                hay = f"{sig} {msg} {unit} {key}".lower()
                if needle and needle not in hay:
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


# ---------------------------------------------------------------------------
# v1.0.0 组件：紧凑信号胶囊条（叠加/单轴/X-Y）、浮动游标条、浮动视图设置弹层
# ---------------------------------------------------------------------------
class SignalChipStrip(QFrame):
    """非泳道模式（叠加 / 单轴 / X-Y）下位于画布顶部的紧凑信号胶囊条。"""

    signal_selected = Signal(str)
    color_requested = Signal(str)
    style_requested = Signal(str, QPoint)
    visibility_toggled = Signal(str, bool)
    add_signal_requested = Signal()
    add_computed_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("signalChipStrip")
        self.setFixedHeight(42)
        self._items: list[dict] = []
        self._selected_key: str | None = None
        self._val_labels: dict[str, QLabel] = {}
        self._chip_frames: dict[str, QFrame] = {}

        outer = QHBoxLayout(self)
        outer.setContentsMargins(10, 0, 10, 0)
        outer.setSpacing(6)

        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._host = QWidget(self._scroll)
        self._host.setStyleSheet("background: transparent;")
        self._row = QHBoxLayout(self._host)
        self._row.setContentsMargins(0, 6, 0, 6)
        self._row.setSpacing(6)
        self._row.addStretch(1)
        self._scroll.setWidget(self._host)
        outer.addWidget(self._scroll, 1)

        self.btn_add_sig = QToolButton(self)
        self.btn_add_sig.setObjectName("signalChipAddBtn")
        self.btn_add_sig.setText("+ 信号")
        self.btn_add_sig.setFixedHeight(26)
        self.btn_add_sig.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_sig.clicked.connect(self.add_signal_requested.emit)
        outer.addWidget(self.btn_add_sig, 0)

        self.btn_add_calc = QToolButton(self)
        self.btn_add_calc.setObjectName("signalChipAddBtn")
        self.btn_add_calc.setText("ƒ 公式")
        self.btn_add_calc.setFixedHeight(26)
        self.btn_add_calc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_calc.clicked.connect(self.add_computed_requested.emit)
        outer.addWidget(self.btn_add_calc, 0)

    def set_items(self, items: list[dict], *, selected_key: str | None = None) -> None:
        self._items = list(items or [])
        self._selected_key = selected_key
        self._rebuild()

    def set_selected_key(self, key: str | None) -> None:
        self._selected_key = key
        for k, card in self._chip_frames.items():
            card.setProperty("selected", k == key)
            card.style().unpolish(card)
            card.style().polish(card)

    def update_readouts(self, values: dict[str, str]) -> None:
        for k, lbl in self._val_labels.items():
            txt = values.get(k, "")
            lbl.setText(txt)
            lbl.setVisible(bool(txt))

    def _rebuild(self) -> None:
        self._val_labels.clear()
        self._chip_frames.clear()
        while self._row.count() > 0:
            it = self._row.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        pal = theme_tokens.current()
        for item in self._items:
            key = str(item.get("key") or "")
            name = str(item.get("name") or key)
            color = str(item.get("color") or pal.accent)
            vis = bool(item.get("visible", True))
            val_txt = str(item.get("value") or "")
            card = QFrame(self._host)
            card.setObjectName("signalChipCard")
            card.setFixedHeight(28)
            card.setProperty("selected", key == self._selected_key)
            card.setProperty("hiddenSig", not vis)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(0, 0, 5, 0)
            cl.setSpacing(6)

            bar = QToolButton(card)
            bar.setFixedSize(6, 26)
            bar.setCursor(Qt.CursorShape.PointingHandCursor)
            bar.setToolTip("修改颜色")
            bar.setStyleSheet(
                f"QToolButton {{ background: {color}; border: none; "
                f"border-top-left-radius: 6px; border-bottom-left-radius: 6px; }}"
            )
            bar.clicked.connect(lambda _c=False, k=key: self.color_requested.emit(k))
            cl.addWidget(bar, 0)

            btn_name = QToolButton(card)
            btn_name.setText(f"ƒ {name}" if key.startswith("calc/") else name)
            btn_name.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_name.setStyleSheet(
                f"QToolButton {{ background: transparent; border: none; padding: 0px 2px; "
                f"font-size: 12px; font-weight: 600; "
                f"color: {pal.text_primary if vis else pal.text_muted}; }}"
            )
            btn_name.clicked.connect(lambda _c=False, k=key: self.signal_selected.emit(k))
            cl.addWidget(btn_name, 0)

            lbl_val = QLabel(val_txt, card)
            lbl_val.setStyleSheet(
                f"QLabel {{ background: transparent; color: {pal.text_secondary}; "
                f"font-size: 11px; font-family: 'SF Mono', Menlo, Consolas, monospace; }}"
            )
            lbl_val.setVisible(bool(val_txt))
            cl.addWidget(lbl_val, 0)
            self._val_labels[key] = lbl_val

            btn_eye = QToolButton(card)
            btn_eye.setIcon(ui_icons.icon("eye" if vis else "eye-off", size=13))
            btn_eye.setIconSize(QSize(13, 13))
            btn_eye.setFixedSize(20, 20)
            btn_eye.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_eye.setStyleSheet("QToolButton { background: transparent; border: none; }")
            btn_eye.clicked.connect(lambda _c=False, k=key, nv=(not vis): self.visibility_toggled.emit(k, nv))
            cl.addWidget(btn_eye, 0)

            btn_more = QToolButton(card)
            btn_more.setIcon(ui_icons.icon("more", size=13))
            btn_more.setIconSize(QSize(13, 13))
            btn_more.setFixedSize(20, 20)
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_more.setStyleSheet("QToolButton { background: transparent; border: none; }")
            btn_more.clicked.connect(
                lambda _c=False, k=key, b=btn_more: self.style_requested.emit(
                    k, b.mapToGlobal(QPoint(b.width() // 2, b.height() + 4))
                )
            )
            cl.addWidget(btn_more, 0)

            self._chip_frames[key] = card
            self._row.addWidget(card, 0)
        self._row.addStretch(1)

    def apply_theme(self) -> None:
        self._rebuild()


class CursorFloatStrip(QFrame):
    """画布顶部居中的轻浮游标读数条（仅在单游尺 C 或 A/B 双游标开启时显身）。"""

    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cursorFloatStrip")
        self.setFixedHeight(28)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 8, 0)
        row.setSpacing(10)

        self.lbl_summary = QLabel("", self)
        self.lbl_summary.setTextFormat(Qt.TextFormat.RichText)
        row.addWidget(self.lbl_summary, 0)

        self.btn_clear = QToolButton(self)
        self.btn_clear.setObjectName("plotIconBtn")
        self.btn_clear.setFixedSize(20, 20)
        self.btn_clear.setIconSize(QSize(12, 12))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setToolTip("清除游标 (Esc)")
        self.btn_clear.clicked.connect(self.clear_requested.emit)
        row.addWidget(self.btn_clear, 0)
        self.setVisible(False)
        self.apply_theme()

    def update_payload(self, payload: dict) -> None:
        pal = theme_tokens.current()
        a_col = pal.accent if pal.mode == theme_tokens.DARK_MODE else "#245B7A"
        b_col = pal.warning if pal.mode == theme_tokens.DARK_MODE else "#C24D2C"
        muted = pal.text_muted
        fmt = str(payload.get("time_format") or "relative_s")
        t_min_str = str(payload.get("t_min_str") or "") or None
        raw_min = float(payload.get("raw_min") or 0.0)
        cross_day = bool(payload.get("cross_day", False))

        def _fmt_t(val) -> str:
            if val is None or not _finite(val):
                return ""
            return format_tick_time(
                float(val), fmt, t_min_str, decimals=3, raw_min=raw_min, include_date=cross_day,
            )

        ca = _fmt_t(payload.get("cursor_a"))
        cb = _fmt_t(payload.get("cursor_b"))
        cc = _fmt_t(payload.get("cursor_c"))
        dt_val = payload.get("dt")
        freq_val = payload.get("freq_hz")
        ab_on = bool(payload.get("ab_enabled"))
        c_on = bool(payload.get("single_enabled"))
        parts: list[str] = []
        if ab_on and (ca or cb):
            if ca:
                parts.append(f"<span style='color:{a_col};font-weight:700'>A</span> {ca}")
            if cb:
                parts.append(f"<span style='color:{b_col};font-weight:700'>B</span> {cb}")
            if dt_val is not None and _finite(dt_val):
                parts.append(f"<span style='color:{muted}'>Δt</span> <b>{_format_delta_time(float(dt_val))}</b>")
            if freq_val is not None and _finite(freq_val):
                fv = float(freq_val)
                f_str = f"{fv:.3f} Hz" if fv < 100.0 else f"{fv:.1f} Hz"
                parts.append(f"<span style='color:{muted}'>f</span> {f_str}")
        elif c_on and cc:
            parts.append(f"<span style='color:{a_col};font-weight:700'>C</span> {cc}")
        if parts:
            self.lbl_summary.setText("&nbsp;&nbsp;&nbsp;".join(parts))
            self.adjustSize()
            self.setVisible(True)
        else:
            self.setVisible(False)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.btn_clear.setIcon(ui_icons.icon("x", size=12, color=pal.text_muted))


class ViewStylePopover(QFrame):
    """点击悬浮条「视图 / 参考线」时弹出的轻量上下文浮层（动态承载 AxisViewPanel，零状态重复）。"""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("viewStylePopover")
        self.setFixedWidth(332)
        self.setMaximumHeight(520)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)
        self._hosted: QWidget | None = None

    def host_widget(self, w: QWidget) -> None:
        if self._hosted is w and w.parentWidget() is self:
            return
        self._hosted = w
        w.setParent(self)
        w.setVisible(True)
        self._lay.addWidget(w, 1)

    def show_above(self, anchor_global: QPoint) -> None:
        self.adjustSize()
        h = min(500, max(360, self.sizeHint().height()))
        self.resize(332, h)
        screen = QApplication.screenAt(anchor_global) or QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen is not None else QRect(0, 0, 1440, 900)
        x = max(geo.left() + 8, min(anchor_global.x() - self.width() // 2, geo.right() - self.width() - 8))
        y = max(geo.top() + 8, anchor_global.y() - self.height() - 8)
        self.move(x, y)
        self.show()
        self.raise_()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.closed.emit()


# ---------------------------------------------------------------------------
# 新增组件 4：PreviewWorkspace（嵌入主窗口的预览工作区 · 全宽泳道 + 悬浮仪表条）
# ---------------------------------------------------------------------------
class PreviewWorkspace(QWidget):
    """可嵌入 MainWindow 的全宽波形分析工作区（泳道内嵌顶条 + 底部悬浮仪表条 + 上下文浮层）。"""

    sidebar_toggle_requested = Signal()
    maximize_toggle_requested = Signal(bool)
    export_html_requested = Signal()
    refresh_requested = Signal()
    start_preview_requested = Signal()
    cancel_preview_requested = Signal()
    signals_dropped = Signal(list)
    quick_add_signals_requested = Signal(list)
    copy_from_tab_requested = Signal(int)
    plot_state_changed = Signal(set, dict)
    settings_changed = Signal(dict)
    time_format_changed = Signal(str)
    budget_retry_requested = Signal(int)
    reduce_selection_requested = Signal()
    no_cache_requested = Signal()
    ref_line_deleted = Signal(object)
    new_computed_requested = Signal()

    def __init__(self, *, time_format: str = "relative_s",
                 time_format_choices: list[tuple[str, str]] | None = None,
                 cache_budget_mb: int = 200,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("previewWorkspace")
        self.setAcceptDrops(True)

        self._session = None
        self._info: dict = {}
        self._stats: list[dict] = []
        self._config: dict = {}
        self._initial_keys: list[str] = []
        self._format_meta: dict = {}
        self._static_data: dict | None = None
        self._on_refetch = None
        self._cache_budget_mb = int(cache_budget_mb or 200)
        self._cache_bytes = 0
        self._cache_hit = False
        self._time_format = str(time_format or "relative_s")
        self._choices = list(time_format_choices or TIME_FORMAT_CHOICES)
        saved = load_view_settings()
        self._view_settings = {k: v for k, v in saved.items() if k not in ("visible", "order")}
        self._error_code: str | None = None
        self._closed = False
        self._session_gen: int = 0
        self._add_worker: AddSignalsWorker | None = None
        self._pending_keys: list[str] = []
        self._prefetch_idle_ticks = 0
        self._loading_keys: set[str] = set()
        self._cancelled_loading_keys: set[str] = set()
        self._warm_pyramid_keys: set[str] = set()
        self._materialized_computed_json: dict[str, str] = {}
        self._last_drawer_sig: tuple | None = None
        self._prefetch_seen_busy = False
        self._last_time_format_ms = 0.0
        self._solo_backup: dict[str, bool] | None = None
        self._solo_key: str | None = None
        self._minimap_user_pref: bool | None = None  # None=缩放时自动显示，True/False=用户强制
        self._overview_populated = False
        self._drawer_guard = False
        self._maximized: bool = False
        self._layout_animating: bool = False
        self._drawer_animating: bool = False
        self._legend_visible: bool = False
        self._legend_saved_width: int = 304
        self._right_saved_heights: dict[str, int] = {"selected": 360, "axis": 260, "drawer": 240}
        self._streaming_preview_active: bool = False
        self._prefetch_pending_refresh: bool = False
        self._uncached_keys: set[str] = set()
        self._show_units: bool = bool(self._view_settings.get("show_units", True))
        self._palette_id: str = color_palettes.get_palette(
            str(self._view_settings.get("palette_id") or "")
        ).id
        self._x_mode: str = "time"        # "time" | "xy"
        self._xy_x_key: str | None = None
        self._xy_y_keys: list[str] = []   # 第一项为主 Y 轴，后续为可选叠加 Y 轴
        self._xy_align: str = "zoh"
        self._xy_style: str = "scatter"
        self._xy_bar_guard: bool = False
        self._xy_dirty: bool = True
        self._xy_has_plotted: bool = False
        self._computed_specs: dict[str, computed_expr.ComputedSignalSpec] = {}
        self._computed_errors: dict[str, str] = {}

        self._build_ui()
        self._setup_shortcuts()

        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setInterval(250)
        self._prefetch_timer.timeout.connect(self._poll_prefetch)

        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(300)
        self._settings_timer.timeout.connect(self._save_view_settings_now)

        self.apply_theme()

    # ----------------------------------------------------------- 构建 UI ----
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 多视图标签栏（共享同一 PlotSession，按当前视图懒加载） ----
        self.tab_strip = view_tabs.ViewTabStrip(self)
        outer.addWidget(self.tab_strip, 0)

        # ---- Tier-2 Local Plot Toolbar (42px) ----
        self.setMinimumWidth(420)
        self.local_bar = QFrame(self)
        self.local_bar.setObjectName("plotLocalBar")
        self.local_bar.setFixedHeight(42)
        self.local_bar.setMinimumWidth(0)
        self.local_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bar = QHBoxLayout(self.local_bar)
        bar.setContentsMargins(8, 0, 8, 0)
        bar.setSpacing(4)

        self.btn_sidebar = QToolButton(self.local_bar)
        self.btn_sidebar.setObjectName("plotIconBtn")
        self.btn_sidebar.setCheckable(True)
        self.btn_sidebar.setChecked(True)
        self.btn_sidebar.setFixedSize(30, 28)
        self.btn_sidebar.setIconSize(QSize(16, 16))
        self.btn_sidebar.setToolTip("展开或折叠左侧信号面板")
        self.btn_sidebar.clicked.connect(self.sidebar_toggle_requested.emit)
        bar.addWidget(self.btn_sidebar)

        bar.addWidget(self._make_vsep(self.local_bar))

        # 显式「开始预览」主按钮 + 加载中止按钮（默认不自动导入 BLF，避免全选信号卡死）
        if ui_kit is not None and hasattr(ui_kit, "ProgressButton"):
            self.btn_start_preview = ui_kit.ProgressButton("开始预览", self.local_bar)
            self.btn_start_preview.setMinimumWidth(92)
            self.btn_start_preview.setFixedHeight(28)
        else:
            self.btn_start_preview = QPushButton("开始预览", self.local_bar)
            self.btn_start_preview.setFixedHeight(28)
        self.btn_start_preview.setObjectName("previewStartBtn")
        self.btn_start_preview.setToolTip("按当前已选信号加载 BLF 波形数据（避免全选自动导入卡顿）")
        self.btn_start_preview.clicked.connect(self.start_preview_requested.emit)
        bar.addWidget(self.btn_start_preview)

        self.btn_cancel_preview = QToolButton(self.local_bar)
        self.btn_cancel_preview.setObjectName("cancelTaskBtn")
        self.btn_cancel_preview.setFixedSize(28, 28)
        self.btn_cancel_preview.setIconSize(QSize(15, 15))
        self.btn_cancel_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_preview.setToolTip("中止当前预览数据加载")
        self.btn_cancel_preview.setVisible(False)
        self.btn_cancel_preview.clicked.connect(self.cancel_preview_requested.emit)
        bar.addWidget(self.btn_cancel_preview)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_fit_all = QToolButton(self.local_bar)
        self.btn_fit_all.setObjectName("plotToolBtn")
        self.btn_fit_all.setText("适配")
        self.btn_fit_all.setIconSize(QSize(14, 14))
        self.btn_fit_all.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_all.setFixedHeight(26)
        self.btn_fit_all.setToolTip("全量复位（R / F）")
        self._fit_menu = QMenu(self)
        self._act_fit_all_m = self._fit_menu.addAction("全量复位 (R)")
        self._act_fit_x_m = self._fit_menu.addAction("适配时间轴 (X)")
        self._act_fit_y_m = self._fit_menu.addAction("适配 Y 轴量程")
        self._act_fit_all_m.triggered.connect(self._on_fit_all_clicked)
        self._act_fit_x_m.triggered.connect(self._on_fit_x_clicked)
        self._act_fit_y_m.triggered.connect(self._on_fit_y_clicked)
        self.btn_fit_all.setMenu(self._fit_menu)
        self.btn_fit_all.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addWidget(self.btn_fit_all)

        self.btn_fit_x = QToolButton(self.local_bar)
        self.btn_fit_x.setObjectName("plotToolBtn")
        self.btn_fit_x.setText("X")
        self.btn_fit_x.setIconSize(QSize(15, 15))
        self.btn_fit_x.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_x.setFixedHeight(28)
        self.btn_fit_x.setToolTip("适配时间轴全范围（保留 Y 轴缩放）")
        bar.addWidget(self.btn_fit_x)

        self.btn_fit_y = QToolButton(self.local_bar)
        self.btn_fit_y.setObjectName("plotToolBtn")
        self.btn_fit_y.setText("Y")
        self.btn_fit_y.setIconSize(QSize(15, 15))
        self.btn_fit_y.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_y.setFixedHeight(28)
        self.btn_fit_y.setToolTip("按当前时间窗口适配各 Y 轴量程")
        bar.addWidget(self.btn_fit_y)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_undo = QToolButton(self.local_bar)
        self.btn_undo.setObjectName("plotIconBtn")
        self.btn_undo.setFixedSize(30, 28)
        self.btn_undo.setIconSize(QSize(16, 16))
        self.btn_undo.setToolTip("撤销视图缩放（Ctrl+Z）")
        bar.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(self.local_bar)
        self.btn_redo.setObjectName("plotIconBtn")
        self.btn_redo.setFixedSize(30, 28)
        self.btn_redo.setIconSize(QSize(16, 16))
        self.btn_redo.setToolTip("重做视图缩放（Ctrl+Y）")
        bar.addWidget(self.btn_redo)

        bar.addStretch(1)

        # 显示模式分段按钮：车道 | 同单位 | 叠加 | 单轴 | X-Y
        self._mode_seg = QFrame(self.local_bar)
        self._mode_seg.setObjectName("plotModeSegment")
        m_row = QHBoxLayout(self._mode_seg)
        m_row.setContentsMargins(2, 2, 2, 2)
        m_row.setSpacing(2)
        self._mode_buttons: dict[str, QToolButton] = {}
        for label, mode_val in (
            ("车道", "lanes"),
            ("同单位", "unit_lanes"),
            ("叠加", "multi_axis"),
            ("单轴", "single_axis"),
        ):
            btn = QToolButton(self._mode_seg)
            btn.setObjectName("plotModeBtn")
            btn.setText(label)
            btn.setCheckable(True)
            btn.setFixedHeight(24)
            btn.clicked.connect(lambda _c=False, m=mode_val: self.apply_mode(m))
            m_row.addWidget(btn)
            self._mode_buttons[mode_val] = btn
        self._btn_xy_mode = QToolButton(self._mode_seg)
        self._btn_xy_mode.setObjectName("plotModeBtn")
        self._btn_xy_mode.setText("X-Y")
        self._btn_xy_mode.setCheckable(True)
        self._btn_xy_mode.setFixedHeight(24)
        self._btn_xy_mode.setToolTip("切换到 X-Y 信号关系图（直接分别选择 X 轴与 Y 轴信号）")
        self._btn_xy_mode.clicked.connect(lambda _c=False: self.set_x_mode("xy"))
        m_row.addWidget(self._btn_xy_mode)
        bar.addWidget(self._mode_seg)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_single_cursor = QToolButton(self.local_bar)
        self.btn_single_cursor.setObjectName("plotToggleChip")
        self.btn_single_cursor.setText("游尺")
        self.btn_single_cursor.setIconSize(QSize(14, 14))
        self.btn_single_cursor.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_single_cursor.setCheckable(True)
        self.btn_single_cursor.setFixedHeight(26)
        self.btn_single_cursor.setToolTip("单游尺 C（拖动竖线或双击画布定位，Esc 清除）")
        self.btn_single_cursor.toggled.connect(self._on_single_cursor_toggled)
        bar.addWidget(self.btn_single_cursor)

        self.btn_ab = QToolButton(self.local_bar)
        self.btn_ab.setObjectName("plotToggleChip")
        self.btn_ab.setText("双游标")
        self.btn_ab.setIconSize(QSize(14, 14))
        self.btn_ab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_ab.setCheckable(True)
        self.btn_ab.setFixedHeight(26)
        self.btn_ab.setToolTip("A/B 双游标测量（直接拖动竖线，Esc 清除）")
        self.btn_ab.toggled.connect(self._on_ab_button_toggled)
        bar.addWidget(self.btn_ab)

        self.btn_ref_lines = QToolButton(self.local_bar)
        self.btn_ref_lines.setObjectName("plotToolBtn")
        self.btn_ref_lines.setText("参考线")
        self.btn_ref_lines.setCheckable(True)
        self.btn_ref_lines.setFixedHeight(26)
        self.btn_ref_lines.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ref_lines.setToolTip("水平参考线管理")
        self.btn_ref_lines.clicked.connect(self._on_ref_lines_btn_clicked)
        bar.addWidget(self.btn_ref_lines)

        self.btn_style = QToolButton(self.local_bar)
        self.btn_style.setObjectName("hudViewBtn")
        self.btn_style.setText("视图")
        self.btn_style.setIconSize(QSize(14, 14))
        self.btn_style.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_style.setCheckable(True)
        self.btn_style.setChecked(False)
        self.btn_style.setFixedHeight(26)
        self.btn_style.setToolTip("坐标轴、概览、配色方案与参考线")
        self.btn_style.toggled.connect(self._on_style_button_toggled)
        bar.addWidget(self.btn_style)

        self._export_menu = QMenu(self)
        self._act_png = self._export_menu.addAction("保存波形截图 (PNG)")
        self._act_png.triggered.connect(self.export_view_png)
        self._act_csv = self._export_menu.addAction("导出当前时间窗口 (CSV)")
        self._act_csv.triggered.connect(self.export_window_csv)
        self._export_menu.addSeparator()
        self._act_html = self._export_menu.addAction("导出离线交互报告 (HTML)")
        self._act_html.triggered.connect(self.export_html_requested.emit)

        self.btn_export = QToolButton(self.local_bar)
        self.btn_export.setObjectName("plotToolBtn")
        self.btn_export.setText("导出 ▾")
        self.btn_export.setIconSize(QSize(15, 15))
        self.btn_export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_export.setMenu(self._export_menu)
        self.btn_export.setFixedHeight(28)
        bar.addWidget(self.btn_export)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_legend = QToolButton(self.local_bar)
        self.btn_legend.setObjectName("plotIconBtn")
        self.btn_legend.setCheckable(True)
        self.btn_legend.setChecked(True)
        self.btn_legend.setFixedSize(30, 28)
        self.btn_legend.setIconSize(QSize(16, 16))
        self.btn_legend.setToolTip("展开或收起右侧图例与视图栏")
        self.btn_legend.clicked.connect(lambda checked=False: self.set_legend_visible(bool(checked)))
        bar.addWidget(self.btn_legend)

        self.btn_maximize = QToolButton(self.local_bar)
        self.btn_maximize.setObjectName("plotIconBtn")
        self.btn_maximize.setCheckable(True)
        self.btn_maximize.setChecked(False)
        self.btn_maximize.setFixedSize(30, 28)
        self.btn_maximize.setIconSize(QSize(16, 16))
        self.btn_maximize.setToolTip("最大化曲线画布：一键收起 / 还原两侧栏（快捷键 M）")
        self.btn_maximize.clicked.connect(
            lambda checked=False: self.maximize_toggle_requested.emit(bool(checked))
        )
        bar.addWidget(self.btn_maximize)

        outer.addWidget(self.local_bar, 0)
        # v1.0：默认收起传统顶部局部工具栏，主操控迁移至画布底部悬浮仪表条（兼容控件仍保留）
        self.local_bar.setVisible(False)

        # ---- 可选：输入已过期提醒条（默认隐藏） ----
        self._stale_bar = QFrame(self)
        self._stale_bar.setObjectName("plotStaleBar")
        st_row = QHBoxLayout(self._stale_bar)
        st_row.setContentsMargins(12, 5, 12, 5)
        st_row.setSpacing(8)
        self._stale_label = QLabel("", self._stale_bar)
        self._stale_label.setObjectName("plotStaleText")
        st_row.addWidget(self._stale_label, 1)
        self._btn_refresh = QPushButton("刷新", self._stale_bar)
        self._btn_refresh.setObjectName("plotStaleRefreshBtn")
        self._btn_refresh.setFixedHeight(22)
        self._btn_refresh.clicked.connect(self.refresh_requested.emit)
        st_row.addWidget(self._btn_refresh, 0)
        self._stale_bar.setVisible(False)
        outer.addWidget(self._stale_bar, 0)

        # ---- 可选：加载进度 / 量纲警告细条（仅在触发时出现，零底栏污染） ----
        self._inline_notice = QLabel("", self)
        self._inline_notice.setObjectName("plotInlineNotice")
        self._inline_notice.setContentsMargins(12, 4, 12, 4)
        self._inline_notice.setVisible(False)
        outer.addWidget(self._inline_notice, 0)

        # ---- F1：缓存超额内联横幅（保留全部三个动作按钮） ----
        self.banner = QFrame(self)
        self.banner.setObjectName("plotBanner")
        banner_layout = QVBoxLayout(self.banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        banner_layout.setSpacing(6)
        self.banner_label = QLabel("", self.banner)
        self.banner_label.setObjectName("plotBannerText")
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_raise = QPushButton("提高上限并重试", self.banner)
        self.btn_raise.setObjectName("plotBannerButton")
        self.btn_raise.clicked.connect(self._on_raise_budget)
        self.btn_reduce = QPushButton("只预览更少报文", self.banner)
        self.btn_reduce.setObjectName("plotBannerButton")
        self.btn_reduce.clicked.connect(self.reduce_selection_requested.emit)
        self.btn_nocache = QPushButton("不建缓存继续（较慢）", self.banner)
        self.btn_nocache.setObjectName("plotBannerButton")
        self.btn_nocache.clicked.connect(self.no_cache_requested.emit)
        actions.addWidget(self.btn_raise)
        actions.addWidget(self.btn_reduce)
        actions.addWidget(self.btn_nocache)
        actions.addStretch(1)
        banner_layout.addLayout(actions)
        self.banner.setVisible(False)
        outer.addWidget(self.banner, 0)

        # ---- 主体区：左主波形画布 | 右侧 CANalyzer 交互图例（底部按需展开样式/游标设置） ----
        self._workspace_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._workspace_splitter.setObjectName("previewWorkspaceSplitter")
        self._workspace_splitter.setChildrenCollapsible(False)
        self._workspace_splitter.setHandleWidth(5)

        main_col = QWidget(self._workspace_splitter)
        main_col.setMinimumWidth(260)
        self._stage_container = main_col
        main_col.installEventFilter(self)
        main_v = QVBoxLayout(main_col)
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.setSpacing(0)

        # ---- 非泳道模式（叠加 / 单轴 / X-Y）顶部紧凑信号胶囊条 ----
        self.signal_chip_strip = SignalChipStrip(main_col)
        self.signal_chip_strip.setVisible(False)
        self.signal_chip_strip.signal_selected.connect(self._on_canvas_series_clicked)
        self.signal_chip_strip.color_requested.connect(self._on_lane_color_requested)
        self.signal_chip_strip.style_requested.connect(self._on_lane_style_requested)
        self.signal_chip_strip.visibility_toggled.connect(self._on_chip_visibility_toggled)
        self.signal_chip_strip.add_signal_requested.connect(self.sidebar_toggle_requested.emit)
        self.signal_chip_strip.add_computed_requested.connect(self.new_computed_requested.emit)
        main_v.addWidget(self.signal_chip_strip, 0)

        # ---- 直接置顶 X-Y 轴选择条（仅在 X-Y 模式下显身） ----
        self._xy_bar = QFrame(main_col)
        self._xy_bar.setObjectName("xyControlBar")
        xyb = QHBoxLayout(self._xy_bar)
        xyb.setContentsMargins(10, 6, 10, 6)
        xyb.setSpacing(8)

        lbl_bx = QLabel("X 轴", self._xy_bar)
        lbl_bx.setObjectName("styleFieldLabel")
        xyb.addWidget(lbl_bx, 0)

        self.combo_xy_bar_x = QComboBox(self._xy_bar)
        self.combo_xy_bar_x.setObjectName("styleTargetCombo")
        self.combo_xy_bar_x.setIconSize(QSize(10, 10))
        self.combo_xy_bar_x.setMinimumWidth(140)
        self.combo_xy_bar_x.setMaximumWidth(260)
        self.combo_xy_bar_x.setFixedHeight(26)
        self.combo_xy_bar_x.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_xy_bar_x.currentIndexChanged.connect(self._on_xy_bar_x_changed)
        xyb.addWidget(self.combo_xy_bar_x, 1)

        self.btn_xy_bar_swap = QToolButton(self._xy_bar)
        self.btn_xy_bar_swap.setObjectName("plotToolBtn")
        self.btn_xy_bar_swap.setText("⇄")
        self.btn_xy_bar_swap.setFixedSize(28, 26)
        self.btn_xy_bar_swap.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_swap.setToolTip("互换 X 轴与 Y 轴信号")
        self.btn_xy_bar_swap.clicked.connect(self.swap_xy_signals)
        xyb.addWidget(self.btn_xy_bar_swap, 0)

        lbl_by = QLabel("Y 轴", self._xy_bar)
        lbl_by.setObjectName("styleFieldLabel")
        xyb.addWidget(lbl_by, 0)

        self.combo_xy_bar_y = QComboBox(self._xy_bar)
        self.combo_xy_bar_y.setObjectName("styleTargetCombo")
        self.combo_xy_bar_y.setIconSize(QSize(10, 10))
        self.combo_xy_bar_y.setMinimumWidth(140)
        self.combo_xy_bar_y.setMaximumWidth(260)
        self.combo_xy_bar_y.setFixedHeight(26)
        self.combo_xy_bar_y.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_xy_bar_y.currentIndexChanged.connect(self._on_xy_bar_y_changed)
        xyb.addWidget(self.combo_xy_bar_y, 1)

        self._xy_extra_menu = QMenu(self._xy_bar)
        self.btn_xy_bar_extra_y = QToolButton(self._xy_bar)
        self.btn_xy_bar_extra_y.setObjectName("plotToolBtn")
        self.btn_xy_bar_extra_y.setText("+ 叠加 Y ▾")
        self.btn_xy_bar_extra_y.setFixedHeight(26)
        self.btn_xy_bar_extra_y.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_xy_bar_extra_y.setMenu(self._xy_extra_menu)
        self.btn_xy_bar_extra_y.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_extra_y.setToolTip("可选：在同一 X 轴上叠加显示更多 Y 轴信号")
        xyb.addWidget(self.btn_xy_bar_extra_y, 0)

        xyb.addWidget(self._make_vsep(self._xy_bar))

        self.combo_xy_bar_style = QComboBox(self._xy_bar)
        self.combo_xy_bar_style.setObjectName("styleTimeCombo")
        self.combo_xy_bar_style.setFixedHeight(26)
        self.combo_xy_bar_style.addItem("散点", "scatter")
        self.combo_xy_bar_style.addItem("轨迹连线", "line")
        self.combo_xy_bar_style.currentIndexChanged.connect(self._on_xy_bar_style_changed)
        xyb.addWidget(self.combo_xy_bar_style, 0)

        self.combo_xy_bar_align = QComboBox(self._xy_bar)
        self.combo_xy_bar_align.setObjectName("styleTimeCombo")
        self.combo_xy_bar_align.setFixedHeight(26)
        self.combo_xy_bar_align.addItem("ZOH 保持", "zoh")
        self.combo_xy_bar_align.addItem("线性插值", "linear")
        self.combo_xy_bar_align.currentIndexChanged.connect(self._on_xy_bar_align_changed)
        xyb.addWidget(self.combo_xy_bar_align, 0)

        self.btn_xy_bar_plot = QPushButton("绘制", self._xy_bar)
        self.btn_xy_bar_plot.setObjectName("primaryButton")
        self.btn_xy_bar_plot.setFixedHeight(26)
        self.btn_xy_bar_plot.setMinimumWidth(68)
        self.btn_xy_bar_plot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_plot.setToolTip("按所选 X 轴与 Y 轴信号计算并绘制 X-Y 图（避免每次改选自动重算）")
        self.btn_xy_bar_plot.clicked.connect(self.plot_xy_now)
        xyb.addWidget(self.btn_xy_bar_plot, 0)

        xyb.addStretch(1)
        self._xy_bar.setVisible(False)
        main_v.addWidget(self._xy_bar, 0)

        self._stage_stack = QStackedWidget(main_col)

        # Page 0：极简空态画布 + 显式「开始预览」引导按钮
        self._empty_page = QWidget(self._stage_stack)
        self._empty_page.setObjectName("plotEmptyState")
        e_lay = QVBoxLayout(self._empty_page)
        e_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.setSpacing(12)
        self._empty_icon = QLabel(self._empty_page)
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.addWidget(self._empty_icon)
        self._empty_text = QLabel("在左侧添加 BLF 与 DBC，勾选或拖入需要查看的信号后点击「开始预览」",
                                  self._empty_page)
        self._empty_text.setObjectName("plotEmptyText")
        self._empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_text.setWordWrap(True)
        e_lay.addWidget(self._empty_text)
        self._empty_sub = QLabel("为避免全选信号自动导入导致卡顿，预览数据需手动点击开始加载",
                                 self._empty_page)
        self._empty_sub.setObjectName("hintLabel")
        self._empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_sub.setWordWrap(True)
        e_lay.addWidget(self._empty_sub)
        self.btn_empty_start = QPushButton("开始预览", self._empty_page)
        self.btn_empty_start.setObjectName("primaryButton")
        self.btn_empty_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_start.setFixedHeight(34)
        self.btn_empty_start.setMinimumWidth(144)
        self.btn_empty_start.setEnabled(False)
        self.btn_empty_start.clicked.connect(self.start_preview_requested.emit)
        e_lay.addWidget(self.btn_empty_start, 0, Qt.AlignmentFlag.AlignHCenter)
        self._stage_stack.addWidget(self._empty_page)

        # Page 1：PlotScrollArea(PlotCanvas) 直到底边，零底栏
        self.scroll = PlotScrollArea(self._stage_stack)
        self.scroll.setObjectName("plotScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = PlotCanvas(self.scroll, time_format=self._time_format)
        self.canvas.set_empty_message("暂无可见信号 · 请在右侧「图例 · 已选信号」栏勾选或拖入信号")
        self.scroll.setWidget(self.canvas)
        self._stage_stack.addWidget(self.scroll)

        # Page 2：自定义 X-Y 信号轴画布（类 CANalyzer X-Y Mode）
        self.xy_canvas = XyPlotCanvas(self._stage_stack)
        self.xy_canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        self._stage_stack.addWidget(self.xy_canvas)

        # Page 3：空白新标签页的「从已加载信号快速添加」内联选择器
        self._empty_tab_picker = LoadedSignalsQuickPicker(self._stage_stack, embedded=True)
        self._empty_tab_picker.signals_chosen.connect(self.quick_add_signals_requested.emit)
        self._empty_tab_picker.copy_tab_requested.connect(self.copy_from_tab_requested.emit)
        self._stage_stack.addWidget(self._empty_tab_picker)

        self._stage_stack.setCurrentIndex(0)
        main_v.addWidget(self._stage_stack, 1)

        # ---- 底部全宽概览缩略条 ----
        self.minimap = MinimapScrubber(main_col)
        self.minimap.setVisible(False)
        self.minimap.window_requested.connect(self._on_minimap_window_requested)
        self.minimap.fit_requested.connect(self._on_minimap_fit_requested)
        main_v.addWidget(self.minimap, 0)

        # ---- 悬浮控件 1：顶部居中游标实时读数条（开启游尺/游标时显身） ----
        self.cursor_float_strip = CursorFloatStrip(main_col)
        self.cursor_float_strip.clear_requested.connect(self._clear_all_cursors)

        # ---- 悬浮控件 2：左下快捷胶囊（+ 信号 | ƒ 公式 | 已隐藏计数） ----
        self.floating_quick_pill = QFrame(main_col)
        self.floating_quick_pill.setObjectName("floatingQuickPill")
        self.floating_quick_pill.setFixedHeight(36)
        qp_row = QHBoxLayout(self.floating_quick_pill)
        qp_row.setContentsMargins(5, 0, 5, 0)
        qp_row.setSpacing(2)

        self.btn_hud_add_sig = QToolButton(self.floating_quick_pill)
        self.btn_hud_add_sig.setObjectName("hudQuickBtn")
        self.btn_hud_add_sig.setText("+ 信号")
        self.btn_hud_add_sig.setFixedHeight(26)
        self.btn_hud_add_sig.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_add_sig.setToolTip("打开信号库（Ctrl+K）")
        self.btn_hud_add_sig.clicked.connect(self.sidebar_toggle_requested.emit)
        qp_row.addWidget(self.btn_hud_add_sig, 0)

        qp_row.addWidget(self._make_vsep(self.floating_quick_pill))

        self.btn_hud_add_calc = QToolButton(self.floating_quick_pill)
        self.btn_hud_add_calc.setObjectName("hudQuickBtn")
        self.btn_hud_add_calc.setText("ƒ 公式")
        self.btn_hud_add_calc.setFixedHeight(26)
        self.btn_hud_add_calc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_add_calc.setToolTip("新建计算信号")
        self.btn_hud_add_calc.clicked.connect(self.new_computed_requested.emit)
        qp_row.addWidget(self.btn_hud_add_calc, 0)

        self._qp_hidden_sep = self._make_vsep(self.floating_quick_pill)
        self._qp_hidden_sep.setVisible(False)
        qp_row.addWidget(self._qp_hidden_sep)

        self.btn_hud_hidden_sigs = QToolButton(self.floating_quick_pill)
        self.btn_hud_hidden_sigs.setObjectName("hudQuickBtn")
        self.btn_hud_hidden_sigs.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_hud_hidden_sigs.setIconSize(QSize(13, 13))
        self.btn_hud_hidden_sigs.setFixedHeight(26)
        self.btn_hud_hidden_sigs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_hidden_sigs.setToolTip("查看并恢复已隐藏信号")
        self.btn_hud_hidden_sigs.setVisible(False)
        self.btn_hud_hidden_sigs.clicked.connect(self._show_hidden_signals_menu)
        qp_row.addWidget(self.btn_hud_hidden_sigs, 0)

        # ---- 悬浮控件 3：底部居中悬浮仪表控制条（4 组清晰分区） ----
        self.floating_hud = QFrame(main_col)
        self.floating_hud.setObjectName("floatingHudBar")
        self.floating_hud.setFixedHeight(36)
        hud_row = QHBoxLayout(self.floating_hud)
        hud_row.setContentsMargins(5, 0, 5, 0)
        hud_row.setSpacing(3)

        # 组 1：布局模式（车道 | 同单位 | 叠加 | 单轴 | X-Y）
        self._mode_seg.setParent(self.floating_hud)
        hud_row.addWidget(self._mode_seg, 0)
        hud_row.addWidget(self._make_vsep(self.floating_hud))

        # 组 2：视窗导航（适配 ▾ | 撤销 | 重做）
        for w in (self.btn_fit_all, self.btn_undo, self.btn_redo):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)
        hud_row.addWidget(self._make_vsep(self.floating_hud))

        # 组 3：测量（游尺 | 双游标 | 参考线）
        for w in (self.btn_single_cursor, self.btn_ab, self.btn_ref_lines):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)
        hud_row.addWidget(self._make_vsep(self.floating_hud))

        # 组 4：视图设置浮层 & 最大化专注
        for w in (self.btn_style, self.btn_maximize):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)

        for ov in (self.floating_hud, self.floating_quick_pill, self.cursor_float_strip):
            eff = QGraphicsDropShadowEffect(ov)
            eff.setBlurRadius(22)
            eff.setOffset(0, 4)
            eff.setColor(QColor(28, 27, 25, 28))
            ov.setGraphicsEffect(eff)
            ov.raise_()

        self._workspace_splitter.addWidget(main_col)

        # 右侧栏（与左侧栏平级结构对称）：上方「图例 · 已选信号」| 中间平级可折叠「坐标轴与视图」| 按需抽屉 + 底部置顶占位
        self._right_pane = QFrame(self._workspace_splitter)
        self._right_pane.setObjectName("previewRightPane")
        self._right_pane.setMinimumWidth(220)
        self._right_pane.setMaximumWidth(560)
        rp_lay = QVBoxLayout(self._right_pane)
        rp_lay.setContentsMargins(0, 0, 0, 0)
        rp_lay.setSpacing(0)
        self._right_pane_layout = rp_lay

        self._right_splitter = QSplitter(Qt.Orientation.Vertical, self._right_pane)
        self._right_splitter.setObjectName("previewRightSplitter")
        self._right_splitter.setChildrenCollapsible(False)
        self._right_splitter.setHandleWidth(4)

        self.selected_panel = SelectedSignalsPanel(self._right_splitter)
        self.selected_panel.setMinimumHeight(140)
        self.selected_panel.set_show_units(self._show_units, emit=False)
        self._right_splitter.addWidget(self.selected_panel)

        self.axis_view_panel = AxisViewPanel(time_choices=self._choices, parent=self._right_splitter)
        self.axis_view_panel.setMinimumHeight(140)
        self.axis_view_panel.set_state(
            time_format=self._time_format,
            show_mean=True,
            show_units=self._show_units,
        )
        self._right_splitter.addWidget(self.axis_view_panel)

        self.drawer = _DockInspectorDrawer(target_width=304, parent=self._right_splitter)
        self.cursor_drawer = CursorReadoutDrawer(self.drawer)
        self.style_drawer = ChartStyleDrawer(time_choices=self._choices, include_global=False, parent=self.drawer)
        self.drawer.register_page("cursor", "A/B 游标详表", self.cursor_drawer)
        self.drawer.register_page("style", "曲线样式设置", self.style_drawer)
        self._right_splitter.addWidget(self.drawer)
        self._right_splitter.setStretchFactor(0, 3)
        self._right_splitter.setStretchFactor(1, 2)
        self._right_splitter.setStretchFactor(2, 2)
        self._right_splitter.setSizes([380, 260, 0])

        # 点击图例/泳道 ··· 弹出的轻量单曲线样式气泡浮层
        self.curve_popover = CurveStylePopover(self)
        # 点击悬浮条「视图 / 参考线」弹出的轻量视图配置浮层
        self.view_popover = ViewStylePopover(self)
        self.view_popover.closed.connect(self._on_view_popover_closed)

        rp_lay.addWidget(self._right_splitter, 1)
        # 底部弹性占位：图例与坐标轴栏全折叠且抽屉关闭时显身，保证标题栏严格置顶不往下跑
        self._right_bottom_fill = QWidget(self._right_pane)
        self._right_bottom_fill.setObjectName("previewRightBottomFill")
        self._right_bottom_fill.setStyleSheet("background: transparent;")
        self._right_bottom_fill.setVisible(False)
        rp_lay.addWidget(self._right_bottom_fill, 0)

        self._workspace_splitter.addWidget(self._right_pane)
        self._workspace_splitter.setStretchFactor(0, 1)
        self._workspace_splitter.setStretchFactor(1, 0)
        self._workspace_splitter.setSizes([720, 312])
        # v1.0：默认隐藏右侧栏，画布全宽直抵窗口最右缘
        self._right_pane.setVisible(False)
        self.btn_legend.setChecked(False)

        outer.addWidget(self._workspace_splitter, 1)

        # ---- 连接内部信号 ----
        self.btn_fit_all.clicked.connect(self._on_fit_all_clicked)
        self.btn_fit_x.clicked.connect(self._on_fit_x_clicked)
        self.btn_fit_y.clicked.connect(self._on_fit_y_clicked)
        self.btn_undo.clicked.connect(self.canvas.undo_view)
        self.btn_redo.clicked.connect(self.canvas.redo_view)

        self.canvas.view_refreshed.connect(self._on_canvas_view_refreshed)
        self.canvas.cursor_data_changed.connect(self.cursor_drawer.update_data)
        self.canvas.cursor_data_changed.connect(self.selected_panel.update_cursor_readout)
        self.canvas.cursor_data_changed.connect(self._on_cursor_float_updated)
        self.canvas.viewport_changed.connect(self._on_canvas_viewport_changed)
        self.canvas.series_clicked.connect(self._on_canvas_series_clicked)
        self.canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        self.canvas.lane_solo_requested.connect(self._on_lane_solo_requested)
        self.canvas.lane_hide_requested.connect(self._on_lane_hide_requested)
        self.canvas.lane_style_requested.connect(self._on_lane_style_requested)
        self.canvas.lane_color_requested.connect(self._on_lane_color_requested)

        self.selected_panel.style_requested_at.connect(self._on_legend_style_requested_at)
        self.selected_panel.style_requested.connect(self._on_legend_style_requested)
        self.selected_panel.style_toggle_requested.connect(self._on_legend_style_toggled)
        self.selected_panel.collapse_toggled.connect(lambda _c: self._sync_right_pane_layout())
        self.selected_panel.show_units_toggled.connect(self._on_show_units_toggled)
        self.selected_panel.display_settings_requested.connect(self._on_display_settings_requested)
        self.selected_panel.set_xy_x_requested.connect(self._on_set_xy_x_from_menu)
        self.selected_panel.set_xy_y_requested.connect(self._on_set_xy_y_from_menu)
        self.selected_panel.group_create_requested.connect(self._on_group_create_requested)
        self.selected_panel.group_ungroup_requested.connect(self._on_group_ungroup_requested)
        self.selected_panel.group_rename_requested.connect(self._on_group_rename_requested)

        self.axis_view_panel.collapse_toggled.connect(lambda _c: self._sync_right_pane_layout())
        self.axis_view_panel.time_format_changed.connect(self._on_style_time_format_changed)
        self.axis_view_panel.minimap_toggled.connect(self._on_style_minimap_toggled)
        self.axis_view_panel.mean_toggled.connect(self._on_style_mean_toggled)
        self.axis_view_panel.show_units_toggled.connect(self._on_show_units_toggled)
        self.axis_view_panel.palette_changed.connect(self._on_palette_changed)
        self.axis_view_panel.add_ref_line_requested.connect(self._on_add_ref_line_requested)
        self.axis_view_panel.ref_line_toggled.connect(self._on_ref_line_toggled)
        self.axis_view_panel.ref_line_edit_requested.connect(self._on_edit_ref_line_requested)
        self.axis_view_panel.ref_line_delete_requested.connect(self._on_delete_ref_line_requested)
        self.axis_view_panel.x_mode_changed.connect(self.set_x_mode)
        self.axis_view_panel.xy_signal_changed.connect(self.set_xy_signal)
        self.axis_view_panel.xy_y_signal_changed.connect(self.set_xy_y_signal)
        self.axis_view_panel.xy_swap_requested.connect(self.swap_xy_signals)
        self.axis_view_panel.xy_plot_requested.connect(self.plot_xy_now)
        self.axis_view_panel.xy_align_changed.connect(self.set_xy_align)
        self.axis_view_panel.xy_style_changed.connect(self.set_xy_style)

        self.cursor_drawer.row_hovered.connect(self.canvas.set_highlight_key)
        self.cursor_drawer.clear_requested.connect(self.canvas.clear_ab_cursors)

        for sp in (self.style_drawer, self.curve_popover.style_panel):
            sp.color_changed.connect(self._on_style_color_changed)
            sp.line_style_changed.connect(self._on_style_line_style_changed)
            sp.pen_style_changed.connect(self._on_style_pen_style_changed)
            sp.line_width_changed.connect(self._on_style_line_width_changed)
            sp.palette_changed.connect(self._on_palette_changed)
            sp.mean_toggled.connect(self._on_style_mean_toggled)
            sp.y_range_changed.connect(self._on_style_y_range_changed)
            sp.outlier_filter_changed.connect(self._on_style_outlier_filter_changed)
            sp.time_format_changed.connect(self._on_style_time_format_changed)
            sp.minimap_toggled.connect(self._on_style_minimap_toggled)
            sp.target_changed.connect(self.canvas.set_selected_key)

        self.drawer.visibility_changed.connect(self._on_drawer_visibility_changed)
        self.drawer.page_changed.connect(self._on_drawer_page_changed)
        self.drawer.close_requested.connect(self._on_drawer_closed)
        if hasattr(self.drawer, "width_changed"):
            self.drawer.width_changed.connect(self._on_drawer_width_changed)

        self.canvas._palette_id = self._palette_id  # noqa: SLF001
        self.axis_view_panel.set_palette_id(self._palette_id)
        self.style_drawer.set_palette_id(self._palette_id)
        self.curve_popover.style_panel.set_palette_id(self._palette_id)
        self.selected_panel.set_palette_id(self._palette_id)
        self._sync_mode_buttons()
        self._set_toolbar_enabled(False)
        self._sync_right_pane_layout()

    @staticmethod
    def _make_vsep(parent: QWidget) -> QFrame:
        sep = QFrame(parent)
        sep.setObjectName("plotBarDivider")
        sep.setFixedSize(1, 16)
        return sep

    def _setup_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        bindings = [
            ("R", self.canvas.fit_all),
            ("F", self.canvas.fit_all),
            ("M", lambda: self.maximize_toggle_requested.emit(not self._maximized)),
            ("Escape", self._on_escape_pressed),
            ("Left", lambda: self.canvas.pan_pixels(
                max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False)),
            ("Right", lambda: self.canvas.pan_pixels(
                -max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False)),
            ("+", lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False)),
            ("=", lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False)),
            ("-", lambda: self.canvas.zoom_at(1.33, fetch=True, coarse=False)),
            ("Ctrl+Z", self.canvas.undo_view),
            ("Ctrl+Y", self.canvas.redo_view),
            ("Ctrl+Shift+Z", self.canvas.redo_view),
        ]
        self._shortcuts: list[QShortcut] = []
        for seq, slot in bindings:
            sc = QShortcut(QKeySequence(seq), self, activated=slot)
            sc.setContext(ctx)
            self._shortcuts.append(sc)

    def _on_escape_pressed(self) -> None:
        if self.canvas._select_anchor is not None:  # noqa: SLF001
            self.canvas._select_anchor = None  # noqa: SLF001
            self.canvas._select_pos = None  # noqa: SLF001
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
            self.canvas.update()
            return
        if self.canvas._cursor_a is not None or self.canvas._cursor_b is not None:  # noqa: SLF001
            self.canvas.set_ab_mode(False)
            self._sync_drawer_buttons()
            return
        if self.canvas._single_cursor_enabled or self.canvas._cursor_c is not None:  # noqa: SLF001
            self.canvas.set_single_cursor_mode(False)
            self._sync_drawer_buttons()
            return
        if self.drawer.is_open():
            self.drawer.close_drawer()
            self._on_drawer_closed()

    def _set_toolbar_enabled(self, enabled: bool) -> None:
        for w in (self.btn_fit_all, self.btn_fit_x, self.btn_fit_y,
                  self.btn_undo, self.btn_redo, self.btn_single_cursor,
                  self.btn_ab, self.btn_ref_lines, self.btn_style, self.btn_export,
                  self._btn_xy_mode, *self._mode_buttons.values()):
            w.setEnabled(bool(enabled))

    # --------------------------------------------------- v1.0 悬浮控件与泳道联动 ----
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "_stage_container", None) and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest
        ):
            self._position_floating_overlays()
        return super().eventFilter(obj, event)

    def _position_floating_overlays(self) -> None:
        host = getattr(self, "_stage_container", None)
        if host is None:
            return
        w, h = int(host.width()), int(host.height())
        if w < 120 or h < 120:
            return
        mm_h = self.minimap.height() if self.minimap.isVisible() else 0
        bottom_y = max(12, h - mm_h - 46)

        qp_w = 0
        has_qp = hasattr(self, "floating_quick_pill")
        if has_qp:
            self.floating_quick_pill.adjustSize()
            qp_w = self.floating_quick_pill.sizeHint().width()

        if hasattr(self, "floating_hud"):
            self.floating_hud.adjustSize()
            hud_w = min(w - 24, self.floating_hud.sizeHint().width())
            if has_qp and qp_w + 14 + 12 + hud_w + 12 <= w:
                # 宽度足够容纳左右两枚胶囊时，优先居中；若左侧胶囊变宽（如出现隐藏计数）则轻微右让，避免隐藏左下快捷胶囊
                hud_x = min(w - hud_w - 12, max(14 + qp_w + 12, (w - hud_w) // 2))
                self.floating_quick_pill.setGeometry(14, bottom_y, qp_w, 36)
                self.floating_quick_pill.setVisible(True)
                self.floating_quick_pill.raise_()
            else:
                hud_x = max(12, (w - hud_w) // 2)
                if has_qp:
                    self.floating_quick_pill.setVisible(False)
            self.floating_hud.setGeometry(hud_x, bottom_y, hud_w, 36)
            self.floating_hud.raise_()

        if hasattr(self, "cursor_float_strip") and self.cursor_float_strip.isVisible():
            self.cursor_float_strip.adjustSize()
            cw = min(w - 32, self.cursor_float_strip.sizeHint().width())
            cy = max(12, bottom_y - 34)
            self.cursor_float_strip.setGeometry(max(12, (w - cw) // 2), cy, cw, 28)
            self.cursor_float_strip.raise_()

    def _on_cursor_float_updated(self, payload: dict) -> None:
        if hasattr(self, "cursor_float_strip"):
            self.cursor_float_strip.update_payload(payload)
            self._position_floating_overlays()
        if hasattr(self, "signal_chip_strip") and self.signal_chip_strip.isVisible():
            rows = payload.get("rows") or []
            ab_on = bool(payload.get("ab_enabled"))
            c_on = bool(payload.get("single_enabled"))
            vals: dict[str, str] = {}
            for r in rows:
                k = str(r.get("key") or "")
                if not k:
                    continue
                dec = r.get("decimals")
                if ab_on and r.get("delta") is not None and _finite(r.get("delta")):
                    vals[k] = f"Δ {_fmt_legend_val(r['delta'], signed=True, decimals=dec)}"
                elif c_on and r.get("val_c") is not None and _finite(r.get("val_c")):
                    vals[k] = _fmt_legend_val(r["val_c"], decimals=dec)
                elif r.get("hover_val") is not None and _finite(r.get("hover_val")):
                    vals[k] = _fmt_legend_val(r["hover_val"], decimals=dec)
            self.signal_chip_strip.update_readouts(vals)

    def _clear_all_cursors(self) -> None:
        self.canvas.set_ab_mode(False)
        self.canvas.set_single_cursor_mode(False)
        self._sync_drawer_buttons()

    def _return_axis_panel_to_right_pane(self) -> None:
        if self.axis_view_panel.parentWidget() is not self._right_splitter:
            self.axis_view_panel.setParent(self._right_splitter)
            self._right_splitter.insertWidget(1, self.axis_view_panel)
            self.axis_view_panel.setVisible(True)

    def _open_view_popover(self, anchor_btn: QToolButton) -> None:
        self.axis_view_panel.set_collapsed(False, emit=False)
        self.view_popover.host_widget(self.axis_view_panel)
        anchor = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() // 2, 0))
        self.view_popover.show_above(anchor)

    def _on_ref_lines_btn_clicked(self) -> None:
        if self.is_legend_visible():
            self.axis_view_panel.set_collapsed(False, emit=False)
            self._sync_right_pane_layout()
            self.btn_ref_lines.setChecked(False)
            return
        if self.view_popover.isVisible():
            self.view_popover.hide()
        else:
            self._open_view_popover(self.btn_ref_lines)

    def _on_view_popover_closed(self) -> None:
        self._drawer_guard = True
        try:
            self.btn_style.setChecked(False)
            self.btn_ref_lines.setChecked(False)
        finally:
            self._drawer_guard = False

    def _on_lane_solo_requested(self, key: str) -> None:
        all_keys = list(self.canvas.keys())
        if len(all_keys) <= 1:
            return
        vis = self.canvas.visible_keys()
        if vis == [key] and self._solo_backup:
            for k, v in self._solo_backup.items():
                self.canvas.set_key_visible(k, bool(v))
            self._solo_backup = None
            self._solo_key = None
        else:
            self._solo_backup = {k: self.canvas.is_key_visible(k) for k in all_keys}
            self._solo_key = key
            for k in all_keys:
                self.canvas.set_key_visible(k, k == key)
        self._sync_signal_chips()
        self._emit_plot_state()

    def _on_lane_hide_requested(self, key: str) -> None:
        self.canvas.set_key_visible(key, False)
        self._sync_signal_chips()
        self._emit_plot_state()

    def _on_chip_visibility_toggled(self, key: str, visible: bool) -> None:
        self.canvas.set_key_visible(key, bool(visible))
        self._sync_signal_chips()
        self._emit_plot_state()

    def _on_lane_color_requested(self, key: str) -> None:
        if not key:
            return
        cur_col = self.canvas.style(key).color
        dlg = CurveColorPickerDialog(cur_col, palette_id=self._palette_id, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            hex_c = dlg.selected_color().name().upper()
            self._on_style_color_changed(key, hex_c)
            self._sync_signal_chips()

    def _on_lane_style_requested(self, key: str, global_pos: QPoint) -> None:
        if not key:
            return
        self.canvas.set_selected_key(key)
        self._sync_style_drawer()
        self.style_drawer.select_series(key)
        self.curve_popover.style_panel.select_series(key)
        self.curve_popover.show_near(global_pos)

    def _show_hidden_signals_menu(self) -> None:
        hidden = [k for k in self.canvas.keys() if not self.canvas.is_key_visible(k)]
        if not hidden:
            return
        menu = QMenu(self)
        act_all = menu.addAction(f"恢复全部隐藏信号 ({len(hidden)})")
        menu.addSeparator()
        acts: dict = {}
        for k in hidden:
            meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
            name = str(meta.get("signal") or k)
            acts[menu.addAction(name)] = k
        chosen = menu.exec(self.btn_hud_hidden_sigs.mapToGlobal(QPoint(0, -menu.sizeHint().height())))
        if chosen is act_all:
            for k in hidden:
                self.canvas.set_key_visible(k, True)
            self._sync_signal_chips()
            self._emit_plot_state()
        elif chosen in acts:
            self.canvas.set_key_visible(acts[chosen], True)
            self._sync_signal_chips()
            self._emit_plot_state()

    def _sync_signal_chips(self) -> None:
        if not hasattr(self, "signal_chip_strip"):
            return
        keys = list(self.canvas.keys())
        hidden_cnt = sum(1 for k in keys if not self.canvas.is_key_visible(k))
        if hasattr(self, "btn_hud_hidden_sigs"):
            has_h = hidden_cnt > 0
            self.btn_hud_hidden_sigs.setText(str(hidden_cnt))
            self.btn_hud_hidden_sigs.setVisible(has_h)
            self._qp_hidden_sep.setVisible(has_h)
        is_chip_mode = (self._x_mode == "xy") or (self.canvas.mode in ("multi_axis", "single_axis"))
        show_strip = bool(self.has_data() and keys and is_chip_mode)
        self.signal_chip_strip.setVisible(show_strip)
        if show_strip:
            items: list[dict] = []
            for k in keys:
                meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
                items.append({
                    "key": k,
                    "name": str(meta.get("signal") or k),
                    "color": self.canvas.style(k).color,
                    "visible": self.canvas.is_key_visible(k),
                })
            self.signal_chip_strip.set_items(items, selected_key=self.canvas.selected_key())
        self._position_floating_overlays()

    # ----------------------------------------------------------- 右侧图例与抽屉联动 ----
    def is_legend_visible(self) -> bool:
        return bool(self._legend_visible and self._right_pane.isVisible())

    def set_legend_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag == self._legend_visible and self._right_pane.isVisible() == flag:
            return
        if not flag:
            w = int(self._right_pane.width())
            if w >= 220:
                self._legend_saved_width = w
            self._legend_visible = False
            self._right_pane.setVisible(False)
        else:
            if self.view_popover.isVisible():
                self.view_popover.hide()
            self._return_axis_panel_to_right_pane()
            self._legend_visible = True
            self._right_pane.setVisible(True)
            total_w = max(600, int(self._workspace_splitter.width()))
            rw = max(220, min(520, int(self._legend_saved_width or 304)))
            self._workspace_splitter.setSizes([max(260, total_w - rw), rw])
            self._sync_right_pane_layout()
        self.btn_legend.blockSignals(True)
        try:
            self.btn_legend.setChecked(flag)
        finally:
            self.btn_legend.blockSignals(False)
        self._position_floating_overlays()

    def _on_single_cursor_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        self.canvas.set_single_cursor_mode(bool(checked))
        self._sync_drawer_buttons()

    def _on_ab_button_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        self.canvas.set_ab_mode(bool(checked))
        self._sync_drawer_buttons()

    def _sync_right_pane_layout(self) -> None:
        """同步右侧栏「图例 · 已选信号」与「坐标轴与视图」折叠/展开高度，全折叠时严格置顶。"""
        header_h = 34
        sel_col = self.selected_panel.is_collapsed()
        axis_col = self.axis_view_panel.is_collapsed()
        drawer_open = self.drawer.isVisible() and self.drawer.is_open()

        cur_sizes = list(self._right_splitter.sizes())
        if len(cur_sizes) >= 2:
            if not sel_col and cur_sizes[0] > 60:
                self._right_saved_heights["selected"] = int(cur_sizes[0])
            if not axis_col and cur_sizes[1] > 60:
                self._right_saved_heights["axis"] = int(cur_sizes[1])
            if drawer_open and len(cur_sizes) >= 3 and cur_sizes[2] > 60:
                self._right_saved_heights["drawer"] = int(cur_sizes[2])

        if sel_col:
            self.selected_panel.setMinimumHeight(header_h)
            self.selected_panel.setMaximumHeight(header_h)
        else:
            self.selected_panel.setMinimumHeight(140)
            self.selected_panel.setMaximumHeight(16777215)

        if axis_col:
            self.axis_view_panel.setMinimumHeight(header_h)
            self.axis_view_panel.setMaximumHeight(header_h)
        else:
            self.axis_view_panel.setMinimumHeight(140)
            self.axis_view_panel.setMaximumHeight(16777215)

        if sel_col and axis_col and not drawer_open:
            # 两栏全折叠且抽屉关闭：锁死 splitter 高度并展开底部占位，保证两标题栏紧贴顶部不往下跑
            collapsed_h = header_h * 2 + self._right_splitter.handleWidth()
            self._right_splitter.setMaximumHeight(collapsed_h)
            self._right_splitter.setSizes([header_h, header_h, 0])
            self._right_bottom_fill.setVisible(True)
            self._right_pane_layout.setStretchFactor(self._right_splitter, 0)
            self._right_pane_layout.setStretchFactor(self._right_bottom_fill, 1)
            self._sync_drawer_buttons()
            return

        self._right_bottom_fill.setVisible(False)
        self._right_pane_layout.setStretchFactor(self._right_splitter, 1)
        self._right_pane_layout.setStretchFactor(self._right_bottom_fill, 0)
        self._right_splitter.setMaximumHeight(16777215)

        pane_h = self._right_pane.height() if self._right_pane.height() > 160 else 640
        used = (header_h if sel_col else 0) + (header_h if axis_col else 0)
        expanded_indices: list[tuple[int, int]] = []
        if not sel_col:
            expanded_indices.append((0, max(160, self._right_saved_heights.get("selected", 360))))
        if not axis_col:
            expanded_indices.append((1, max(160, self._right_saved_heights.get("axis", 260))))
        if drawer_open:
            expanded_indices.append((2, max(180, self._right_saved_heights.get("drawer", 240))))
        new_sizes = [header_h if sel_col else 0, header_h if axis_col else 0, 0]
        avail = max(len(expanded_indices) * 140, pane_h - used)
        weight_sum = max(1, sum(w for _, w in expanded_indices))
        for idx, w in expanded_indices:
            new_sizes[idx] = max(140, int(round(avail * w / weight_sum)))
        self._right_splitter.setSizes(new_sizes)
        self._sync_drawer_buttons()

    def _on_style_button_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        if self.is_legend_visible():
            self.axis_view_panel.set_collapsed(not bool(checked), emit=False)
            self._sync_right_pane_layout()
            return
        if checked:
            self._open_view_popover(self.btn_style)
        else:
            self.view_popover.hide()

    def _on_legend_style_requested_at(self, key: str, global_pos: QPoint) -> None:
        """点击图例行内 ⚙：在行旁弹出轻量单曲线样式浮层并定位到该曲线。"""
        self._last_popover_pos = QPoint(global_pos)

    def _on_legend_style_requested(self, key: str) -> None:
        """点击图例/泳道调参入口：在就近位置弹出单曲线样式浮层并定位到该曲线。"""
        if key:
            self.canvas.set_selected_key(key)
        self._sync_style_drawer()
        if key:
            self.style_drawer.select_series(key)
            self.curve_popover.style_panel.select_series(key)
        anchor = getattr(self, "_last_popover_pos", None)
        self._last_popover_pos = None
        if anchor is None:
            if self.is_legend_visible():
                anchor = self.selected_panel.mapToGlobal(
                    QPoint(0, min(80, max(40, self.selected_panel.height() // 3)))
                )
            else:
                anchor = self.mapToGlobal(QPoint(max(200, self.width() // 2), 120))
        self.curve_popover.show_near(anchor)
        self._sync_drawer_buttons()

    def _on_legend_style_toggled(self) -> None:
        """点击图例头部 ⚙：展开或折叠下方平级「坐标轴与视图」栏。"""
        if self.is_legend_visible():
            self._on_style_button_toggled(self.axis_view_panel.is_collapsed())
        else:
            self.axis_view_panel.set_collapsed(not self.axis_view_panel.is_collapsed(), emit=False)

    def _on_show_units_toggled(self, checked: bool) -> None:
        flag = bool(checked)
        self._show_units = flag
        self.selected_panel.set_show_units(flag, emit=False)
        self.axis_view_panel.set_state(show_units=flag)
        self._emit_settings()

    def _on_drawer_visibility_changed(self, visible: bool) -> None:  # noqa: ARG002
        self._on_drawer_width_changed(0)
        self._sync_right_pane_layout()

    def _on_drawer_page_changed(self, page: str) -> None:
        if page == "style":
            self._sync_style_drawer()
        self._sync_right_pane_layout()

    def _on_drawer_closed(self) -> None:
        self._on_drawer_width_changed(0)
        self._sync_right_pane_layout()

    def _sync_canvas_resize_deferred(self) -> None:
        self.canvas.set_resize_deferred(self._layout_animating or self._drawer_animating)

    def _on_drawer_width_changed(self, _width: int) -> None:
        is_anim = bool(self.drawer.is_animating()) if hasattr(self.drawer, "is_animating") else False
        if is_anim != self._drawer_animating:
            self._drawer_animating = is_anim
            self._sync_canvas_resize_deferred()

    def set_layout_animating(self, animating: bool) -> None:
        """供主窗口侧栏展开/折叠动画期间调用，暂缓画布 resize 精化并在动画结束后统一精化一次。"""
        flag = bool(animating)
        if flag != self._layout_animating:
            self._layout_animating = flag
            self._sync_canvas_resize_deferred()

    def _sync_drawer_buttons(self) -> None:
        self._drawer_guard = True
        try:
            axis_open = (
                bool(self.is_legend_visible() and not self.axis_view_panel.is_collapsed())
                or self.view_popover.isVisible()
            )
            self.btn_single_cursor.setChecked(bool(self.canvas._single_cursor_enabled))  # noqa: SLF001
            self.btn_ab.setChecked(bool(self.canvas._ab_enabled))  # noqa: SLF001
            self.btn_style.setChecked(axis_open)
            self.selected_panel.set_style_open_state(axis_open)
        finally:
            self._drawer_guard = False

    # ----------------------------------------------------------- 样式抽屉回调 ----
    def _sync_style_drawer(self) -> None:
        items: list[dict] = []
        for key in self.canvas.visible_keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
                "line_style": style.line_style,
                "pen_style": getattr(style, "pen_style", "solid"),
                "custom_color": bool(getattr(style, "custom_color", False)),
                "line_width": float(style.line_width),
                "y_override": self.canvas.y_override(key),
                "y_auto": self.canvas._series_range(key),  # noqa: SLF001
                "outlier_filter": self.canvas.outlier_filter(key),
            })
        sel = self.canvas.selected_key()
        if sel not in {i["key"] for i in items}:
            sel = items[0]["key"] if items else None
            if sel is not None:
                self.canvas.set_selected_key(sel)
        drawer_sig = (
            tuple((i["key"], i["color"], i["unit"], i["line_style"], i["pen_style"], i["line_width"]) for i in items),
            sel,
        )
        if drawer_sig != self._last_drawer_sig:
            self._last_drawer_sig = drawer_sig
            self.style_drawer.set_series_list(items, selected_key=sel)
            self.curve_popover.style_panel.set_series_list(items, selected_key=sel)
        self.style_drawer.set_global_state(
            show_mean=bool(self.canvas._show_mean),  # noqa: SLF001
            time_format=self._time_format,
            minimap_visible=self.minimap.isVisible(),
        )
        self.axis_view_panel.set_state(
            show_mean=bool(self.canvas._show_mean),  # noqa: SLF001
            time_format=self._time_format,
            minimap_visible=self.minimap.isVisible(),
            show_units=self._show_units,
        )
        self._sync_xy_controls()
        self._sync_ref_lines_panel()

    def _xy_candidate_items(self) -> list[dict]:
        """X-Y 轴可选信号列表：覆盖当前标签页全部已载入信号（含计算信号，不受 T-Y 隐藏状态限制）。"""
        items: list[dict] = []
        for key in self.canvas.keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
            })
        return items

    def _resolve_xy_selection(self) -> tuple[str | None, list[str]]:
        """解析合法的 (x_key, y_keys)：默认 1 对 1 干净展示，绝不把所有信号一股脑全画上去。"""
        all_keys = list(self.canvas.keys())
        if not all_keys:
            self._xy_x_key = None
            self._xy_y_keys = []
            return None, []
        if self._xy_x_key not in all_keys:
            vis = self.canvas.visible_keys()
            self._xy_x_key = vis[0] if (vis and vis[0] in all_keys) else all_keys[0]
        x_key = self._xy_x_key
        valid_y = [k for k in self._xy_y_keys if k in all_keys and k != x_key]
        if not valid_y:
            others = [k for k in all_keys if k != x_key]
            if others:
                vis_others = [k for k in self.canvas.visible_keys() if k in others]
                valid_y = [vis_others[0] if vis_others else others[0]]
        self._xy_y_keys = list(dict.fromkeys(valid_y))
        return x_key, list(self._xy_y_keys)

    def _sync_xy_controls(self) -> None:
        """同步顶置 X-Y 轴选择条与右侧「坐标轴与视图」面板中的 X/Y 选项、对齐与样式。"""
        in_xy = self._x_mode == "xy"
        self._xy_bar.setVisible(in_xy and self.has_data())
        self.axis_view_panel.set_state(
            x_mode=self._x_mode, xy_align=self._xy_align, xy_style=self._xy_style,
        )
        if not in_xy:
            # T-Y 模式下 X-Y 选择条与右侧 X-Y 区域均隐藏，延迟到真正切入 X-Y 时再重建下拉项，切页零开销
            self._sync_mode_buttons()
            return
        items = self._xy_candidate_items()
        x_key, y_keys = self._resolve_xy_selection()
        primary_y = y_keys[0] if y_keys else None
        extra_y = y_keys[1:] if len(y_keys) > 1 else []

        self.axis_view_panel.set_x_signal_options(
            items, selected_x_key=x_key, selected_y_key=primary_y,
        )
        self._xy_bar_guard = True
        try:
            self.combo_xy_bar_x.clear()
            self.combo_xy_bar_y.clear()
            if not items:
                self.combo_xy_bar_x.addItem("暂无信号", "")
                self.combo_xy_bar_y.addItem("暂无信号", "")
                self.combo_xy_bar_x.setEnabled(False)
                self.combo_xy_bar_y.setEnabled(False)
                self.btn_xy_bar_swap.setEnabled(False)
                self.btn_xy_bar_extra_y.setEnabled(False)
                self.btn_xy_bar_plot.setEnabled(False)
            else:
                self.combo_xy_bar_x.setEnabled(True)
                has_two = len(items) >= 2
                self.combo_xy_bar_y.setEnabled(has_two)
                self.btn_xy_bar_swap.setEnabled(has_two)
                self.btn_xy_bar_extra_y.setEnabled(len(items) >= 3)
                self.btn_xy_bar_plot.setEnabled(has_two)
                if not has_two:
                    self.combo_xy_bar_y.addItem("请再添加 1 个信号", "")
                x_idx = 0
                y_idx = -1
                for idx, it in enumerate(items):
                    k = it["key"]
                    lbl = f"{it['name']} [{it['unit']}]" if it["unit"] else it["name"]
                    ico = _color_dot_icon(it["color"], 10)
                    self.combo_xy_bar_x.addItem(ico, lbl, k)
                    if x_key and k == x_key:
                        x_idx = idx
                    if has_two:
                        self.combo_xy_bar_y.addItem(ico, lbl, k)
                        if primary_y and k == primary_y:
                            y_idx = idx
                self.combo_xy_bar_x.setCurrentIndex(x_idx)
                if has_two:
                    if y_idx < 0:
                        y_idx = 1 if x_idx == 0 else 0
                    self.combo_xy_bar_y.setCurrentIndex(y_idx)

            # 叠加 Y 菜单
            self._xy_extra_menu.clear()
            extra_set = set(extra_y)
            candidates_for_extra = [it for it in items if it["key"] not in (x_key, primary_y)]
            if not candidates_for_extra:
                act_none = self._xy_extra_menu.addAction("无其他可叠加信号")
                act_none.setEnabled(False)
            else:
                for it in candidates_for_extra:
                    k = it["key"]
                    lbl = f"{it['name']} [{it['unit']}]" if it["unit"] else it["name"]
                    act = self._xy_extra_menu.addAction(_color_dot_icon(it["color"], 10), lbl)
                    act.setCheckable(True)
                    act.setChecked(k in extra_set)
                    act.toggled.connect(
                        lambda checked, key=k: self.toggle_xy_extra_y(key, bool(checked))
                    )
                if extra_y:
                    self._xy_extra_menu.addSeparator()
                    act_clear = self._xy_extra_menu.addAction("仅保留主 Y 信号")
                    act_clear.triggered.connect(self.clear_xy_extra_y)
            self.btn_xy_bar_extra_y.setText(
                f"叠加 +{len(extra_y)} ▾" if extra_y else "+ 叠加 Y ▾"
            )

            for idx in range(self.combo_xy_bar_style.count()):
                if self.combo_xy_bar_style.itemData(idx) == self._xy_style:
                    self.combo_xy_bar_style.setCurrentIndex(idx)
                    break
            for idx in range(self.combo_xy_bar_align.count()):
                if self.combo_xy_bar_align.itemData(idx) == self._xy_align:
                    self.combo_xy_bar_align.setCurrentIndex(idx)
                    break
            if self._xy_dirty and self._xy_has_plotted:
                self.btn_xy_bar_plot.setText("绘制 ●")
                self.axis_view_panel.btn_xy_plot.setText("重新绘制 X-Y 图 ●")
            else:
                self.btn_xy_bar_plot.setText("绘制")
                self.axis_view_panel.btn_xy_plot.setText("绘制 X-Y 图")
        finally:
            self._xy_bar_guard = False
        self._sync_mode_buttons()

    def _series_picker_items(self) -> list[dict]:
        items: list[dict] = []
        for key in self.canvas.visible_keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
            })
        return items

    def _sync_ref_lines_panel(self) -> None:
        rows: list[dict] = []
        for ln in self.canvas.reference_lines():
            meta = self.canvas._signal_meta.get(ln.target_key) or {}  # noqa: SLF001
            t_lbl = str(meta.get("signal") or ln.target_key) if ln.target_key else "全局"
            unit = self.canvas.effective_unit(ln.target_key) if ln.target_key else ""
            rows.append({
                "id": ln.id,
                "target_key": ln.target_key,
                "target_label": t_lbl,
                "value": ln.value,
                "unit": unit,
                "label": ln.label,
                "color": ln.color,
                "pen_style": ln.pen_style,
                "width": ln.width,
                "visible": ln.visible,
                "axis": ln.axis,
            })
        self.axis_view_panel.set_reference_lines(rows)
        if hasattr(self, "btn_ref_lines"):
            n_ref = len(rows)
            self.btn_ref_lines.setText(i18n.tr(f"参考线 {n_ref}" if n_ref > 0 else "参考线"))
            self._position_floating_overlays()
        if self._x_mode == "xy":
            self.xy_canvas.set_reference_lines(self.canvas.reference_lines())

    def add_reference_line(self, line: ReferenceLine) -> None:
        self.canvas.add_reference_line(line)
        self._sync_ref_lines_panel()
        self._emit_settings()

    def _on_add_ref_line_requested(self, *, default_target: str | None = None,
                                   default_value: float | None = None) -> None:
        items = self._series_picker_items()
        if not items:
            return
        dlg = ReferenceLineDialog(
            items,
            default_target=default_target or self.canvas.selected_key() or items[0]["key"],
            default_value=default_value,
            allow_x_axis=(getattr(self, "_x_mode", "time") == "xy"),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.add_reference_line(dlg.result_line())

    def _on_ref_line_toggled(self, line_id: str, visible: bool) -> None:
        self.canvas.set_reference_line_visible(line_id, visible)
        self._emit_settings()

    def _on_edit_ref_line_requested(self, line_id: str) -> None:
        existing = next((ln for ln in self.canvas.reference_lines() if ln.id == line_id), None)
        if existing is None:
            return
        items = self._series_picker_items()
        dlg = ReferenceLineDialog(
            items,
            existing=existing,
            allow_x_axis=(getattr(self, "_x_mode", "time") == "xy"),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.canvas.update_reference_line(dlg.result_line())
            self._sync_ref_lines_panel()
            self._emit_settings()

    def _on_delete_ref_line_requested(self, line_id: str) -> None:
        existing = next((ln for ln in self.canvas.reference_lines() if ln.id == line_id), None)
        if self.canvas.remove_reference_line(line_id):
            self._sync_ref_lines_panel()
            self._emit_settings()
            if existing is not None:
                self.ref_line_deleted.emit(existing)

    def set_signal_display_override(
        self,
        key: str,
        *,
        unit_override: object = ...,
        decimals_override: object = ...,
    ) -> None:
        """按信号覆盖显示单位与小数位数，并刷新画布、图例、参考线与 X-Y 视图。"""
        self.canvas.set_signal_display_override(
            key,
            unit_override=unit_override,
            decimals_override=decimals_override,
        )
        self._sync_style_drawer()
        self._update_inline_notice()
        if self._x_mode == "xy" and self.has_data():
            self._refresh_xy_view(reset_view=False)
        self._emit_plot_state()
        self._emit_settings()

    def _on_display_settings_requested(self, key: str) -> None:
        if not key:
            return
        meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
        li = self.selected_panel._items_by_key.get(key)  # noqa: SLF001
        sig_name = str(meta.get("signal") or (li.data(_SEL_NAME_ROLE) if li is not None else "") or key)
        orig_unit = self.canvas.original_unit(key)
        if not orig_unit and li is not None and key not in self.canvas._unit_overrides:  # noqa: SLF001
            orig_unit = str(li.data(_SEL_UNIT_ROLE) or "").strip()
        cur_unit_ov = self.canvas._unit_overrides.get(key)  # noqa: SLF001
        cur_dec = self.canvas.effective_decimals(key)
        dlg = SignalDisplayDialog(
            signal_name=sig_name,
            original_unit=orig_unit,
            current_unit_override=cur_unit_ov,
            current_decimals=cur_dec,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            unit_ov, dec_ov = dlg.result_overrides()
            self.set_signal_display_override(
                key, unit_override=unit_ov, decimals_override=dec_ov
            )

    # ------------------------------------------------- Common Axis 分组共轴 ----
    def group_map_for_legend(self) -> dict[str, tuple[str, str]]:
        return self.canvas.group_map_for_legend()

    def create_axis_group(self, name: str, keys: list[str]) -> str | None:
        created = self.canvas.create_axis_group(name, keys)
        if created:
            self._sync_style_drawer()
            self._update_inline_notice()
            self._emit_plot_state()
            self._emit_settings()
        return created

    def remove_from_axis_groups(self, keys: list[str]) -> bool:
        if self.canvas.remove_from_axis_groups(keys):
            self._sync_style_drawer()
            self._update_inline_notice()
            self._emit_plot_state()
            self._emit_settings()
            return True
        return False

    def rename_axis_group(self, old_name: str, new_name: str) -> bool:
        if self.canvas.rename_axis_group(old_name, new_name):
            self._emit_plot_state()
            self._emit_settings()
            return True
        return False

    def _on_group_create_requested(self, keys: list[str]) -> None:
        uniq = list(dict.fromkeys(str(k) for k in (keys or []) if k))
        if len(uniq) < 2:
            return
        default_name = f"组{len(self.canvas.axis_groups()) + 1}"
        name, ok = QInputDialog.getText(
            self, "合并为共轴组 (Common Axis)",
            f"为选中的 {len(uniq)} 条信号输入共轴组名称：",
            text=default_name,
        )
        if ok and name.strip():
            self.create_axis_group(name.strip(), uniq)

    def _on_group_ungroup_requested(self, keys: list[str]) -> None:
        self.remove_from_axis_groups(keys)

    def _on_group_rename_requested(self, old_name: str) -> None:
        new_name, ok = QInputDialog.getText(
            self, "重命名共轴组", "输入新的共轴组名称：", text=old_name
        )
        if ok and new_name.strip():
            self.rename_axis_group(old_name, new_name.strip())

    def _on_canvas_series_clicked(self, key: str) -> None:
        self.style_drawer.select_series(key)
        self.curve_popover.style_panel.select_series(key)
        if hasattr(self, "signal_chip_strip"):
            self.signal_chip_strip.set_selected_key(key)
        if hasattr(self, "selected_panel") and key in self.selected_panel._items_by_key:  # noqa: SLF001
            li = self.selected_panel._items_by_key[key]  # noqa: SLF001
            self.selected_panel.list.setCurrentItem(li)

    def _on_canvas_context_menu(self, global_pos: QPoint) -> None:
        """画布右键单击快捷菜单（右键拖拽 >=4px 仍执行框选放大，互不冲突）。"""
        if not self.has_data():
            return
        menu = QMenu(self)
        act_fit_all = menu.addAction(ui_icons.icon("fit-all", size=13), "全量复位 (R)")
        act_fit_x = menu.addAction(ui_icons.icon("fit-x", size=13), "适配时间轴 (X)")
        act_fit_y = menu.addAction(ui_icons.icon("fit-y", size=13), "适配当前窗口 Y 轴")
        menu.addSeparator()
        act_undo = menu.addAction(ui_icons.icon("undo", size=13), "撤销缩放 (Ctrl+Z)")
        act_redo = menu.addAction(ui_icons.icon("redo", size=13), "重做缩放 (Ctrl+Y)")
        menu.addSeparator()
        single_on = bool(self.canvas._single_cursor_enabled)  # noqa: SLF001
        act_single = menu.addAction(
            ui_icons.icon("cursor-line", size=13),
            "关闭单游尺 C" if single_on else "开启单游尺 C",
        )
        ab_on = bool(self.canvas._ab_enabled)  # noqa: SLF001
        act_ab = menu.addAction(
            ui_icons.icon("ruler", size=13),
            "关闭 A/B 游标" if ab_on else "开启 A/B 游标测量",
        )
        act_style = menu.addAction(ui_icons.icon("sliders-h", size=14), "展开坐标轴与视图设置")
        hit_key, hit_y = self.canvas.hit_y_at(self.canvas._last_context_pos)  # noqa: SLF001
        ref_label = (
            f"在此添加平行参考线 (Y={_fmt_num(hit_y, 5)})…"
            if (hit_key and hit_y is not None and math.isfinite(hit_y))
            else "添加平行参考线…"
        )
        act_add_ref = menu.addAction(ui_icons.icon("ruler", size=14), ref_label)
        menu.addSeparator()
        act_png = menu.addAction(ui_icons.icon("image", size=14), "保存波形截图 (PNG)…")
        act_csv = menu.addAction(ui_icons.icon("table", size=14), "导出当前时间窗口 (CSV)…")
        chosen = menu.exec(global_pos)
        if chosen is act_fit_all:
            self.canvas.fit_all()
        elif chosen is act_fit_x:
            self.canvas.fit_x()
        elif chosen is act_fit_y:
            self.canvas.fit_y()
        elif chosen is act_undo:
            self.canvas.undo_view()
        elif chosen is act_redo:
            self.canvas.redo_view()
        elif chosen is act_single:
            self.btn_single_cursor.setChecked(not single_on)
        elif chosen is act_ab:
            self.btn_ab.setChecked(not ab_on)
        elif chosen is act_style:
            self.btn_style.setChecked(True)
        elif chosen is act_add_ref:
            self._on_add_ref_line_requested(default_target=hit_key, default_value=hit_y)
        elif chosen is act_png:
            self.export_view_png()
        elif chosen is act_csv:
            self.export_window_csv()

    def _on_fit_all_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_all()
        else:
            self.canvas.fit_all()

    def _on_fit_x_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_x()
        else:
            self.canvas.fit_x()

    def _on_fit_y_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_y()
        else:
            self.canvas.fit_y()

    # ------------------------------------------------- X-Y 自定义信号轴模式 ----
    def x_mode(self) -> str:
        return self._x_mode

    def set_x_mode(self, mode: str) -> None:
        target = "xy" if str(mode) == "xy" else "time"
        self._x_mode = target
        self.axis_view_panel.set_state(x_mode=target)
        self._sync_mode_buttons()
        if self.has_data():
            if target == "xy":
                self._resolve_xy_selection()
                self._stage_stack.setCurrentWidget(self.xy_canvas)
                self._sync_xy_controls()
                # 不在切入 X-Y 时自动触发重算；等待用户确认 X/Y 后点击「绘制」
                if not self._xy_has_plotted:
                    msg = (
                        "当前仅加载了 1 个信号 · 请至少勾选 2 个信号，再分别选择 X 轴与 Y 轴信号"
                        if len(self.canvas.keys()) < 2
                        else "请在上方选择 X 轴与 Y 轴信号，然后点击「绘制」生成 X-Y 图"
                    )
                    self.xy_canvas.set_xy_data(
                        x_label="", x_unit="", series=[],
                        draw_style=self._xy_style, align_mode=self._xy_align,
                        ref_lines=self.canvas.reference_lines(), reset_view=True,
                        empty_message=msg,
                    )
            else:
                self._xy_bar.setVisible(False)
                self._stage_stack.setCurrentWidget(self.scroll)
                self.canvas.update()
        else:
            self._xy_bar.setVisible(False)
        self._sync_signal_chips()
        self._update_minimap_visibility()
        self._position_floating_overlays()

    def plot_xy_now(self) -> None:
        """显式触发 X-Y 关系图计算与绘制（由「绘制」按钮调用）。"""
        if not self.has_data():
            return
        if self._x_mode != "xy":
            self._x_mode = "xy"
            self.axis_view_panel.set_state(x_mode="xy")
            self._stage_stack.setCurrentWidget(self.xy_canvas)
        self._xy_dirty = False
        self._xy_has_plotted = True
        self._refresh_xy_view(reset_view=True)
        self._sync_xy_controls()

    def set_xy_signal(self, x_key: str) -> None:
        """设置 X-Y 模式的 X 轴信号；仅更新选项并标记待绘制，不自动重算。"""
        key = str(x_key or "").strip()
        if not key:
            return
        prev_x = self._xy_x_key
        if self._xy_y_keys and self._xy_y_keys[0] == key and prev_x and prev_x != key:
            self._xy_y_keys[0] = prev_x
        else:
            self._xy_y_keys = [k for k in self._xy_y_keys if k != key]
        self._xy_x_key = key
        self._xy_dirty = True
        self._sync_xy_controls()

    def set_xy_y_signal(self, y_key: str) -> None:
        """直接设置 X-Y 模式的主 Y 轴信号；仅更新选项并标记待绘制，不自动重算。"""
        key = str(y_key or "").strip()
        if not key:
            return
        prev_primary_y = self._xy_y_keys[0] if self._xy_y_keys else None
        extras = [k for k in self._xy_y_keys[1:] if k != key]
        if self._xy_x_key == key and prev_primary_y and prev_primary_y != key:
            self._xy_x_key = prev_primary_y
            extras = [k for k in extras if k != prev_primary_y]
        self._xy_y_keys = [key, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def toggle_xy_extra_y(self, y_key: str, enabled: bool) -> None:
        """在当前主 Y 基础上叠加/移除额外 Y 轴信号（等待点击「绘制」更新）。"""
        key = str(y_key or "").strip()
        if not key or key == self._xy_x_key:
            return
        if not self._xy_y_keys:
            if enabled:
                self._xy_y_keys = [key]
        else:
            primary = self._xy_y_keys[0]
            extras = [k for k in self._xy_y_keys[1:] if k != key]
            if enabled and key != primary:
                extras.append(key)
            self._xy_y_keys = [primary, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def clear_xy_extra_y(self) -> None:
        if len(self._xy_y_keys) > 1:
            self._xy_y_keys = [self._xy_y_keys[0]]
            self._xy_dirty = True
            self._sync_xy_controls()

    def swap_xy_signals(self) -> None:
        """一键互换 X 轴与主 Y 轴信号（等待点击「绘制」更新）。"""
        x_key, y_keys = self._resolve_xy_selection()
        if not x_key or not y_keys:
            return
        primary_y = y_keys[0]
        extras = [k for k in y_keys[1:] if k != x_key]
        self._xy_x_key = primary_y
        self._xy_y_keys = [x_key, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def _on_xy_bar_x_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_x.itemData(index) or "")
        if val:
            self.set_xy_signal(val)

    def _on_xy_bar_y_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_y.itemData(index) or "")
        if val:
            self.set_xy_y_signal(val)

    def _on_xy_bar_style_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_style.itemData(index) or "scatter")
        self.set_xy_style(val)

    def _on_xy_bar_align_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_align.itemData(index) or "zoh")
        self.set_xy_align(val)

    def _on_set_xy_x_from_menu(self, key: str) -> None:
        self.set_xy_signal(key)
        self.set_x_mode("xy")

    def _on_set_xy_y_from_menu(self, key: str) -> None:
        self.set_xy_y_signal(key)
        self.set_x_mode("xy")

    def set_xy_align(self, align_mode: str) -> None:
        self._xy_align = "linear" if str(align_mode) == "linear" else "zoh"
        self._xy_dirty = True
        self._sync_xy_controls()

    def set_xy_style(self, style: str) -> None:
        self._xy_style = "line" if str(style) == "line" else "scatter"
        self.xy_canvas.set_draw_style(self._xy_style)
        self._sync_xy_controls()

    def _refresh_xy_view(self, *, reset_view: bool = False) -> None:
        """从 Rust 帧缓存（或静态数据）读取对齐后的 X-Y 数据并更新 XyPlotCanvas。"""
        if not self.has_data():
            return
        x_key, y_keys = self._resolve_xy_selection()
        if not x_key or not y_keys:
            msg = (
                "当前仅加载了 1 个信号 · 请至少勾选 2 个信号，再分别选择 X 轴与 Y 轴信号"
                if len(self.canvas.keys()) == 1
                else "请在上方分别选择 X 轴信号与 Y 轴信号"
            )
            self.xy_canvas.set_xy_data(
                x_label="", x_unit="", series=[],
                draw_style=self._xy_style, align_mode=self._xy_align,
                ref_lines=self.canvas.reference_lines(), reset_view=reset_view,
                empty_message=msg,
            )
            return
        x_meta = self.canvas._signal_meta.get(x_key) or {}  # noqa: SLF001
        x_label = str(x_meta.get("signal") or x_key)
        x_unit = self.canvas.effective_unit(x_key)

        t0, t1 = float(self.canvas._view[0]), float(self.canvas._view[1])  # noqa: SLF001
        raw_series: list[dict] = []
        if self._session is not None and hasattr(self._session, "xy_series"):
            try:
                gw = max(300, int(self.xy_canvas.width() or 800))
                gh = max(240, int(self.xy_canvas.height() or 500))
                resp = self._session.xy_series(
                    x_key, y_keys, t0, t1, self._xy_align, 8000, gw, gh,
                )
                for item in (resp.get("series") or []):
                    yk = str(item.get("key") or "")
                    ym = self.canvas._signal_meta.get(yk) or {}  # noqa: SLF001
                    st = self.canvas.style(yk)
                    raw_series.append({
                        "key": yk,
                        "name": str(ym.get("signal") or yk),
                        "unit": self.canvas.effective_unit(yk),
                        "color": st.color,
                        "width": float(st.line_width),
                        "x": list(item.get("x") or []),
                        "y": list(item.get("y") or []),
                        "t": list(item.get("t") or []),
                        "raw_count": int(item.get("raw_count") or len(item.get("x") or [])),
                    })
            except Exception as exc:  # noqa: BLE001
                self._inline_notice.setText(f"X-Y 取数失败：{exc}")
                self._inline_notice.setVisible(True)
        else:
            # 降级静态数据：使用当前画布缓存的 mean 序列按相同时间索引配对
            xc = self.canvas.cache_for(x_key)
            if xc is not None and xc.times:
                for yk in y_keys:
                    yc = self.canvas.cache_for(yk)
                    if yc is None or not yc.times:
                        continue
                    xs_out: list[float] = []
                    ys_out: list[float] = []
                    ts_out: list[float] = []
                    n = min(len(xc.means), len(yc.means), len(xc.times))
                    for i in range(n):
                        xv, yv = xc.means[i], yc.means[i]
                        if _finite(xv) and _finite(yv):
                            xs_out.append(float(xv))
                            ys_out.append(float(yv))
                            ts_out.append(float(xc.times[i]))
                    ym = self.canvas._signal_meta.get(yk) or {}  # noqa: SLF001
                    st = self.canvas.style(yk)
                    raw_series.append({
                        "key": yk,
                        "name": str(ym.get("signal") or yk),
                        "unit": self.canvas.effective_unit(yk),
                        "color": st.color,
                        "width": float(st.line_width),
                        "x": xs_out,
                        "y": ys_out,
                        "t": ts_out,
                        "raw_count": len(xs_out),
                    })

        self.xy_canvas.set_xy_data(
            x_label=x_label,
            x_unit=x_unit,
            series=raw_series,
            draw_style=self._xy_style,
            align_mode=self._xy_align,
            ref_lines=self.canvas.reference_lines(),
            reset_view=reset_view,
        )

    def _on_style_color_changed(self, key: str, color: str) -> None:
        self.canvas.set_series_color(key, color)
        self.style_drawer.sync_series_state(key, color=color)
        self.curve_popover.style_panel.sync_series_state(key, color=color)
        if self._overview_populated and self.canvas.is_full_view():
            self.minimap.set_overview(self.canvas.overview_series(3))
        self._emit_plot_state()
        self._emit_settings()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)

    def _on_style_line_style_changed(self, key: str, style: str) -> None:
        self.canvas.set_series_line_style(key, style)
        self.style_drawer.sync_series_state(key, line_style=style)
        self.curve_popover.style_panel.sync_series_state(key, line_style=style)
        self._emit_plot_state()
        self._emit_settings()

    def _on_style_pen_style_changed(self, key: str, pen_style: str) -> None:
        self.canvas.set_series_pen_style(key, pen_style)
        self.style_drawer.sync_series_state(key, pen_style=pen_style)
        self.curve_popover.style_panel.sync_series_state(key, pen_style=pen_style)
        self._emit_settings()

    def palette_id(self) -> str:
        return self._palette_id

    def apply_palette(self, palette_id: str, *, recolor_all: bool = False) -> str:
        """切换曲线配色方案；``recolor_all=True`` 时重新着色全部曲线。"""
        pid = self.canvas.set_palette(palette_id, recolor_all=recolor_all)
        self._palette_id = pid
        self.axis_view_panel.set_palette_id(pid)
        self.style_drawer.set_palette_id(pid)
        self.curve_popover.style_panel.set_palette_id(pid)
        self.selected_panel.set_palette_id(pid)
        self._sync_style_drawer()
        if recolor_all:
            if self._overview_populated and self.canvas.is_full_view():
                self.minimap.set_overview(self.canvas.overview_series(3))
            if self._x_mode == "xy":
                self._refresh_xy_view(reset_view=False)
            self._emit_plot_state()
        self._emit_settings()
        return pid

    def _on_palette_changed(self, palette_id: str, recolor_all: bool) -> None:
        self.apply_palette(palette_id, recolor_all=bool(recolor_all))

    def _on_style_line_width_changed(self, key: str, width: float) -> None:
        self.canvas.set_series_line_width(key, width)
        self.style_drawer.sync_series_state(key, line_width=width)
        self.curve_popover.style_panel.sync_series_state(key, line_width=width)
        self._emit_settings()

    def _on_style_mean_toggled(self, checked: bool) -> None:
        self.canvas._show_mean = bool(checked)  # noqa: SLF001
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.axis_view_panel.set_state(show_mean=bool(checked))
        self.style_drawer.set_global_state(show_mean=bool(checked))
        self.canvas.update()

    def _on_style_y_range_changed(self, key: str, lo, hi) -> None:
        self.canvas.set_y_override(key, lo, hi)
        ov = None if (lo is None or hi is None) else (float(lo), float(hi))
        self.style_drawer.sync_series_state(key, y_override=ov, update_override=True)
        self.curve_popover.style_panel.sync_series_state(key, y_override=ov, update_override=True)

    def _on_style_outlier_filter_changed(self, key: str, spec) -> None:
        res = self.canvas.set_signal_outlier_filter(key, spec if isinstance(spec, dict) else None)
        if not res.get("ok"):
            return
        flt = self.canvas.outlier_filter(key)
        y_auto = self.canvas._series_range(key)  # noqa: SLF001
        self.style_drawer.sync_series_state(
            key, y_auto=y_auto, outlier_filter=flt, update_outlier=True,
        )
        self.curve_popover.style_panel.sync_series_state(
            key, y_auto=y_auto, outlier_filter=flt, update_outlier=True,
        )
        if self._overview_populated and self.canvas.is_full_view():
            self.minimap.set_overview(self.canvas.overview_series(3))
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)
        self._emit_settings()

    def _on_style_time_format_changed(self, fmt: str) -> None:
        self.apply_time_format(fmt, emit=True)

    def _on_style_minimap_toggled(self, checked: bool) -> None:
        self._minimap_user_pref = bool(checked)
        self._update_minimap_visibility()

    # ----------------------------------------------------------- Minimap 联动 ----
    def _on_canvas_viewport_changed(self, full_t0: float, full_t1: float,
                                    view_t0: float, view_t1: float) -> None:
        self.minimap.set_range(full_t0, full_t1, view_t0, view_t1)
        self._update_minimap_visibility()

    def _on_canvas_view_refreshed(self) -> None:
        if self.has_data():
            if self.canvas.is_full_view():
                self.minimap.set_overview(self.canvas.overview_series(3))
                self._overview_populated = True
            elif not self._overview_populated and self._session is not None:
                # 首次加载默认处于局部视口时，主动拉一次轻量 240px 全跨度概览填满缩略图，避免空白。
                try:
                    full_t0, full_t1 = self.canvas._full  # noqa: SLF001
                    if full_t1 > full_t0 and self.canvas.visible_keys():
                        ov = self._session.view(float(full_t0), float(full_t1), 240)
                        times = list(ov.get("t") or [])
                        series_map = {
                            str(s.get("key")): s
                            for s in (ov.get("series") or [])
                            if s.get("key")
                        }
                        items = []
                        for key in self.canvas.visible_keys()[:3]:
                            s = series_map.get(key)
                            if not s or not times:
                                continue
                            lo, hi = _safe_range(*self.canvas._y_range(key))  # noqa: SLF001
                            items.append({
                                "key": key,
                                "color": self.canvas.style(key).color,
                                "times": times,
                                "mins": list(s.get("min") or []),
                                "maxs": list(s.get("max") or []),
                                "means": list(s.get("mean") or []),
                                "lo": lo,
                                "hi": hi,
                            })
                        if items:
                            self.minimap.set_overview(items)
                            self._overview_populated = True
                except Exception:
                    pass
        self._update_minimap_visibility()

    def _update_minimap_visibility(self) -> None:
        if not self.has_data() or not self.canvas.any_visible():
            should_show = False
        elif self._x_mode == "xy":
            # X-Y 模式下始终显示时间概览缩略条，便于框选任意工况时间段
            should_show = True
        elif self._minimap_user_pref is not None:
            should_show = bool(self._minimap_user_pref)
        else:
            should_show = not self.canvas.is_full_view()
        if self.minimap.isVisible() != should_show:
            self.minimap.setVisible(should_show)
            self.style_drawer.set_global_state(minimap_visible=should_show)
            self.axis_view_panel.set_state(minimap_visible=should_show)

    def _on_minimap_window_requested(self, t0: float, t1: float, coarse: bool) -> None:
        self.canvas.set_view_window(t0, t1, coarse=coarse, push_undo=(not coarse))
        if self._x_mode == "xy" and not coarse:
            self._refresh_xy_view(reset_view=False)

    def _on_minimap_fit_requested(self) -> None:
        self.canvas.fit_x()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)

    # ----------------------------------------------------------- 会话生命周期 ----
    def has_data(self) -> bool:
        return self._session is not None or self._static_data is not None

    def _allowed_keys(self) -> list[str]:
        return _allowed_keys_from_selection(self._config.get("selected"), self._info)

    def _reap_add_worker(self) -> None:
        worker = self._add_worker
        self._add_worker = None
        self._pending_keys.clear()
        self._loading_keys.clear()
        self._cancelled_loading_keys.clear()
        if worker is not None:
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if worker.isRunning():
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
            else:
                try:
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def _release_previous_session(self) -> None:
        self._session_gen += 1
        self._prefetch_timer.stop()
        self._prefetch_seen_busy = False
        self._prefetch_pending_refresh = False
        self._uncached_keys.clear()
        self._warm_pyramid_keys.clear()
        self._materialized_computed_json.clear()
        self._last_drawer_sig = None
        self._reap_add_worker()
        old_session = self._session
        self._session = None
        self.canvas.close_session()
        if old_session is not None:
            try:
                old_session.close()
            except Exception:  # noqa: BLE001
                pass

    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    config: dict | None = None,
                    initial_keys: list[str] | None = None, *,
                    active_tab_keys: list[str] | None = None,
                    format_meta: dict | None = None,
                    settings: dict | None = None,
                    time_format: str | None = None,
                    cache_budget_mb: int | None = None) -> None:
        self._release_previous_session()
        self._closed = False
        self._error_code = None
        self._static_data = None
        self._streaming_preview_active = False
        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        if config is not None:
            self._config = dict(config)
        if time_format:
            self._time_format = str(time_format)
            self.canvas._time_format = self._time_format  # noqa: SLF001
        if cache_budget_mb is not None:
            self._cache_budget_mb = int(cache_budget_mb)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._format_meta = dict(format_meta or self._format_meta)
        self._initial_keys = list(initial_keys or [])
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self.minimap.clear_overview()
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)

        allowed = self._allowed_keys()
        if active_tab_keys is not None:
            info_keys = {str(s.get("key") or "") for s in (self._info.get("signals") or [])}
            tab_filtered = [k for k in active_tab_keys if k in info_keys]
            if tab_filtered:
                allowed = tab_filtered
        first = [key for key in self._initial_keys if key in set(allowed)]
        if not first:
            first = allowed[:WORKSPACE_DEFAULT_MAX_VISIBLE]
        self.canvas.set_session(
            session, self._info, self._stats, allowed_keys=allowed,
            initial_keys=first, format_meta=self._format_meta,
            settings=settings or self._view_settings,
            max_initial=None)
        self._initial_keys = first
        # 记录尚在后台预取的未缓存信号（如 ch1 已命中缓存、ch2 正后台补采），消除 250ms 轮询竞态
        uncached: set[str] = set()
        for row in (self._stats or []):
            if row.get("pending") and row.get("key"):
                uncached.add(str(row["key"]))
        for item in (self._info.get("signals") or []):
            k = str(item.get("key") or "")
            if k in set(first) and not item.get("cached", True):
                uncached.add(k)
        self._uncached_keys = uncached
        self._prefetch_pending_refresh = bool(uncached or self._info.get("prefetch_busy"))
        self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        self._sync_style_drawer()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._schedule_prefetch_poll()
        self._warm_pyramid_keys.update(self.canvas.active_keys())
        self._activate_keys(self.canvas.visible_keys())
        self.materialize_computed_signals()
        self._emit_plot_state()
        self._emit_settings()

    def set_static_data(self, data: dict | None, *, time_format: str | None = None,
                        settings: dict | None = None, on_refetch=None) -> None:
        self._release_previous_session()
        self._closed = False
        self._error_code = None
        self._streaming_preview_active = False
        self._static_data = dict(data or {})
        self._on_refetch = on_refetch
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._cache_bytes = 0
        self._cache_hit = False
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)

        self.canvas.set_static_data(self._static_data, self._time_format,
                                    settings=settings or self._view_settings,
                                    max_initial=None)
        self.minimap.set_overview(self.canvas.overview_series(3))
        self._overview_populated = True
        self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        self._sync_style_drawer()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._emit_plot_state()
        self._emit_settings()

    def update_streaming_preview(self, partial: dict, notice_text: str = "") -> None:
        """大容量 BLF 后台建缓存期间，提前将已扫描部分的降采样曲线渲染到画布并持续生长。"""
        if not isinstance(partial, dict) or not (partial.get("series") or []):
            return
        self._streaming_preview_active = True
        self._static_data = dict(partial)
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)
        self.canvas.update_streaming_data(
            partial,
            time_format=self._time_format,
            settings=self._view_settings,
        )
        self._stage_stack.setCurrentIndex(1)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        if notice_text:
            self._inline_notice.setText(notice_text)
            self._inline_notice.setVisible(True)
        self._emit_plot_state()

    def show_cache_error(self, message: str, code: str | None = "CACHE_BUDGET_EXCEEDED",
                         *, cache_budget_mb: int | None = None) -> None:
        self._error_code = code
        if cache_budget_mb is not None:
            self._cache_budget_mb = int(cache_budget_mb)
        self.banner_label.setText(f"<b>预览会话未创建</b><br>{message}")
        self.banner.setVisible(True)
        cache_error = (code == "CACHE_BUDGET_EXCEEDED"
                       or "CACHE_BUDGET_EXCEEDED" in str(message))
        self.btn_raise.setVisible(cache_error)
        self.btn_reduce.setText("只预览更少报文" if cache_error else "重新选择信号")
        self.btn_reduce.setVisible(True)
        self.btn_nocache.setVisible(cache_error)
        if not self.has_data():
            self._stage_stack.setCurrentIndex(0)
            self._set_toolbar_enabled(False)

    def clear_session(self) -> None:
        self._release_previous_session()
        self._static_data = None
        self._info = {}
        self._stats = []
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self._error_code = None
        self.canvas.clear_data()
        self.minimap.clear_overview()
        self.minimap.setVisible(False)
        self._xy_dirty = True
        self._xy_has_plotted = False
        self._xy_bar.setVisible(False)
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)
        self._inline_notice.setVisible(False)
        self._stage_stack.setCurrentIndex(0)
        self._set_toolbar_enabled(False)
        self._sync_style_drawer()
        self._emit_plot_state()

    def shutdown(self) -> None:
        """安全释放所有会话与后台线程（主窗口关闭时调用，幂等）。"""
        if self._closed:
            return
        self._closed = True
        self._session_gen += 1
        self._prefetch_timer.stop()
        self._settings_timer.stop()
        self._save_view_settings_now()
        self.canvas._refine_timer.stop()  # noqa: SLF001
        self.canvas._pan_timer.stop()  # noqa: SLF001
        self._release_previous_session()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.shutdown()
        super().closeEvent(event)

    # ------------------------------------------------ Option A 可见性接口 ----
    def set_signal_visible(self, key: str, visible: bool) -> None:
        if key not in self.canvas._visible:  # noqa: SLF001
            return
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible(key, bool(visible))
        if visible:
            self._activate_keys([key])
        else:
            self._deactivate_keys([key])
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._emit_plot_state()
        self._emit_settings()

    def set_signals_visible(self, keys: list[str], visible: bool) -> None:
        """批量切换一组信号的可见性（用于左侧报文/通道节点一键勾选）。"""
        valid = [str(k) for k in keys if str(k) in self.canvas._visible]  # noqa: SLF001
        if not valid:
            return
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible_bulk({k: bool(visible) for k in valid})
        if visible:
            self._activate_keys(valid)
        else:
            self._deactivate_keys(valid)
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._emit_plot_state()
        self._emit_settings()

    def set_all_visible(self, visible: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_all_visible(bool(visible))
        if visible:
            self._activate_keys(self.canvas.keys())
        else:
            self._deactivate_keys(self.canvas.keys())
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._emit_plot_state()
        self._emit_settings()

    def solo_signal(self, key: str) -> None:
        """独奏某条信号；再次调用恢复独奏前状态。"""
        if key not in self.canvas._visible:  # noqa: SLF001
            return
        if self._solo_key == key and self._solo_backup is not None:
            backup = dict(self._solo_backup)
            self._solo_backup = None
            self._solo_key = None
            self.canvas.set_series_visible_bulk(backup)
            to_activate = [k for k, vis in backup.items() if vis]
            to_deactivate = [k for k, vis in backup.items() if not vis]
            if to_activate:
                self._activate_keys(to_activate)
            if to_deactivate:
                self._deactivate_keys(to_deactivate)
        else:
            self._solo_backup = {k: bool(self.canvas._visible.get(k))  # noqa: SLF001
                                 for k in self.canvas.keys()}
            self._solo_key = key
            self.canvas.set_series_visible_bulk({k: (k == key) for k in self.canvas.keys()})
            self.canvas.set_selected_key(key)
            self._activate_keys([key])
            self._deactivate_keys([k for k in self.canvas.keys() if k != key])
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._emit_plot_state()
        self._emit_settings()

    def set_highlight_key(self, key: str) -> None:
        self.canvas.set_highlight_key(key)

    def select_signal(self, key: str | None) -> None:
        self.canvas.set_selected_key(key)
        self.style_drawer.select_series(key)

    def is_signal_visible(self, key: str) -> bool:
        return bool(self.canvas._visible.get(key, False))  # noqa: SLF001

    def series_color(self, key: str) -> str:
        if key in self.canvas._styles:  # noqa: SLF001
            return self.canvas._styles[key].color  # noqa: SLF001
        return ""

    def set_signal_color(self, key: str, color: str) -> None:
        if key not in self.canvas._styles or not QColor(color).isValid():  # noqa: SLF001
            return
        self._on_style_color_changed(key, color)
        self._sync_style_drawer()

    def visible_keys(self) -> set[str]:
        return set(self.canvas.visible_keys())

    def colors_by_key(self) -> dict[str, str]:
        return {k: s.color for k, s in self.canvas._styles.items()}  # noqa: SLF001

    def line_styles_by_key(self) -> dict[str, str]:
        return {k: s.line_style for k, s in self.canvas._styles.items()}  # noqa: SLF001

    def loading_keys(self) -> set[str]:
        return set(self._loading_keys) | set(self._uncached_keys)

    def sync_selected_keys_incremental(
        self,
        selected: dict,
        ordered_keys: list[str],
        preferred_visible: list[str] | None = None,
        *,
        defer_ui: bool = False,
    ) -> bool:
        """智能增量刷新：数据源未变时直接复用现有 PlotSession，仅对新增/移除信号增量加载。"""
        if self._session is None or not ordered_keys:
            return False
        ordered = list(dict.fromkeys(str(k) for k in ordered_keys if k))
        # 若所需 key 的元数据已全部在 canvas._signal_meta 中且均已缓存，免去跨 FFI 重建整个 info_for_keys dict
        meta_map = self.canvas._signal_meta  # noqa: SLF001
        if all(k in meta_map and meta_map[k].get("cached", True) for k in ordered):
            sig_by_key = {k: meta_map[k] for k in ordered}
        else:
            try:
                if hasattr(self._session, "info_for_keys"):
                    fresh_info = self._session.info_for_keys(ordered)
                else:
                    fresh_info = self._session.info()
            except Exception:  # noqa: BLE001
                return False
            self._info = dict(fresh_info)
            sig_by_key = {
                str(item.get("key")): dict(item)
                for item in (fresh_info.get("signals") or [])
                if item.get("key")
            }
        valid_ordered = [k for k in ordered if k in sig_by_key]
        if not valid_ordered:
            return False
        self._config["selected"] = dict(selected or {})
        old_set = set(self.canvas.keys())
        new_set = set(valid_ordered)
        removed = [k for k in self.canvas.keys() if k not in new_set]
        if removed:
            self._deactivate_keys(removed)
        new_vis_map: dict[str, bool] = {}
        vis_pref = set(preferred_visible) if preferred_visible is not None else None
        for idx, k in enumerate(valid_ordered):
            self.canvas._signal_meta[k] = sig_by_key[k]  # noqa: SLF001
            if k not in self.canvas._styles:  # noqa: SLF001
                col, pen = series_color_and_pen(len(self.canvas._styles) + idx, self._palette_id)
                self.canvas._styles[k] = SeriesStyle(col, pen_style=pen)  # noqa: SLF001
            if vis_pref is not None:
                new_vis_map[k] = k in vis_pref
            elif k in old_set:
                new_vis_map[k] = bool(self.canvas._visible.get(k, True))  # noqa: SLF001
            else:
                new_vis_map[k] = True
        self.canvas._keys = list(valid_ordered)  # noqa: SLF001
        self.canvas._visible = new_vis_map  # noqa: SLF001
        for k in removed:
            self.canvas._y_override.pop(k, None)  # noqa: SLF001
        # 保留 canvas._cache 供切回旧标签页秒显，仅超 512 条时按非当前页淘汰，防止内存无限增长
        if len(self.canvas._cache) > 512:  # noqa: SLF001
            for k in list(self.canvas._cache.keys()):  # noqa: SLF001
                if k not in new_set:
                    self.canvas._cache.pop(k, None)  # noqa: SLF001
                    if len(self.canvas._cache) <= 384:  # noqa: SLF001
                        break
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        to_activate = [k for k in valid_ordered if new_vis_map.get(k, False)]
        for k in to_activate:
            if not sig_by_key[k].get("cached", True):
                self._uncached_keys.add(k)
                self._prefetch_pending_refresh = True
        # 热金字塔快路径：已在 Rust 内存建好金字塔且已有统计的信号直接同步激活（<0.5ms），避免切回多信号视图时起后台线程再刷一遍
        active_now = set(self.canvas.active_keys())
        warm_keys: list[str] = []
        cold_keys: list[str] = []
        can_fast = len(self._warm_pyramid_keys) <= 512
        for k in to_activate:
            if k in active_now:
                continue
            if can_fast and k in self._warm_pyramid_keys:  # noqa: SLF001
                warm_keys.append(k)
            else:
                cold_keys.append(k)
        if warm_keys and self._session is not None:
            try:
                self._session.add_signals(warm_keys)
                self.canvas.set_active_keys(self.canvas.active_keys() + warm_keys)
            except Exception:  # noqa: BLE001
                cold_keys = warm_keys + cold_keys
        if cold_keys:
            self._activate_keys(cold_keys)
        if self._stage_stack.currentWidget() is self._empty_tab_picker:
            self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        if not defer_ui:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self.clear_stale_notice()
            self._emit_plot_state()
            self._emit_settings()
        else:
            if cold_keys or self._uncached_keys:
                self._schedule_prefetch_poll()
            self.clear_stale_notice()
        return True

    def reorder_keys(self, new_order: list[str]) -> None:
        self.canvas.reorder_keys(new_order)
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_settings()

    def show_empty_tab_picker(
        self,
        loaded_items: list[dict],
        *,
        other_tabs: list[tuple[int, str, int]] | None = None,
    ) -> None:
        """当共享会话已打开但当前标签页尚无信号时，在画布中央显示「从已加载信号快速添加」面板。"""
        if not self.has_data():
            return
        if loaded_items or (other_tabs and any(t[2] > 0 for t in other_tabs)):
            self._empty_tab_picker.set_candidates(loaded_items, other_tabs=other_tabs)
            self._xy_bar.setVisible(False)
            self._stage_stack.setCurrentWidget(self._empty_tab_picker)
        else:
            self._stage_stack.setCurrentWidget(self.scroll)

    def loaded_session_signal_items(
        self,
        *,
        exclude_keys: set[str] | None = None,
        other_tab_keys: set[str] | None = None,
    ) -> list[dict]:
        """收集当前 PlotSession 中已缓存/已加载的可选信号列表（其他标签页用到的置顶）。"""
        excl = set(exclude_keys or set())
        other = set(other_tab_keys or set())
        raw_sigs: list[dict] = []
        cached_info_sigs = list((self._info or {}).get("signals") or [])
        if cached_info_sigs and not self._prefetch_pending_refresh:
            raw_sigs = cached_info_sigs
        elif self._session is not None:
            try:
                info = self._session.info()
                self._info = dict(info)
                raw_sigs = list(info.get("signals") or [])
            except Exception:  # noqa: BLE001
                raw_sigs = cached_info_sigs
        else:
            raw_sigs = cached_info_sigs
        warm = self._warm_pyramid_keys
        items: list[dict] = []
        seen: set[str] = set()
        for s in raw_sigs:
            key = str(s.get("key") or "")
            if not key or key in excl or key in seen:
                continue
            cached = bool(s.get("cached", False)) or (key in warm)
            if not cached and key not in other:
                continue
            seen.add(key)
            items.append({
                "key": key,
                "signal": str(s.get("signal") or key),
                "message": str(s.get("message") or ""),
                "unit": self.canvas.effective_unit(key) or str(s.get("unit") or ""),
                "cached": cached,
                "in_other_tabs": key in other,
            })
        items.sort(key=lambda it: (0 if it["in_other_tabs"] else 1, it["signal"].lower(), it["key"]))
        return items

    def capture_tab_snapshot(
        self,
        tab: view_tabs.ViewTabState,
        *,
        selected_keys: list[str],
        pre_load_visible: dict[str, bool],
    ) -> None:
        """将当前画布与视图设置快照写入指定标签页对象。"""
        tab.selected_keys = list(selected_keys)
        tab.pre_load_visible = {str(k): bool(v) for k, v in pre_load_visible.items()}
        tab.plot_settings = self.plot_settings()
        tab.x_mode = self._x_mode
        tab.xy_x_key = self._xy_x_key
        tab.xy_y_keys = list(self._xy_y_keys)
        tab.xy_align = self._xy_align
        tab.xy_style = self._xy_style
        if self.has_data():
            tab.viewport = [float(self.canvas._view[0]), float(self.canvas._view[1])]  # noqa: SLF001
            tab.y_overrides = {
                k: [float(lo), float(hi)]
                for k, (lo, hi) in self.canvas._y_override.items()  # noqa: SLF001
            }

    def apply_tab_state(
        self,
        tab: view_tabs.ViewTabState,
        *,
        link_time_axis: bool = False,
        linked_viewport: list[float] | None = None,
    ) -> None:
        """切换到指定标签页（共享 PlotSession，仅对当前标签页可见信号懒加载金字塔）。"""
        ps = dict(tab.plot_settings or {})
        self._solo_backup = None
        self._solo_key = None

        # 先批量清空属于上一个标签页的参考线、共轴组与单位覆盖，避免 4 次冗余重排与重绘
        self.canvas._ref_lines.clear()  # noqa: SLF001
        self.canvas._axis_groups.clear()  # noqa: SLF001
        self.canvas._unit_overrides.clear()  # noqa: SLF001
        self.canvas._decimals_overrides.clear()  # noqa: SLF001
        self.canvas._y_override.clear()  # noqa: SLF001
        self._computed_specs.clear()
        self._computed_errors.clear()
        self._xy_dirty = True
        self._xy_has_plotted = False

        if self._session is not None:
            keys = list(tab.selected_keys or [])
            if not keys:
                # 保持共享 PlotSession 存活，仅清空画布可见信号
                old_keys = list(self.canvas.keys())
                if old_keys:
                    self._deactivate_keys(old_keys)
                self.canvas._keys = []  # noqa: SLF001
                self.canvas._visible = {}  # noqa: SLF001
                self.canvas._geometry.clear()  # noqa: SLF001
                self.canvas._backing_pixmap = None  # noqa: SLF001
                self.canvas._invalidate_layout()  # noqa: SLF001
                self.canvas.set_empty_message("当前标签页暂无信号 · 请在左侧 DBC 树勾选或拖入信号")
                self._xy_bar.setVisible(False)
                self.apply_plot_settings(ps, defer_ui=True)
                self._sync_mode_buttons()
                self._sync_style_drawer()
                self._update_inline_notice()
                self.canvas.update()
                self._emit_plot_state()
                return

            if self._stage_stack.currentWidget() is self._empty_tab_picker:
                self._stage_stack.setCurrentWidget(self.scroll)

            pref_vis = ps.get("visible")
            if not isinstance(pref_vis, list):
                pref_vis = [k for k in keys if tab.pre_load_visible.get(k, True)]
                if not pref_vis:
                    pref_vis = keys[:WORKSPACE_DEFAULT_MAX_VISIBLE]
            sel_dict = view_tabs.selection_dict_from_keys(keys)
            self.sync_selected_keys_incremental(
                sel_dict, keys, preferred_visible=pref_vis, defer_ui=True,
            )
            self.apply_plot_settings(ps, defer_ui=True)
            # 恢复 Y 覆盖
            for k, lohi in (tab.y_overrides or {}).items():
                if isinstance(lohi, (list, tuple)) and len(lohi) == 2 and k in self.canvas._signal_meta:  # noqa: SLF001
                    self.canvas._y_override[k] = (float(lohi[0]), float(lohi[1]))  # noqa: SLF001
            # 恢复或联动时间视窗
            target_vp = linked_viewport if (link_time_axis and linked_viewport) else tab.viewport
            if target_vp and len(target_vp) == 2:
                f0, f1 = self.canvas._full  # noqa: SLF001
                t0 = max(f0, min(f1, float(target_vp[0])))
                t1 = max(f0, min(f1, float(target_vp[1])))
                if t1 > t0:
                    self.canvas._view = [t0, t1]  # noqa: SLF001
                    self.canvas._emit_viewport()  # noqa: SLF001
            self.canvas._invalidate_layout()  # noqa: SLF001
            self.canvas._update_min_height()  # noqa: SLF001
            self._xy_x_key = tab.xy_x_key
            self._xy_y_keys = list(tab.xy_y_keys or [])
            self._xy_align = tab.xy_align
            self._xy_style = tab.xy_style
            if self._computed_specs:
                self.materialize_computed_signals(defer_view=True)
            self.set_x_mode(tab.x_mode)
            if self._x_mode == "time":
                self.canvas.restore_or_request_view()
            self._sync_mode_buttons()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self._emit_plot_state()
        else:
            # 尚未打开会话：仅应用模式/配色/参考线/单位覆盖等视图配置
            self.apply_plot_settings(ps)
            self._xy_x_key = tab.xy_x_key
            self._xy_y_keys = list(tab.xy_y_keys or [])
            self._xy_align = tab.xy_align
            self._xy_style = tab.xy_style
            self._x_mode = "xy" if tab.x_mode == "xy" else "time"
            self._sync_xy_controls()

    def set_sidebar_open(self, is_open: bool) -> None:
        self.btn_sidebar.blockSignals(True)
        try:
            self.btn_sidebar.setChecked(bool(is_open))
        finally:
            self.btn_sidebar.blockSignals(False)

    def set_maximized(self, maximized: bool) -> None:
        """同步工具栏「最大化 / 还原画布」按钮状态与图标。"""
        self._maximized = bool(maximized)
        self.btn_maximize.blockSignals(True)
        try:
            self.btn_maximize.setChecked(self._maximized)
        finally:
            self.btn_maximize.blockSignals(False)
        self.btn_maximize.setIcon(
            ui_icons.icon("minimize" if self._maximized else "maximize", size=16)
        )
        self.btn_maximize.setToolTip(
            "还原两侧面板（快捷键 M）" if self._maximized
            else "最大化曲线画布：一键收起 / 还原两侧栏（快捷键 M）"
        )

    # --------------------------------------------------- 模式 / 时间口径 ----
    def _sync_mode_buttons(self) -> None:
        current = self.canvas.mode
        is_xy = self._x_mode == "xy"
        for mode_val, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            try:
                btn.setChecked((not is_xy) and mode_val == current)
            finally:
                btn.blockSignals(False)
        if hasattr(self, "_btn_xy_mode"):
            self._btn_xy_mode.blockSignals(True)
            try:
                self._btn_xy_mode.setChecked(is_xy)
            finally:
                self._btn_xy_mode.blockSignals(False)

    def apply_mode(self, mode: str) -> None:
        """纯布局切换模式（0 次 view() 取数）；若当前在 X-Y 模式则同步切回时间轴模式。"""
        self.canvas.set_mode(mode)
        if self._x_mode == "xy":
            self.set_x_mode("time")
        self._sync_mode_buttons()
        self._sync_signal_chips()
        self._update_inline_notice()
        self._emit_settings()

    def apply_time_format(self, value: str, *, emit: bool = True) -> None:
        value = str(value or "relative_s")
        if value == self._time_format:
            return
        if self._session is not None:
            self._last_time_format_ms = self.canvas.set_time_format(value)
            self._time_format = self.canvas.time_format
        else:
            self.canvas.set_time_format(value)
            self._time_format = value
            if callable(self._on_refetch):
                self._inline_notice.setText("正在按新时间口径重新取数…")
                self._inline_notice.setVisible(True)
                self._on_refetch(value)
        self.style_drawer.set_global_state(time_format=self._time_format)
        self.axis_view_panel.set_state(time_format=self._time_format)
        if emit:
            self.time_format_changed.emit(self._time_format)

    def mark_inputs_stale(self, message: str = "输入文件或 DBC 已变更，当前波形可能已过期") -> None:
        if self._error_code is not None or not self.has_data():
            return
        self._stale_label.setText(f"⚠ {message}")
        self._stale_bar.setVisible(True)

    def clear_stale_notice(self) -> None:
        self._stale_bar.setVisible(False)

    # --------------------------------------------------- 后台信号加载 ----
    def _deactivate_keys(self, keys: list[str]) -> None:
        if self._session is None or not keys:
            return
        remove_set = {str(k) for k in keys}
        in_flight = (
            set(self._add_worker._keys)  # noqa: SLF001
            if (self._add_worker is not None and self._add_worker.isRunning())
            else set()
        )
        loading_changed = False
        if self._pending_keys:
            removed_pending = [k for k in self._pending_keys if k in remove_set]
            if removed_pending:
                self._pending_keys = [k for k in self._pending_keys if k not in remove_set]
                for k in removed_pending:
                    if k not in in_flight:
                        self._loading_keys.discard(k)
                loading_changed = True
        for k in remove_set:
            if k in self._loading_keys:
                self._cancelled_loading_keys.add(k)
        active = set(self.canvas.active_keys())
        to_remove = [k for k in keys if k in active]
        if to_remove:
            try:
                self._session.remove_signals(to_remove)
            except Exception:  # noqa: BLE001
                pass
            remaining = [k for k in self.canvas.active_keys() if k not in set(to_remove)]
            self.canvas.set_active_keys(remaining)
        if loading_changed:
            self._update_inline_notice()

    def _activate_keys(self, keys: list[str]) -> None:
        if self._session is None:
            return
        for key in keys:
            self._cancelled_loading_keys.discard(str(key))
        active = set(self.canvas.active_keys())
        wanted = [key for key in keys if key not in active and key not in self._loading_keys]
        if not wanted:
            return
        self._loading_keys.update(wanted)
        self._pending_keys.extend(wanted)
        self._update_inline_notice()
        self._start_add_worker()

    def _start_add_worker(self) -> None:
        if self._add_worker is not None and self._add_worker.isRunning():
            return
        if not self._pending_keys or self._session is None:
            return
        keys = list(dict.fromkeys(self._pending_keys))
        self._pending_keys.clear()
        gen = self._session_gen
        worker = AddSignalsWorker(self._session, keys, self)
        self._add_worker = worker
        worker.done.connect(
            lambda payload, g=gen, w=worker: self._on_add_done(payload, gen=g, worker=w)
        )
        worker.failed.connect(
            lambda message, g=gen, w=worker: self._on_add_failed(message, gen=g, worker=w)
        )
        worker.finished.connect(
            lambda g=gen, w=worker: self._on_add_finished(gen=g, worker=w)
        )
        worker.start()
        self._update_inline_notice()

    def _on_add_done(self, payload: dict, *, gen: int | None = None,
                     worker: AddSignalsWorker | None = None) -> None:
        del worker
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        keys = [str(key) for key in (payload.get("keys") or [])]
        for key in keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        kept = [k for k in keys if self.canvas._visible.get(k, False)]  # noqa: SLF001
        stale = [k for k in keys if not self.canvas._visible.get(k, False)]  # noqa: SLF001
        if stale and self._session is not None:
            try:
                self._session.remove_signals(stale)
            except Exception:  # noqa: BLE001
                pass
        if kept:
            self.canvas.set_active_keys(self.canvas.active_keys() + kept)
        stats_rows = payload.get("stats") or []
        self.canvas.set_stats(stats_rows)
        pending_now = {str(r.get("key")) for r in stats_rows if r.get("pending") and r.get("key")}
        for k in kept:
            if k in pending_now:
                self._uncached_keys.add(k)
                self._prefetch_pending_refresh = True
            else:
                self._uncached_keys.discard(k)
                self._warm_pyramid_keys.add(k)
        info = payload.get("info") or {}
        if info:
            self._info = dict(info)
            self._cache_bytes = int(info.get("cache_bytes") or self._cache_bytes)
            self._cache_hit = bool(info.get("cache_hit", self._cache_hit))
            if info.get("prefetch_busy"):
                self._prefetch_pending_refresh = True
            for item in (info.get("signals") or []):
                key = str(item.get("key"))
                if key in self.canvas._signal_meta:  # noqa: SLF001
                    self.canvas._signal_meta[key] = dict(item)  # noqa: SLF001
        if kept:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_plot_state()
        if self._pending_keys:
            self._start_add_worker()

    def _on_add_failed(self, message: str, *, gen: int | None = None,
                       worker: AddSignalsWorker | None = None) -> None:
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        failed_keys = (
            [str(k) for k in worker._keys]  # noqa: SLF001
            if worker is not None
            else list(self._loading_keys)
        )
        for key in failed_keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        self._inline_notice.setText(f"加载新信号失败：{message}")
        self._inline_notice.setVisible(True)
        print(f"[preview] 加载新信号失败：{message}", file=sys.stderr)

    def _on_add_finished(self, *, gen: int | None = None,
                         worker: AddSignalsWorker | None = None) -> None:
        worker_ref = worker if worker is not None else self._add_worker
        if self._add_worker is worker_ref:
            self._add_worker = None
        if worker_ref is not None:
            try:
                worker_ref.deleteLater()
            except RuntimeError:
                pass
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        if self._pending_keys:
            self._start_add_worker()
        else:
            self._update_inline_notice()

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
        except Exception:  # noqa: BLE001
            self._prefetch_timer.stop()
            return
        busy = bool(status.get("busy"))
        done = int(status.get("done") or 0)
        total = int(status.get("total") or 0)
        bytes_done = int(status.get("bytes_done") or 0)
        bytes_total = int(status.get("bytes_total") or 0)
        msg = str(status.get("message") or "").strip()
        if busy:
            self._prefetch_seen_busy = True
            self._prefetch_pending_refresh = True
            self._prefetch_idle_ticks = 0
            if bytes_total > 0:
                pct = min(99, int(round(100.0 * bytes_done / bytes_total)))
                self._inline_notice.setText(
                    f"后台补采缺失报文… {pct}%（{_fmt_byte_size(bytes_done)}/{_fmt_byte_size(bytes_total)}）"
                    f"· 已完成通道可先行查看"
                )
            elif msg:
                self._inline_notice.setText(f"后台补采缺失报文：{msg}（{done}/{total}）")
            else:
                self._inline_notice.setText(f"后台补采缺失报文… {done}/{total}")
            self._inline_notice.setVisible(True)
            return
        if self._add_worker is not None and self._add_worker.isRunning():
            self._prefetch_idle_ticks = 0
            return
        self._prefetch_idle_ticks += 1
        if self._prefetch_idle_ticks >= 2:
            self._prefetch_timer.stop()
            self._loading_keys.clear()
            need_refresh = bool(self._prefetch_seen_busy or self._prefetch_pending_refresh)
            self._prefetch_seen_busy = False
            self._prefetch_pending_refresh = False
            if need_refresh:
                self._refresh_after_prefetch()
            self._update_inline_notice()

    def _refresh_after_prefetch(self) -> None:
        if self._session is None:
            return
        active_keys = self.canvas.active_keys() or self.canvas.visible_keys()
        try:
            if hasattr(self._session, "info_for_keys"):
                info = self._session.info_for_keys(active_keys)
            else:
                info = self._session.info()
            stats = self._session.stats(active_keys)
        except Exception:  # noqa: BLE001
            return
        self._info = dict(info)
        self._cache_bytes = int(info.get("cache_bytes") or 0)
        self._cache_hit = bool(info.get("cache_hit"))
        self.canvas.set_stats(stats)
        pending_still = {str(r.get("key")) for r in stats if r.get("pending") and r.get("key")}
        self._uncached_keys = pending_still
        for item in (info.get("signals") or []):
            key = str(item.get("key"))
            if key in self.canvas._signal_meta:  # noqa: SLF001
                self.canvas._signal_meta[key] = dict(item)  # noqa: SLF001
        self.canvas.refresh_view()
        self._sync_style_drawer()
        self._emit_plot_state()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)

    def _update_inline_notice(self) -> None:
        pending = len(self._loading_keys)
        if self._add_worker is not None and self._add_worker.isRunning():
            batch_keys = set(self._add_worker._keys)  # noqa: SLF001
            total = len(batch_keys)
            batch_pending = len(batch_keys & self._loading_keys)
            done = max(0, total - batch_pending)
            queued = max(0, pending - batch_pending)
            extra = f"（队列 +{queued}）" if queued else ""
            self._inline_notice.setText(f"正在加载新信号… {done}/{total}{extra}")
            self._inline_notice.setVisible(True)
            return
        if pending:
            self._inline_notice.setText(f"正在加载新信号… 0/{pending}")
            self._inline_notice.setVisible(True)
            return
        if self.canvas.mode == "single_axis" and self.canvas.mixed_units():
            self._inline_notice.setText("⚠ 当前单轴模式包含不同量纲信号")
            self._inline_notice.setVisible(True)
            return
        if self.canvas.normalized_keys():
            self._inline_notice.setText("⚠ 超出 4 个量纲，其余信号已归一化到 0–100%")
            self._inline_notice.setVisible(True)
            return
        self._inline_notice.setVisible(False)

    def _on_raise_budget(self) -> None:
        suggested = max(self._cache_budget_mb * 2, self._cache_budget_mb + 64)
        value, accepted = QInputDialog.getInt(
            self, "提高缓存上限", "设置新的缓存上限（MiB，32–8192）：",
            int(min(8192, suggested)), 32, 8192, 16)
        if accepted:
            self._cache_budget_mb = int(value)
            self.budget_retry_requested.emit(int(value))

    # --------------------------------------------------- 导出 & 预设 ----
    def export_view_png(self, target: str | None = None) -> None:
        if not target:
            target, _flt = QFileDialog.getSaveFileName(
                self, "保存波形截图 PNG", "waveform_view.png", "PNG 图片 (*.png)")
        if not target:
            return
        if not target.lower().endswith(".png"):
            target += ".png"
        headless = QApplication.platformName() == "offscreen"
        dlg = ExportProgressDialog("导出波形截图 (PNG)", parent=self)
        if not headless:
            dlg.show()
        dlg.set_progress(35, "正在渲染画布截图…", target)
        QApplication.processEvents()
        active_widget = self.xy_canvas if self._x_mode == "xy" else self.canvas
        pm = active_widget.grab()
        dlg.set_progress(75, "正在写入 PNG 文件…", target)
        QApplication.processEvents()
        ok = pm.save(target, "PNG")
        if ok:
            dlg.mark_done(target, f"波形截图已保存（{pm.width()}×{pm.height()} px）")
        else:
            dlg.mark_failed("写入 PNG 文件失败，请检查目录权限")
        if headless:
            dlg.close()

    def export_window_csv(self, target: str | None = None) -> None:
        if self._x_mode == "xy":
            xy_series = self.xy_canvas.series_data()
            if not xy_series:
                return
            if not target:
                target, _flt = QFileDialog.getSaveFileName(
                    self, "导出当前 X-Y 数据 CSV", "waveform_xy.csv", "CSV 表格 (*.csv)")
            if not target:
                return
            if not target.lower().endswith(".csv"):
                target += ".csv"
            tf = self._time_format
            raw_min = self.canvas._raw_min  # noqa: SLF001
            t_min_str = self.canvas._t_min_str  # noqa: SLF001
            headless = QApplication.platformName() == "offscreen"
            dlg = ExportProgressDialog("导出 X-Y 数据 (CSV)", parent=self)
            if not headless:
                dlg.show()
            total_rows = sum(len(s.get("x") or []) for s in xy_series)
            dlg.set_progress(10, f"正在导出 X-Y CSV（共 {total_rows:,} 点）…", target)
            QApplication.processEvents()
            try:
                with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.writer(fh)
                    x_col = str(self._xy_x_key or "x")
                    writer.writerow([_csv_timestamp_header(tf, t_min_str), "y_signal", x_col, "y_value"])
                    written = 0
                    for s in xy_series:
                        yk = str(s.get("key") or "")
                        xs = s.get("x") or []
                        ys = s.get("y") or []
                        ts = s.get("t") or []
                        for i in range(min(len(xs), len(ys))):
                            tv = ts[i] if i < len(ts) else 0.0
                            writer.writerow([_format_csv_timestamp(tv, tf, raw_min, t_min_str), yk, xs[i], ys[i]])
                            written += 1
                dlg.mark_done(target, f"X-Y CSV 导出完成（{written:,} 点）")
            except OSError as exc:
                dlg.mark_failed(str(exc))
            if headless:
                dlg.close()
            return
        vis_keys = self.canvas.visible_keys()
        if not vis_keys:
            return
        if not target:
            target, _flt = QFileDialog.getSaveFileName(
                self, "导出当前时间窗口 CSV", "waveform_window.csv", "CSV 表格 (*.csv)")
        if not target:
            return
        if not target.lower().endswith(".csv"):
            target += ".csv"
        caches = [(k, self.canvas.cache_for(k)) for k in vis_keys]
        caches = [(k, c) for k, c in caches if c is not None and c.times]
        if not caches:
            return
        base_times = caches[0][1].times
        total_rows = len(base_times)
        tf = self._time_format
        raw_min = self.canvas._raw_min  # noqa: SLF001
        t_min_str = self.canvas._t_min_str  # noqa: SLF001
        headers = [_csv_timestamp_header(tf, t_min_str)]
        for k, _c in caches:
            headers.extend([f"{k}_min", f"{k}_max", f"{k}_mean"])
        headless = QApplication.platformName() == "offscreen"
        dlg = ExportProgressDialog("导出当前时间窗口 (CSV)", parent=self)
        if not headless:
            dlg.show()
        dlg.set_progress(5, f"正在导出 CSV（共 {total_rows:,} 行）…", target)
        QApplication.processEvents()
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                step = max(200, total_rows // 20)
                for idx, t in enumerate(base_times):
                    if idx % step == 0:
                        if dlg.is_cancelled():
                            fh.close()
                            try:
                                os.remove(target)
                            except OSError:
                                pass
                            dlg.mark_failed("用户已取消导出")
                            if headless:
                                dlg.close()
                            return
                        pct = int(5 + 92 * (idx / max(1, total_rows)))
                        dlg.set_progress(pct, f"正在写入 CSV（{idx:,}/{total_rows:,} 行）…")
                        QApplication.processEvents()
                    t_out = _format_csv_timestamp(t, tf, raw_min, t_min_str)
                    row: list = [t_out]
                    for _k, c in caches:
                        dec_k = self.canvas.effective_decimals(_k)
                        for arr in (c.mins, c.maxs, c.means):
                            v = arr[idx] if idx < len(arr) else ""
                            if dec_k is not None and isinstance(v, (int, float)) and _finite(v):
                                row.append(f"{float(v):.{dec_k}f}")
                            else:
                                row.append(v)
                    writer.writerow(row)
            tf_label = dict((v, lbl) for lbl, v in TIME_FORMAT_CHOICES).get(tf, tf)
            dlg.mark_done(target, f"CSV 导出完成（{total_rows:,} 行 · 时间口径：{tf_label}）")
        except OSError as exc:
            dlg.mark_failed(str(exc))
        if headless:
            dlg.close()

    # ------------------------------------------------- 计算信号 (Rust 原始样本) ----
    def computed_specs(self) -> list[computed_expr.ComputedSignalSpec]:
        return list(self._computed_specs.values())

    def computed_spec(self, key: str) -> computed_expr.ComputedSignalSpec | None:
        return self._computed_specs.get(str(key or ""))

    def computed_error(self, key: str) -> str:
        return self._computed_errors.get(str(key or ""), "")

    def computed_dependency_keys(self, *, catalog_keys: list[str] | None = None) -> list[str]:
        """收集全部已注册计算信号引用的原始输入信号 key（确保建帧缓存时全部落盘）。"""
        deps: list[str] = []
        seen: set[str] = set()
        for spec in self._computed_specs.values():
            try:
                _js, refs, _miss = computed_expr.build_rust_spec_json(spec, catalog_keys=catalog_keys)
            except computed_expr.ExprCompileError:
                refs = list(spec.vars.values())
            for r in refs:
                if r and not r.startswith("calc/") and r not in seen:
                    seen.add(r)
                    deps.append(r)
        return deps

    def register_computed_signal(
        self,
        spec: computed_expr.ComputedSignalSpec,
        *,
        catalog_keys: list[str] | None = None,
        emit_change: bool = True,
        defer_view: bool = False,
    ) -> tuple[bool, str]:
        """注册或更新计算信号；若已有活跃 PlotSession 则立刻在 Rust 侧求值并绘出曲线。"""
        self._computed_specs[spec.key] = spec
        self._computed_errors.pop(spec.key, None)
        if self._session is None or not hasattr(self._session, "add_computed_signal"):
            if emit_change:
                self._emit_settings()
            return True, ""

        cat_keys = list(catalog_keys or [])
        if not cat_keys:
            cat_keys = [
                str(s.get("key") or "")
                for s in (self._info.get("signals") or [])
                if s.get("key")
            ]
        for k in self._computed_specs:
            if k not in cat_keys:
                cat_keys.append(k)
        try:
            spec_json, _refs, missing = computed_expr.build_rust_spec_json(
                spec, catalog_keys=cat_keys
            )
            if missing:
                reason = f"缺少输入信号：{', '.join(missing)}"
                self._computed_errors[spec.key] = reason
                if emit_change:
                    self._emit_settings()
                return False, reason
            already_same = self._materialized_computed_json.get(spec.key) == spec_json
            if already_same:
                self._session.add_signals([spec.key])
                res = self.canvas._stats.get(spec.key) or {}  # noqa: SLF001
            else:
                res = self._session.add_computed_signal(spec_json)
                self._materialized_computed_json[spec.key] = spec_json
                self.canvas._tab_cache_store.pop(spec.key, None)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
            self._computed_errors[spec.key] = reason
            if emit_change:
                self._emit_settings()
            return False, reason

        self._computed_errors.pop(spec.key, None)
        self._warm_pyramid_keys.add(spec.key)
        self.canvas._signal_meta[spec.key] = {  # noqa: SLF001
            "key": spec.key,
            "channel": 0,
            "message": "计算信号",
            "signal": spec.name,
            "unit": spec.unit,
            "cached": True,
            "computed": True,
            "expr": spec.expr,
        }
        if not already_same or spec.key not in self.canvas._stats:  # noqa: SLF001
            self.canvas._stats[spec.key] = {  # noqa: SLF001
                "key": spec.key,
                "count": int(res.get("count") or 0),
                "vmin": res.get("vmin"),
                "vmax": res.get("vmax"),
                "mean": res.get("mean"),
                "first": res.get("first"),
                "last": res.get("last"),
            }
        if spec.key not in self.canvas._keys:  # noqa: SLF001
            self.canvas._keys.append(spec.key)  # noqa: SLF001
        if spec.key not in self.canvas._styles:  # noqa: SLF001
            col, pen = series_color_and_pen(len(self.canvas._styles), self._palette_id)  # noqa: SLF001
            self.canvas._styles[spec.key] = SeriesStyle(col, pen_style=pen)  # noqa: SLF001
        self.canvas._visible[spec.key] = True  # noqa: SLF001
        self.canvas._active_keys.add(spec.key)  # noqa: SLF001
        if not already_same:
            self.canvas._cache.pop(spec.key, None)  # noqa: SLF001
        self.canvas._geometry.pop(spec.key, None)  # noqa: SLF001
        if defer_view:
            return True, ""
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        self.canvas.request_view(coarse=False)
        self._sync_style_drawer()
        self._update_inline_notice()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)
        if emit_change:
            self._emit_plot_state()
            self._emit_settings()
        return True, ""

    def remove_computed_signal(self, key: str) -> bool:
        existed = self._computed_specs.pop(str(key or ""), None) is not None
        self._computed_errors.pop(str(key or ""), None)
        self._materialized_computed_json.pop(str(key or ""), None)
        self._warm_pyramid_keys.discard(str(key or ""))
        self.canvas._tab_cache_store.pop(str(key or ""), None)  # noqa: SLF001
        if self._session is not None and hasattr(self._session, "remove_computed_signal"):
            try:
                self._session.remove_computed_signal(str(key))
            except Exception:  # noqa: BLE001
                pass
        if key in self.canvas._keys:  # noqa: SLF001
            self.canvas._keys = [k for k in self.canvas._keys if k != key]  # noqa: SLF001
        self.canvas._visible.pop(key, None)  # noqa: SLF001
        self.canvas._active_keys.discard(key)  # noqa: SLF001
        self.canvas._signal_meta.pop(key, None)  # noqa: SLF001
        self.canvas._stats.pop(key, None)  # noqa: SLF001
        self.canvas._cache.pop(key, None)  # noqa: SLF001
        self.canvas._geometry.pop(key, None)  # noqa: SLF001
        self.canvas._y_override.pop(key, None)  # noqa: SLF001
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        self.canvas.update()
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_plot_state()
        self._emit_settings()
        return existed

    def materialize_computed_signals(
        self,
        *,
        catalog_keys: list[str] | None = None,
        defer_view: bool = False,
    ) -> None:
        """在会话建立或切换标签页后，将全部已定义的计算信号物化到 Rust 会话中（相同公式自动复用）。"""
        if not self._computed_specs or self._session is None:
            return
        for spec in list(self._computed_specs.values()):
            self.register_computed_signal(
                spec, catalog_keys=catalog_keys, emit_change=False, defer_view=defer_view,
            )

    def plot_settings(self) -> dict:
        styles: dict[str, dict] = {}
        for key, style in self.canvas._styles.items():  # noqa: SLF001
            entry: dict = {"color": style.color, "line": style.line_style}
            if getattr(style, "pen_style", "solid") != "solid":
                entry["pen"] = style.pen_style
            if getattr(style, "custom_color", False):
                entry["custom"] = True
            styles[key] = entry
        line_widths = {key: round(float(style.line_width), 2)
                       for key, style in self.canvas._styles.items()  # noqa: SLF001
                       if abs(float(style.line_width) - 1.5) > 1e-3}
        result = {
            "mode": self.canvas.mode,
            "palette_id": self.canvas.palette_id(),
            "styles": styles,
            "visible": self.canvas.visible_keys(),
            "order": self.canvas.keys(),
            "show_units": bool(self._show_units),
        }
        if line_widths:
            result["line_widths"] = line_widths
        ref_lines = [ln.to_dict() for ln in self.canvas.reference_lines()]
        if ref_lines:
            result["reference_lines"] = ref_lines
        axis_groups = self.canvas.axis_groups()
        if axis_groups:
            result["axis_groups"] = axis_groups
        outlier_filters = {
            k: {fk: fv for fk, fv in flt.items() if fk in ("mode", "min", "max", "threshold")}
            for k, flt in self.canvas.outlier_filters().items()
        }
        if outlier_filters:
            result["outlier_filters"] = outlier_filters
        unit_ov = self.canvas.unit_overrides()
        if unit_ov:
            result["unit_overrides"] = unit_ov
        dec_ov = self.canvas.decimals_overrides()
        if dec_ov:
            result["decimals_overrides"] = dec_ov
        if self._computed_specs:
            result["computed_signals"] = [s.to_dict() for s in self._computed_specs.values()]
        return result

    def apply_plot_settings(self, settings: dict | None, *, defer_ui: bool = False) -> None:
        if not isinstance(settings, dict):
            return
        pal_id = settings.get("palette_id")
        if isinstance(pal_id, str) and pal_id.strip():
            new_pid = color_palettes.get_palette(pal_id).id
            if new_pid != self._palette_id:
                self._palette_id = new_pid
                self.canvas._palette_id = self._palette_id  # noqa: SLF001
                self.axis_view_panel.set_palette_id(self._palette_id)
                self.style_drawer.set_palette_id(self._palette_id)
                self.curve_popover.style_panel.set_palette_id(self._palette_id)
                self.selected_panel.set_palette_id(self._palette_id)
        mode = settings.get("mode")
        if mode in {value for _label, value in DISPLAY_MODES} and str(mode) != self.canvas.mode:
            self.canvas.set_mode(str(mode))
        if "show_units" in settings:
            new_su = bool(settings.get("show_units", True))
            if new_su != self._show_units:
                self._show_units = new_su
                self.selected_panel.set_show_units(self._show_units, emit=False)
                self.axis_view_panel.set_state(show_units=self._show_units)
        if "reference_lines" in settings and isinstance(settings.get("reference_lines"), list):
            parsed = [ReferenceLine.from_dict(r) for r in settings["reference_lines"]]
            valid_refs = [ln for ln in parsed if ln is not None]
            if defer_ui:
                self.canvas._ref_lines = valid_refs  # noqa: SLF001
            else:
                self.canvas.set_reference_lines(valid_refs)
        if "axis_groups" in settings and isinstance(settings.get("axis_groups"), dict):
            if defer_ui:
                self.canvas._axis_groups = {  # noqa: SLF001
                    str(g): [str(m) for m in ms if m]
                    for g, ms in settings["axis_groups"].items()
                    if g and isinstance(ms, list)
                }
            else:
                self.canvas.set_axis_groups(settings["axis_groups"])
        if "outlier_filters" in settings and isinstance(settings.get("outlier_filters"), dict):
            for k, spec in settings["outlier_filters"].items():
                if k in self.canvas._signal_meta and isinstance(spec, dict):  # noqa: SLF001
                    if self.canvas.outlier_filter(str(k)) != spec:
                        self.canvas.set_signal_outlier_filter(str(k), spec)
        if "unit_overrides" in settings and isinstance(settings.get("unit_overrides"), dict):
            if defer_ui:
                self.canvas._unit_overrides = {  # noqa: SLF001
                    str(k): str(v).strip()
                    for k, v in settings["unit_overrides"].items()
                    if isinstance(k, str) and k and v is not None
                }
            else:
                self.canvas.set_unit_overrides(settings["unit_overrides"])
        if "decimals_overrides" in settings and isinstance(settings.get("decimals_overrides"), dict):
            if defer_ui:
                self.canvas._decimals_overrides = {  # noqa: SLF001
                    str(k): int(v)
                    for k, v in settings["decimals_overrides"].items()
                    if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= int(v) <= 6
                }
            else:
                self.canvas.set_decimals_overrides(settings["decimals_overrides"])
        if "computed_signals" in settings and isinstance(settings.get("computed_signals"), list):
            self._computed_specs.clear()
            self._computed_errors.clear()
            for raw_cs in settings["computed_signals"]:
                parsed_cs = computed_expr.ComputedSignalSpec.from_dict(raw_cs)
                if parsed_cs is not None:
                    self._computed_specs[parsed_cs.key] = parsed_cs
            if not defer_ui and self._session is not None:
                self.materialize_computed_signals()
        self.canvas._apply_settings_to_style(settings)  # noqa: SLF001
        if defer_ui:
            return
        self._sync_mode_buttons()
        self._sync_style_drawer()
        self._update_inline_notice()
        if self.has_data():
            self._activate_keys(self.canvas.visible_keys())
        self.canvas.update()
        self._emit_plot_state()

    def _emit_plot_state(self) -> None:
        try:
            self._sync_signal_chips()
            self.plot_state_changed.emit(self.visible_keys(), self.colors_by_key())
        except RuntimeError:
            return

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
        except Exception:  # noqa: BLE001
            pass

    def set_preview_ready_state(
        self,
        blf_count: int,
        selected_count: int,
        *,
        kernel_ready: bool = True,
        busy: bool = False,
        loading_preview: bool = False,
    ) -> None:
        """同步工具栏「开始预览」按钮、取消按钮与空态引导文案。"""
        can_start = bool(kernel_ready and blf_count > 0 and selected_count > 0 and not busy)
        has_data = self.has_data()
        label = i18n.tr("刷新预览" if has_data else "开始预览")
        if hasattr(self.btn_start_preview, "set_idle"):
            if not loading_preview:
                self.btn_start_preview.set_idle(label)
        else:
            if not loading_preview:
                self.btn_start_preview.setText(label)
        self.btn_start_preview.setEnabled(loading_preview or can_start)
        self.btn_cancel_preview.setVisible(loading_preview)
        self.btn_cancel_preview.setEnabled(loading_preview)

        if not kernel_ready:
            tip = "Rust 内核未就绪"
        elif loading_preview:
            tip = "正在加载 BLF 预览数据…"
        elif blf_count <= 0:
            tip = "请先在左侧添加至少一个 .blf 文件"
        elif selected_count <= 0:
            tip = "请在左侧 DBC 信号栏勾选、双击或拖拽至少一个信号"
        else:
            tip = f"加载 {blf_count} 个 BLF 中已选的 {selected_count} 个信号波形"
        self.btn_start_preview.setToolTip(tip)

        # 同步空态引导区
        self.btn_empty_start.setEnabled(can_start)
        if loading_preview:
            self._empty_text.setText("正在加载预览数据，请稍候…")
            self._empty_sub.setText("可随时点击上方 × 按钮中止加载")
            self.btn_empty_start.setText("正在加载…")
        elif blf_count <= 0:
            self._empty_text.setText("请先在左侧「BLF 文件」栏添加 .blf 日志文件")
            self._empty_sub.setText("支持直接将 .blf 文件或文件夹拖入窗口，再为对应通道绑定 DBC")
            self.btn_empty_start.setText("开始预览")
        elif selected_count <= 0:
            self._empty_text.setText(f"已添加 {blf_count} 个 BLF，请选择需要查看的信号")
            self._empty_sub.setText("在左侧 DBC 信号栏勾选、双击或拖拽信号至「已选信号」栏 / 此画布")
            self.btn_empty_start.setText("开始预览")
        else:
            self._empty_text.setText(
                f"已就绪：{blf_count} 个 BLF · 已选 {selected_count} 个信号"
            )
            self._empty_sub.setText(
                "点击下方「开始预览」按需加载波形（支持在右侧「图例 · 已选信号」栏查看 Y 值、改色与按需调样式）"
            )
            self.btn_empty_start.setText(f"开始预览（{selected_count} 个信号）")

        self.btn_empty_start.setText(i18n.tr(self.btn_empty_start.text()))
        self._empty_text.setText(i18n.tr(self._empty_text.text()))
        self._empty_sub.setText(i18n.tr(self._empty_sub.text()))

    def apply_language(self) -> None:
        """按当前语言实时刷新工作区所有控件文案、画布文字与悬浮条定位。"""
        i18n.translate_widget_tree(self)
        if hasattr(self, "view_popover"):
            i18n.translate_widget_tree(self.view_popover)
        if hasattr(self, "curve_popover"):
            i18n.translate_widget_tree(self.curve_popover)
        self.tab_strip.tab_bar.updateGeometry()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        self.xy_canvas.update()
        self._position_floating_overlays()

    def set_preview_loading_progress(self, fraction: float, text: str = "") -> None:
        if hasattr(self.btn_start_preview, "set_progress"):
            self.btn_start_preview.set_progress(fraction, text)
        elif text:
            self.btn_start_preview.setText(text)
        self.btn_cancel_preview.setVisible(True)
        self.btn_cancel_preview.setEnabled(True)

    # --------------------------------------------------- 拖入信号至画布 ----
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            keys = _SelectedSignalList._decode_signal_mime(event.mimeData())  # noqa: SLF001
            if keys:
                self.signals_dropped.emit(keys)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    # --------------------------------------------------- 主题刷新 ----
    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.canvas.remap_palette_for_theme()

        # 刷新图标（统一放大至 15–16px，纯图标按钮零横向 padding 避免被挤扁）
        self.btn_sidebar.setIcon(ui_icons.icon("panel-left", size=16))
        self.btn_cancel_preview.setIcon(ui_icons.icon("x", size=15, color=pal.error))
        if hasattr(self.btn_start_preview, "apply_theme"):
            self.btn_start_preview.apply_theme()
        self.btn_fit_all.setIcon(ui_icons.icon("fit-all", size=15))
        self.btn_fit_x.setIcon(ui_icons.icon("fit-x", size=15))
        self.btn_fit_y.setIcon(ui_icons.icon("fit-y", size=15))
        self.btn_undo.setIcon(ui_icons.icon("undo", size=16))
        self.btn_redo.setIcon(ui_icons.icon("redo", size=16))
        self.btn_single_cursor.setIcon(ui_icons.icon("cursor-line", size=15))
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=15))
        self.btn_style.setIcon(ui_icons.icon("sliders-h", size=15))
        self.btn_export.setIcon(ui_icons.icon("export-up", size=14))
        self.btn_legend.setIcon(ui_icons.icon("panel-right", size=16))
        self.btn_maximize.setIcon(
            ui_icons.icon("minimize" if self._maximized else "maximize", size=15)
        )
        if hasattr(self, "btn_hud_hidden_sigs"):
            self.btn_hud_hidden_sigs.setIcon(ui_icons.icon("eye-off", size=13))
        self._act_png.setIcon(ui_icons.icon("image", size=14))
        self._act_csv.setIcon(ui_icons.icon("table", size=14))
        self._act_html.setIcon(ui_icons.icon("file-chart", size=14))
        self._empty_icon.setPixmap(ui_icons.icon("waveform", size=38, color=pal.icon_empty).pixmap(38, 38))

        is_dark = pal.mode == theme_tokens.DARK_MODE
        hud_bg = "rgba(28, 28, 26, 245)" if is_dark else "rgba(255, 255, 255, 244)"
        hud_bd = "#3C3A36" if is_dark else "#D4D0C7"
        seg_bg = "#131312" if is_dark else "#EFECE5"
        on_bg = "#2D211B" if is_dark else "#F8EAE5"
        on_fg = "#E89A7B" if is_dark else "#A63F22"
        on_bd = "#633F30" if is_dark else "#E7C4B8"
        view_chk_bg = "#ECEAE4" if is_dark else "#1C1B19"
        view_chk_fg = "#181816" if is_dark else "#FCFBF9"
        shadow_col = QColor(0, 0, 0, 120) if is_dark else QColor(28, 27, 25, 26)
        for ov in (getattr(self, "floating_hud", None),
                   getattr(self, "floating_quick_pill", None),
                   getattr(self, "cursor_float_strip", None)):
            if ov is not None and isinstance(ov.graphicsEffect(), QGraphicsDropShadowEffect):
                ov.graphicsEffect().setColor(shadow_col)

        self.setStyleSheet(
            f"QWidget#previewWorkspace {{ background: {pal.plot_bg}; }}"
            f"QFrame#plotLocalBar {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QFrame#plotBarDivider {{ background: {pal.border}; border: none; }}"
            f"QFrame#floatingHudBar, QFrame#floatingQuickPill {{ background: {hud_bg}; "
            f"border: 1px solid {hud_bd}; border-radius: 10px; }}"
            f"QFrame#cursorFloatStrip {{ background: {hud_bg}; border: 1px solid {hud_bd}; "
            f"border-radius: 8px; }}"
            f"QFrame#signalChipStrip {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QFrame#signalChipCard {{ background: {pal.surface}; border: 1px solid {pal.border}; "
            f"border-radius: 7px; }}"
            f"QFrame#signalChipCard[selected=\"true\"] {{ border: 1.5px solid {pal.text_primary}; }}"
            f"QToolButton#signalChipAddBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px dashed {pal.border_hover}; border-radius: 7px; padding: 0px 9px; font-size: 11.5px; }}"
            f"QToolButton#signalChipAddBtn:hover {{ background: {pal.surface}; color: {pal.text_primary}; "
            f"border-color: {pal.text_primary}; }}"
            f"QToolButton#hudQuickBtn {{ background: transparent; color: {pal.text_primary}; "
            f"border: 1px solid transparent; border-radius: 6px; padding: 0px 8px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#hudQuickBtn:hover {{ background: {pal.hover}; }}"
            f"QToolButton#plotIconBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px solid transparent; border-radius: 6px; padding: 0px; }}"
            f"QToolButton#plotIconBtn:hover {{ background: {pal.hover}; color: {pal.text_primary}; }}"
            f"QToolButton#plotIconBtn:pressed {{ background: {pal.row_selected}; }}"
            f"QToolButton#plotIconBtn:checked {{ background: {pal.accent_soft_bg}; color: {pal.accent_soft_text}; "
            f"border-color: {pal.accent_soft_border}; }}"
            f"QToolButton#plotIconBtn:disabled {{ color: {pal.icon_disabled}; }}"
            f"QToolButton#plotToolBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px solid transparent; border-radius: 6px; padding: 0px 8px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#plotToolBtn:hover {{ background: {pal.hover}; color: {pal.text_primary}; }}"
            f"QToolButton#plotToolBtn:pressed {{ background: {pal.row_selected}; }}"
            f"QToolButton#plotToolBtn:checked {{ background: {pal.accent_soft_bg}; color: {pal.accent_soft_text}; "
            f"border-color: {pal.accent_soft_border}; }}"
            f"QToolButton#plotToolBtn:disabled {{ color: {pal.icon_disabled}; }}"
            f"QToolButton#plotToolBtn::menu-indicator {{ image: none; width: 0px; }}"
            f"QToolButton#plotToolBtn::menu-button {{ border: none; background: transparent; "
            f"width: 14px; border-top-right-radius: 6px; border-bottom-right-radius: 6px; }}"
            f"QToolButton#plotToolBtn::menu-button:hover {{ background: {pal.hover}; }}"
            f"QFrame#plotModeSegment {{ background: {seg_bg}; border: none; border-radius: 7px; }}"
            f"QToolButton#plotModeBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: none; border-radius: 5px; padding: 0px 9px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#plotModeBtn:hover {{ color: {pal.text_primary}; }}"
            f"QToolButton#plotModeBtn:checked {{ background: {pal.surface}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.border}; font-weight: 600; }}"
            f"QToolButton#plotToggleChip {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px solid transparent; border-radius: 6px; padding: 0px 9px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#plotToggleChip:hover {{ background: {pal.hover}; color: {pal.text_primary}; }}"
            f"QToolButton#plotToggleChip:checked {{ background: {on_bg}; "
            f"color: {on_fg}; border-color: {on_bd}; font-weight: 600; }}"
            f"QToolButton#hudViewBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px solid transparent; border-radius: 6px; padding: 0px 9px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#hudViewBtn:hover {{ background: {pal.hover}; color: {pal.text_primary}; }}"
            f"QToolButton#hudViewBtn:checked {{ background: {view_chk_bg}; color: {view_chk_fg}; "
            f"border-color: {view_chk_bg}; font-weight: 600; }}"
            f"QFrame#plotStaleBar {{ background: {pal.accent_soft_bg}; "
            f"border-bottom: 1px solid {pal.accent_soft_border}; }}"
            f"QLabel#plotStaleText {{ color: {pal.accent_soft_text}; font-size: 12px; }}"
            f"QPushButton#plotStaleRefreshBtn {{ background: {pal.surface}; color: {pal.accent}; "
            f"border: 1px solid {pal.accent_soft_border}; border-radius: 4px; padding: 0px 10px; "
            f"font-size: 11px; font-weight: 600; }}"
            f"QPushButton#plotStaleRefreshBtn:hover {{ background: {pal.hover}; }}"
            f"QLabel#plotInlineNotice {{ background: {pal.surface_header}; color: {pal.warning}; "
            f"border-bottom: 1px solid {pal.border}; font-size: 11px; }}"
            f"QWidget#plotEmptyState {{ background: {pal.plot_bg}; }}"
            f"QLabel#plotEmptyText {{ color: {pal.text_muted}; font-size: 13px; }}"
            f"QFrame#previewRightPane {{ background: {pal.surface}; border-left: 1px solid {pal.border}; }}"
        )

        self.tab_strip.apply_theme()
        self.minimap.apply_theme()
        if hasattr(self, "signal_chip_strip"):
            self.signal_chip_strip.apply_theme()
        if hasattr(self, "cursor_float_strip"):
            self.cursor_float_strip.apply_theme()
        self.selected_panel.apply_theme()
        self.axis_view_panel.apply_theme()
        self.curve_popover.apply_theme()
        self.cursor_drawer.apply_theme()
        self.style_drawer.apply_theme()
        if hasattr(self.drawer, "apply_theme"):
            self.drawer.apply_theme()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        self.xy_canvas.update()
        self._position_floating_overlays()
        if self.has_data():
            self._emit_plot_state()
            self._emit_settings()
