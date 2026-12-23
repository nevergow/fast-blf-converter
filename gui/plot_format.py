#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""绘图常量、数值/时间/枚举格式化工具、偏好持久化与数据模型（``gui/plot_format.py``）。

本模块只包含无状态纯函数、常量与数据类，不持有任何窗口或会话内部状态。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

try:
    import palettes as color_palettes  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import palettes as color_palettes  # type: ignore
    from gui import theme_tokens  # type: ignore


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

#: 历史默认色板（用于把旧版 preview_view.v1 里的默认色平滑升级到当前主题的 Tableau 10 色板，
#: 用户手动挑选的自定义颜色不受影响）。
_LEGACY_DEFAULT_PALETTES: tuple[tuple[str, ...], ...] = (
    ("#4FC3F7", "#FFB74D", "#81C784", "#E57373", "#BA68C8", "#4DD0E1",
     "#FFD54F", "#F06292", "#AED581", "#FF8A65", "#7986CB", "#A1887F"),
    ("#38BDF8", "#FBBF24", "#34D399", "#F87171", "#A78BFA", "#22D3EE",
     "#FB923C", "#F472B6", "#A3E635", "#60A5FA", "#E879F9", "#94A3B8"),
)

REF_PEN_STYLES: list[tuple[str, str]] = [
    ("实线", "solid"),
    ("虚线", "dash"),
    ("点线", "dot"),
    ("点划线", "dashdot"),
]

COMMON_UNIT_SUGGESTIONS: tuple[str, ...] = (
    "", "V", "mV", "A", "mA", "°C", "K", "rpm", "rad/s",
    "km/h", "m/s", "Nm", "kW", "W", "bar", "kPa", "MPa",
    "%", "ms", "s", "Hz", "deg", "Ah", "kWh", "Ω",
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
    items = [item for item in (info.get("signals") or []) if item.get("key")]
    info_keys = [str(item["key"]) for item in items]
    if not selection:
        return info_keys
    wanted: set[str] = set()
    for channel, messages in (selection or {}).items():
        if not isinstance(messages, dict):
            continue
        for message, signals in messages.items():
            for signal in (signals or []):
                wanted.add(f"ch{channel}/{message}/{signal}")
    ordered = [key for key, item in zip(info_keys, items)
               if key in wanted or f"ch{item.get('channel')}/{item.get('message')}/{item.get('signal')}" in wanted]
    # 选择里的 key 可能不在 info（理论上不应发生）：保留 info 里全部 key，避免白屏。
    if not ordered:
        return info_keys
    # 外部台架数据（ext/<source_id>/<slug>）不属于 BLF→DBC 的 selected，
    # 但由 external_sources 独立载入同一会话，必须始终保留在 allowed 中。
    picked = set(ordered)
    ordered.extend(key for key in info_keys if key.startswith("ext/") and key not in picked)
    return ordered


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


def _qt_pen_style(name: str) -> Qt.PenStyle:
    mapping = {
        "solid": Qt.PenStyle.SolidLine,
        "dash": Qt.PenStyle.DashLine,
        "dot": Qt.PenStyle.DotLine,
        "dashdot": Qt.PenStyle.DashDotLine,
    }
    return mapping.get(str(name or "dash").lower(), Qt.PenStyle.DashLine)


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


def _lookup_enum_label(value: float | None, meta: dict | None) -> str | None:
    """按 DBC ``VAL_`` 枚举表将物理值反算为原始整数并查得对应状态文本。"""
    if value is None or not isinstance(meta, dict):
        return None
    enum_map = meta.get("enum_values")
    if not isinstance(enum_map, dict) or not enum_map:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    factor = meta.get("factor", 1.0)
    offset = meta.get("offset", 0.0)
    try:
        f = float(factor) if factor is not None else 1.0
        o = float(offset) if offset is not None else 0.0
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f == 0.0:
        return None
    raw_f = (v - o) / f
    if not math.isfinite(raw_f):
        return None
    raw_i = int(round(raw_f))
    if abs(raw_f - raw_i) > 1e-3:
        return None
    label = enum_map.get(raw_i)
    if label is None:
        label = enum_map.get(str(raw_i))
    return str(label) if label is not None and str(label).strip() else None


def _fmt_legend_val(value: float | None, *, signed: bool = False,
                    decimals: int | None = None,
                    enum_label: str | None = None,
                    max_enum_chars: int = 0) -> str:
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
        num = f"{v:+.{d}f}" if signed else f"{v:.{d}f}"
    else:
        av = abs(v)
        if av == 0.0:
            num = "+0" if signed else "0"
        elif av >= 1e6 or av < 1e-3:
            num = f"{v:+.2e}" if signed else f"{v:.2e}"
        elif av >= 1000.0:
            num = f"{v:+.1f}" if signed else f"{v:.1f}"
        elif av >= 100.0:
            num = f"{v:+.2f}" if signed else f"{v:.2f}"
        elif av >= 1.0:
            num = f"{v:+.3f}" if signed else f"{v:.3f}"
        else:
            num = f"{v:+.4f}" if signed else f"{v:.4f}"
    if enum_label and not signed:
        lbl = str(enum_label)
        if max_enum_chars > 0 and len(lbl) > max_enum_chars:
            lbl = lbl[: max_enum_chars - 1] + "…"
        return f"{num} ({lbl})"
    return num


@dataclass
class SeriesCache:
    """一个信号在当前窗口的抽稀数组（引用同一份 ``times`` 时零拷贝）。"""

    key: str
    times: Sequence[float]
    mins: Sequence[float | None]
    maxs: Sequence[float | None]
    means: Sequence[float | None]
    left_anchor: tuple[float, float] | None = None
    right_anchor: tuple[float, float] | None = None
    # 外部合并数据的段间断档 (start, end)（画布时间坐标）；折线不跨缺口硬连。
    gaps: tuple[tuple[float, float], ...] = ()


@dataclass
class SeriesStyle:
    color: str
    line_style: str = "line"
    line_width: float = 1.5
    show_mean: bool | None = None
    pen_style: str = "solid"
    custom_color: bool = False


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


def is_trackpad_wheel_event(event) -> bool:
    """区分触控板双指滑动与实体鼠标滚轮（macOS 触控板事件带 ScrollPhase 或系统合成来源）。"""
    phase = event.phase() if hasattr(event, "phase") else Qt.ScrollPhase.NoScrollPhase
    if phase != Qt.ScrollPhase.NoScrollPhase:
        return True
    if hasattr(event, "source") and event.source() == Qt.MouseEventSource.MouseEventSynthesizedBySystem:
        return True
    return False


def wheel_zoom_delta(event) -> int:
    """提取纵向缩放增量，修正系统自然滚动反向标志，使物理滚轮向前推恒为放大。"""
    dy = int(event.angleDelta().y())
    if dy == 0:
        dy = int(event.pixelDelta().y())
    if dy != 0 and hasattr(event, "inverted") and event.inverted():
        dy = -dy
    return dy
