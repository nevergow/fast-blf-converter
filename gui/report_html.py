#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step 16 + 深度加固版：离线、自包含的 HTML 报告生成（``gui/report_html.py``）。

设计约束：
* **只消费 ``series_for_plot`` 的结果**——本模块不打开 BLF、不调 ``convert``、不重新解码；
* **完全自包含**：Apache ECharts 5.5.1（``gui/assets/echarts.min.js``）正文内嵌进 ``<script>``，
  样式与数据全部内联，零外部网络请求；
* **Carbon Dark / Ceramic Light 双主题统一**：默认跟随桌面主题，页面支持一键深/浅切换，
  `@media print` 自动切换为适合打印和粘贴进 Word/PPT 的浅色高对比样式；
* **体积 < 8MB**：超出时按相邻桶合并（min 取更小、max 取更大，不丢峰）降采样到最低 500 桶；
* **原子写盘**：先写同目录临时文件再 ``os.replace``（Windows 瞬时锁短退避重试），绝不产出半截文件。

本模块不导入 PySide6，便于在无 GUI 的环境里做单元测试 / 自检。
"""

from __future__ import annotations

import html as _html
import json
import math
import os
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

# ------------------------------------------------------------------- 常量 ----
ECHARTS_FILENAME = "echarts.min.js"
MAX_REPORT_BYTES = 8 * 1024 * 1024
MIN_REPORT_BUCKETS = 500
DEFAULT_REPORT_BASENAME = "BLF_Report_{stamp}.html"

#: 色盲友好高对比双色板（与桌面端 Carbon Dark / Ceramic Light 品牌体系一致）。
SERIES_PALETTE = [
    "#B8381E", "#126E6A", "#1E56A0", "#9E5B0B",
    "#206F4A", "#723D94", "#A4315D", "#206F8E",
    "#576E12", "#8C4A22", "#4B4843", "#70512D",
]
SERIES_PALETTE_DARK = [
    "#E05A3F", "#3BA7A0", "#6B9BF2", "#E2A83B",
    "#52B788", "#C084D8", "#E87A9A", "#7EC4CF",
    "#B5C952", "#E88D67", "#A39E93", "#C99A6B",
]
MAX_REAL_AXES = 4
PALETTE_SIZE = len(SERIES_PALETTE)

#: 外部资源引用检测（只检测真实标签属性/CSS/fetch，避免误杀纯文本报错中的 URL）。
EXTERNAL_REF_RE = re.compile(
    r"""(?is)
        <(?:script|link|img|iframe|source)\b[^>]*\b(?:src|href)\s*=\s*["']\s*https?://
      | fetch\s*\(\s*["']\s*https?://
      | @import\s+(?:url\(\s*)?["']?\s*https?://
      | url\(\s*["']?\s*https?://
    """,
    re.VERBOSE,
)

_PLACEHOLDER_RE = re.compile(r"@@[A-Z_]+@@")
_ECHARTS_CACHE: tuple[Path, str] | None = None


# ----------------------------------------------------------------- 小工具 ----
def series_color(index: int) -> str:
    return SERIES_PALETTE[int(index) % PALETTE_SIZE]


def series_color_dark(index: int) -> str:
    return SERIES_PALETTE_DARK[int(index) % len(SERIES_PALETTE_DARK)]


def _finite_float(value) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def decimation_note(buckets: int, total_points: int) -> str:
    buckets = max(1, int(buckets or 0))
    total = max(0, int(total_points or 0))
    per_bucket = (total / buckets) if buckets else 0.0
    return (f"已抽稀为 {buckets} 桶 · min/max 包络（不丢峰）· "
            f"每桶 {_fmt_num(per_bucket, 1)} 点")


def human_size(num_bytes: int) -> str:
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def _fmt_num(value, digits: int = 4) -> str:
    number = _finite_float(value)
    if number is None:
        return "—"
    if number == 0:
        return "0"
    magnitude = abs(number)
    if magnitude >= 1e7 or magnitude < 1e-4:
        return f"{number:.{max(1, digits)}g}"
    text = f"{number:.{max(1, digits)}f}".rstrip("0").rstrip(".")
    return text or "0"


def default_report_name(now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return DEFAULT_REPORT_BASENAME.format(stamp=stamp)


# --------------------------------------------------------------- 资源定位 ----
def _candidate_roots() -> list[Path]:
    roots: list[Path] = []

    def _add(candidate) -> None:
        if not candidate:
            return
        path = Path(candidate)
        if path not in roots:
            roots.append(path)

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        _add(exe_dir)
        _add(getattr(sys, "_MEIPASS", None))
        _add(exe_dir / "_internal")
    here = Path(__file__).resolve().parent
    _add(here)
    _add(Path.cwd())
    return roots


def resolve_echarts_path() -> Path | None:
    for root in _candidate_roots():
        for candidate in (root / "assets" / ECHARTS_FILENAME,
                          root / "gui" / "assets" / ECHARTS_FILENAME):
            if candidate.is_file():
                return candidate
    return None


def load_echarts_text() -> str:
    global _ECHARTS_CACHE
    path = resolve_echarts_path()
    if path is None:
        raise FileNotFoundError(
            f"未找到内嵌图表库 {ECHARTS_FILENAME}（应位于 gui/assets/）；"
            "离线报告需要它才能生成")
    resolved = path.resolve()
    if _ECHARTS_CACHE is not None and _ECHARTS_CACHE[0] == resolved:
        return _ECHARTS_CACHE[1]
    text = resolved.read_text(encoding="utf-8")
    _ECHARTS_CACHE = (resolved, text)
    return text


def is_self_contained(html_text: str) -> bool:
    """检查 HTML 是否零外部网络引用（仅检测真实标签/样式/脚本资源引用，不误杀正文文本）。"""
    return EXTERNAL_REF_RE.search(html_text) is None


# --------------------------------------------------------- 数据：轴 / 降采样 --
def _series_bounds(item: dict) -> tuple[float, float] | None:
    lo = _finite_float(item.get("vmin"))
    hi = _finite_float(item.get("vmax"))
    count = int(item.get("count", 0) or 0)
    if lo is not None and hi is not None and count > 0:
        return (lo, hi) if hi >= lo else (hi, lo)
    vals = [v for v in (_finite_float(x) for x in list(item.get("min") or []) + list(item.get("max") or []))
            if v is not None]
    if not vals:
        return None
    return min(vals), max(vals)


def _build_axes(series: list[dict]) -> tuple[list[dict], list[int]]:
    groups: dict[str, list[int]] = {}
    order: list[str] = []
    for index, item in enumerate(series):
        unit = (item.get("unit") or "").strip() or "无量纲"
        if unit not in groups:
            groups[unit] = []
            order.append(unit)
        groups[unit].append(index)

    axes: list[dict] = []
    mapping = [0] * max(1, len(series))
    for unit in order[:MAX_REAL_AXES]:
        indexes = groups[unit]
        bounds = [b for b in (_series_bounds(series[i]) for i in indexes) if b is not None]
        if bounds:
            vmin = min(b[0] for b in bounds)
            vmax = max(b[1] for b in bounds)
        else:
            vmin, vmax = 0.0, 1.0
        if vmax > vmin:
            pad = (vmax - vmin) * 0.05
        else:
            pad = max(1e-6, abs(vmin) * 0.05) if vmin != 0.0 else 1.0
        axes.append({
            "name": unit, "vmin": vmin - pad, "vmax": vmax + pad,
            "normalized": False, "color": series_color(indexes[0]),
            "color_dark": series_color_dark(indexes[0]),
        })
        for i in indexes:
            mapping[i] = len(axes) - 1

    normalized = [i for unit in order[MAX_REAL_AXES:] for i in groups[unit]]
    if normalized:
        axes.append({
            "name": "归一化 %", "vmin": 0.0, "vmax": 100.0,
            "normalized": True, "color": series_color(normalized[0]),
            "color_dark": series_color_dark(normalized[0]),
        })
        for i in normalized:
            mapping[i] = len(axes) - 1
    return axes, mapping


def _merge_series(series: list[dict], target_buckets: int) -> list[dict]:
    """把每条曲线的相邻桶合并到约 ``target_buckets``（min/max 包络不丢峰，过滤非有限与错长切片）。"""
    target = max(1, int(target_buckets))
    merged: list[dict] = []
    for item in series:
        clone = dict(item)
        times = list(item.get("t") or [])
        mins = list(item.get("min") or [])
        maxs = list(item.get("max") or [])
        means = list(item.get("mean") or [])
        size = min(len(times), len(mins), len(maxs), len(means))
        if size > target:
            step = int(math.ceil(size / target))
            out_t: list[float] = []
            out_min: list[float] = []
            out_max: list[float] = []
            out_mean: list[float] = []
            for start in range(0, size, step):
                end = min(start + step, size)
                t_a = _finite_float(times[start])
                t_b = _finite_float(times[end - 1])
                c_min = [v for v in (_finite_float(x) for x in mins[start:end]) if v is not None]
                c_max = [v for v in (_finite_float(x) for x in maxs[start:end]) if v is not None]
                c_mean = [v for v in (_finite_float(x) for x in means[start:end]) if v is not None]
                if t_a is None or t_b is None or not c_min or not c_max:
                    continue
                out_t.append((t_a + t_b) / 2.0)
                lo = min(c_min)
                hi = max(c_max)
                out_min.append(lo)
                out_max.append(hi)
                out_mean.append((sum(c_mean) / len(c_mean)) if c_mean else (lo + hi) / 2.0)
            clone["t"], clone["min"] = out_t, out_min
            clone["max"], clone["mean"] = out_max, out_mean
        merged.append(clone)
    return merged


# ------------------------------------------------------------- HTML 片段 ----
def _files_section(meta: dict) -> str:
    files = list(meta.get("files") or [])
    if not files:
        return "<p class='muted empty'>（本次未添加 BLF 文件）</p>"
    rows = []
    for info in files:
        path = str(info.get("path") or "")
        name = _html.escape(os.path.basename(path) or path or "?")
        size = info.get("size")
        size_text = human_size(size) if size is not None else "—"
        note = ""
        if info.get("ok") is False:
            note = f" <span class='pill pill-bad'>✗ {_html.escape(str(info.get('error') or '读取失败'))}</span>"
        rows.append(f"<tr><td class='strong'>{name}</td><td class='num'>{size_text}</td>"
                    f"<td class='mono-path'>{_html.escape(path)}{note}</td></tr>")
    return ("<div class='table-wrap'><table class='grid'><thead><tr>"
            "<th>文件名</th><th class='num'>大小</th><th>路径 / 状态</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _dbc_section(meta: dict, dbc_errors: dict) -> str:
    dbc_by_channel = {str(k): str(v) for k, v in (meta.get("dbc_by_channel") or {}).items()}
    summary = {str(k): v for k, v in (meta.get("channel_summary") or {}).items()}
    errors = {str(k): str(v) for k, v in (dbc_errors or {}).items()}
    channels = {int(k) for k in list(dbc_by_channel) + list(summary) + list(errors)
                if str(k).isdigit()}
    if not channels:
        return "<p class='muted empty'>（未绑定任何 DBC）</p>"
    rows = []
    for channel in sorted(channels):
        key = str(channel)
        info = summary.get(key) or {}
        path = dbc_by_channel.get(key) or info.get("dbc")
        error = errors.get(key) or info.get("dbc_error")
        if error:
            rows.append(f"<tr class='bad'><td><span class='ch-tag'>Ch{channel}</span></td>"
                        f"<td class='strong'>{_html.escape(os.path.basename(str(path)) if path else '—')}</td>"
                        f"<td><span class='pill pill-bad'>✗ 解析失败</span> "
                        f"{_html.escape(str(error))}</td></tr>")
            continue
        if not path:
            rows.append(f"<tr class='warn'><td><span class='ch-tag'>Ch{channel}</span></td><td>—</td>"
                        "<td><span class='pill pill-warn'>未绑定 DBC</span> "
                        "该通道报文按原始 ID 处理</td></tr>")
            continue
        note = info.get("dbc_note")
        pill = ("<span class='pill pill-ok'>✓ 已解析</span>" if info.get("dbc")
                else "<span class='pill pill-muted'>未解析</span>")
        extra = f" · 规范化说明：{_html.escape(str(note))}" if note else ""
        rows.append(f"<tr><td><span class='ch-tag'>Ch{channel}</span></td>"
                    f"<td class='strong'>{_html.escape(os.path.basename(str(path)))}</td>"
                    f"<td>{pill} <span class='mono-path'>{_html.escape(str(path))}</span>{extra}</td></tr>")
    return ("<div class='table-wrap'><table class='grid'><thead><tr>"
            "<th>通道</th><th>DBC</th><th>绑定情况</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _enum_states_text(enum_values) -> str:
    """按原始码排好 DBC 状态定义；调用方负责 HTML 转义外部 DBC 文本。"""
    if not isinstance(enum_values, dict) or not enum_values:
        return ""

    def _sort_key(raw):
        try:
            return (0, int(raw), "")
        except (TypeError, ValueError):
            return (1, 0, str(raw))

    entries = []
    for raw, label in enum_values.items():
        try:
            code = int(raw)
        except (TypeError, ValueError):
            code = raw
        entries.append((code, str(label)))
    entries.sort(key=lambda pair: _sort_key(pair[0]))
    return ", ".join(f"{code}={label}" for code, label in entries)


def _stats_table(series: list[dict]) -> str:
    if not series:
        return "<p class='muted empty'>（没有可统计的信号）</p>"
    has_enum = any(
        isinstance(item.get("enum_values"), dict) and item.get("enum_values")
        for item in series
    )
    rows = []
    for idx, item in enumerate(series):
        finite_means = [v for v in (_finite_float(x) for x in (item.get("mean") or []))
                        if v is not None]
        raw_mean = _finite_float(item.get("mean_all"))
        approx = raw_mean is None
        mean_val = (statistics.fmean(finite_means) if finite_means else None) if approx else raw_mean
        mean_text = _fmt_num(mean_val)
        vmin = _finite_float(item.get("vmin"))
        vmax = _finite_float(item.get("vmax"))
        p2p = (vmax - vmin) if (vmin is not None and vmax is not None) else None
        unit = (item.get("unit") or "").strip() or "—"
        ch_text = _html.escape(str(item.get("channel", "?")))
        dot = (f"<span class='swatch' data-light='{series_color(idx)}' "
               f"data-dark='{series_color_dark(idx)}' style='background:{series_color(idx)}'></span>")
        count = int(item.get("count", 0) or 0)
        states_cell = ""
        if has_enum:
            states_text = _enum_states_text(item.get("enum_values"))
            states_cell = f"<td class='muted'>{_html.escape(states_text)}</td>"
        rows.append(
            "<tr>"
            f"<td><span class='ch-tag'>Ch{ch_text}</span></td>"
            f"<td>{_html.escape(str(item.get('message') or ''))}</td>"
            f"<td class='strong'>{dot}{_html.escape(str(item.get('signal') or ''))}</td>"
            f"<td class='muted'>{_html.escape(unit)}</td>"
            f"{states_cell}"
            f"<td class='num' data-sort='{count}'>{count:,}</td>"
            f"<td class='num' data-sort='{'' if vmin is None else vmin}'>{_fmt_num(vmin)}</td>"
            f"<td class='num' data-sort='{'' if vmax is None else vmax}'>{_fmt_num(vmax)}</td>"
            f"<td class='num' data-sort='{'' if p2p is None else p2p}'>{_fmt_num(p2p)}</td>"
            f"<td class='num' data-sort='{'' if mean_val is None else mean_val}'>{mean_text}{' *' if approx else ''}</td>"
            f"<td class='num' data-sort='{'' if _finite_float(item.get('first')) is None else _finite_float(item.get('first'))}'>{_fmt_num(item.get('first'))}</td>"
            f"<td class='num' data-sort='{'' if _finite_float(item.get('last')) is None else _finite_float(item.get('last'))}'>{_fmt_num(item.get('last'))}</td>"
            "</tr>")
    if has_enum:
        header_cells = (
            "<th data-col='0'>通道</th><th data-col='1'>报文</th><th data-col='2'>信号</th>"
            "<th data-col='3'>单位</th><th data-col='4'>状态定义</th>"
            "<th class='num' data-col='5' data-num='1'>原始点数</th>"
            "<th class='num' data-col='6' data-num='1'>min</th>"
            "<th class='num' data-col='7' data-num='1'>max</th>"
            "<th class='num' data-col='8' data-num='1'>峰峰值</th>"
            "<th class='num' data-col='9' data-num='1'>mean</th>"
            "<th class='num' data-col='10' data-num='1'>first</th>"
            "<th class='num' data-col='11' data-num='1'>last</th>"
        )
    else:
        header_cells = (
            "<th data-col='0'>通道</th><th data-col='1'>报文</th><th data-col='2'>信号</th>"
            "<th data-col='3'>单位</th><th class='num' data-col='4' data-num='1'>原始点数</th>"
            "<th class='num' data-col='5' data-num='1'>min</th><th class='num' data-col='6' data-num='1'>max</th>"
            "<th class='num' data-col='7' data-num='1'>峰峰值</th>"
            "<th class='num' data-col='8' data-num='1'>mean</th>"
            "<th class='num' data-col='9' data-num='1'>first</th><th class='num' data-col='10' data-num='1'>last</th>"
        )
    return (
        "<div class='stats-bar'>"
        "<input id='statsSearch' class='search-input' type='search' placeholder='搜索通道 / 报文 / 信号 / 单位…'>"
        "<button id='exportStatsCsv' class='tool-btn' type='button'>导出统计 CSV</button>"
        "</div>"
        "<div class='table-wrap'><table id='statsTable' class='grid sortable'><thead><tr>"
        + header_cells
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        "<p class='muted footnote'><strong>原始点数 / min / max / 峰峰值 / mean / first / last 全部来自全量原始数据</strong>，"
        "非抽稀估算（标注 * 的 mean 表示缺少全量均值字段，退回桶均值近似；点击列头可排序）。</p>")


# ------------------------------------------------------------- HTML 主体 ----
_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN" data-theme="@@INIT_THEME@@">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@@TITLE@@</title>
<style>
  :root, html[data-theme="light"] {
    color-scheme: light;
    --bg: #F3F1EC;
    --surface: #FFFFFF;
    --surface-2: #FAF8F4;
    --border: #E0DCD2;
    --border-soft: #ECE8DF;
    --text: #181715;
    --text-strong: #111110;
    --text-2: #59554E;
    --text-3: #6E6960;
    --accent: #B8381E;
    --accent-soft: #FDF1EE;
    --accent-border: #ECC6BC;
    --accent-text: #9E2F18;
    --brand: #B8381E;
    --ok: #1D7F53;
    --ok-bg: #EAF6F0;
    --ok-border: #B3DEC9;
    --warn: #A35F0B;
    --warn-bg: #FFF7E8;
    --warn-border: #E8C78A;
    --bad: #C82841;
    --bad-bg: #FDF0F2;
    --bad-border: #EFBAC3;
    --chart-bg: #FAF9F6;
    --row-hover: #F4F1EA;
    --mono: "Cascadia Mono", "Consolas", "Menlo", "SF Mono", ui-monospace, monospace;
  }
  html[data-theme="dark"] {
    color-scheme: dark;
    --bg: #111110;
    --surface: #181816;
    --surface-2: #1E1D1B;
    --border: #2D2C28;
    --border-soft: #242320;
    --text: #F2EFE9;
    --text-strong: #FAF8F4;
    --text-2: #A6A197;
    --text-3: #8A857C;
    --accent: #C8472B;
    --accent-soft: #2B1B17;
    --accent-border: #593026;
    --accent-text: #F0A08B;
    --brand: #C8472B;
    --ok: #3EB47E;
    --ok-bg: rgba(62, 180, 126, 0.14);
    --ok-border: rgba(62, 180, 126, 0.35);
    --warn: #E0A030;
    --warn-bg: rgba(224, 160, 48, 0.14);
    --warn-border: rgba(224, 160, 48, 0.35);
    --bad: #F06478;
    --bad-bg: rgba(240, 100, 120, 0.14);
    --bad-border: rgba(240, 100, 120, 0.35);
    --chart-bg: #141412;
    --row-hover: #22211E;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Segoe UI", system-ui, -apple-system, sans-serif;
    font-size: 13.5px;
    line-height: 1.6;
    -webkit-font-smoothing: antialiased;
  }
  .page { max-width: 1380px; margin: 0 auto; padding: 26px 26px 52px; }
  .hero {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 20px 24px;
    margin-bottom: 22px;
  }
  .hero-top {
    display: flex; align-items: center; justify-content: space-between;
    flex-wrap: wrap; margin-bottom: 16px;
  }
  .hero-title { display: flex; align-items: center; flex-wrap: wrap; }
  .brand-chip {
    display: inline-flex; align-items: center; justify-content: center;
    background: var(--brand); color: #FFFFFF; font-weight: 700; font-size: 11px;
    letter-spacing: 0.9px; padding: 3px 8px; border-radius: 4px; margin-right: 11px;
  }
  h1 { font-size: 19px; font-weight: 600; letter-spacing: -0.01em; margin: 0; color: var(--text-strong); }
  .tool-btn, .theme-btn {
    appearance: none; background: var(--surface-2); color: var(--text);
    border: 1px solid var(--border); border-radius: 6px; padding: 5px 11px;
    font-size: 12px; font-weight: 500; cursor: pointer; margin-left: 6px;
  }
  .tool-btn:hover, .theme-btn:hover { border-color: var(--accent); color: var(--accent); }
  .tool-btn.active { background: var(--accent-soft); border-color: var(--accent-border); color: var(--accent-text); }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    grid-gap: 10px; gap: 10px;
  }
  .kpi {
    background: var(--surface-2); border: 1px solid var(--border-soft);
    border-radius: 7px; padding: 10px 13px;
  }
  .kpi-label { font-size: 11.5px; color: var(--text-2); margin-bottom: 3px; }
  .kpi-value { font-size: 13.5px; font-weight: 600; color: var(--text-strong); font-variant-numeric: tabular-nums; }
  .kpi-value.mono { font-family: var(--mono); font-size: 12.5px; }
  .alerts { margin-top: 12px; }
  .alert { padding: 8px 12px; border-radius: 6px; font-size: 12.5px; margin-top: 6px; }
  .alert-bad { background: var(--bad-bg); border: 1px solid var(--bad-border); color: var(--bad); }
  .alert-warn { background: var(--warn-bg); border: 1px solid var(--warn-border); color: var(--warn); }

  section { margin-top: 24px; }
  .sec-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; margin-bottom: 10px; }
  .chart-controls { display: flex; align-items: center; flex-wrap: wrap; margin-top: 4px; }
  h2 {
    font-size: 14.5px; font-weight: 600; margin: 0; color: var(--text-strong);
    display: inline-flex; align-items: center;
  }
  h2::before {
    content: ""; display: inline-block; width: 3px; height: 14px;
    border-radius: 2px; background: var(--accent); margin-right: 8px;
  }
  .muted { color: var(--text-2); font-size: 12px; }
  .empty { padding: 14px 16px; background: var(--surface); border: 1px dashed var(--border); border-radius: 8px; }
  .footnote { margin: 8px 2px 0; }
  .note { color: var(--warn); }

  .stats-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; flex-wrap: wrap; }
  .search-input {
    width: 280px; max-width: 100%; padding: 6px 10px; font-size: 12.5px;
    background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 6px;
  }
  .search-input:focus { outline: none; border-color: var(--accent); }

  .table-wrap {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; overflow-x: auto;
  }
  table.grid { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.grid th, table.grid td {
    padding: 9px 12px; text-align: left; vertical-align: middle;
    border-bottom: 1px solid var(--border-soft);
  }
  table.grid tbody tr:last-child td { border-bottom: none; }
  table.grid tbody tr:hover td { background: var(--row-hover); }
  table.grid th {
    background: var(--surface-2); color: var(--text-2); font-weight: 600;
    font-size: 11.5px; letter-spacing: 0.02em; border-bottom: 1px solid var(--border);
    user-select: none;
  }
  table.sortable th { cursor: pointer; }
  table.sortable th:hover { color: var(--accent); }
  table.grid th.num, table.grid td.num {
    text-align: right; font-family: var(--mono); font-variant-numeric: tabular-nums;
  }
  td.strong { color: var(--text-strong); font-weight: 500; }
  .mono-path { font-family: var(--mono); font-size: 11.5px; color: var(--text-2); word-break: break-all; }
  .swatch {
    display: inline-block; width: 9px; height: 9px; border-radius: 2.5px;
    margin-right: 7px; vertical-align: middle;
  }
  .ch-tag {
    display: inline-block; font-family: var(--mono); font-size: 11.5px; font-weight: 600;
    color: var(--accent-text); background: var(--accent-soft); border: 1px solid var(--accent-border);
    padding: 1px 8px; border-radius: 999px;
  }
  .pill {
    display: inline-block; font-size: 11px; font-weight: 600;
    padding: 1px 8px; border-radius: 999px; margin-right: 6px;
  }
  .pill-ok { background: var(--ok-bg); color: var(--ok); border: 1px solid var(--ok-border); }
  .pill-warn { background: var(--warn-bg); color: var(--warn); border: 1px solid var(--warn-border); }
  .pill-bad { background: var(--bad-bg); color: var(--bad); border: 1px solid var(--bad-border); }
  .pill-muted { background: var(--surface-2); color: var(--text-2); border: 1px solid var(--border); }
  tr.bad td { color: var(--bad); }
  tr.warn td { color: var(--warn); }
  .bad { color: var(--bad); }

  .chart-card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; padding: 14px 14px 10px;
  }
  #chart { width: 100%; height: 640px; background: var(--chart-bg); border-radius: 6px; }
  footer {
    margin-top: 28px; padding-top: 16px; border-top: 1px solid var(--border);
    color: var(--text-3); font-size: 12px; line-height: 1.9;
  }
  @media print {
    :root, html[data-theme="dark"], html[data-theme="light"] {
      color-scheme: light;
      --bg: #FFFFFF; --surface: #FFFFFF; --surface-2: #F7F7F7;
      --border: #CCCCCC; --border-soft: #E5E5E5;
      --text: #111111; --text-strong: #000000; --text-2: #444444; --text-3: #555555;
      --chart-bg: #FFFFFF;
    }
    .theme-btn, .chart-controls, .stats-bar { display: none !important; }
    .page { padding: 0; max-width: 100%; }
  }
</style>
</head>
<body>
<div class="page">
  <header class="hero">
    <div class="hero-top">
      <div class="hero-title">
        <span class="brand-chip">FBC</span>
        <h1>@@TITLE@@</h1>
      </div>
      <button id="themeToggle" class="theme-btn" type="button">切换深色 / 浅色</button>
    </div>
    @@HEADER@@
  </header>

  <section>
    <div class="sec-head">
      <h2>曲线（min/max 包络）</h2>
      <div class="chart-controls">
        <button id="btnAllOn" class="tool-btn" type="button">全选曲线</button>
        <button id="btnAllOff" class="tool-btn" type="button">全不选</button>
        <button id="btnInvert" class="tool-btn" type="button">反选</button>
        <button id="btnToggleMean" class="tool-btn active" type="button">均值线：开</button>
      </div>
    </div>
    <div class="chart-card">
      <div id="chart"></div>
    </div>
  </section>

  <section>
    <div class="sec-head"><h2>信号统计（全量原始数据）</h2></div>
    @@STATS@@
  </section>

  <section>
    <div class="sec-head"><h2>通道 / DBC 绑定情况</h2></div>
    @@DBC@@
  </section>

  <section>
    <div class="sec-head"><h2>BLF 文件清单</h2></div>
    @@FILES@@
  </section>

  <footer>
    @@FOOTER@@
  </footer>
</div>

<script>@@ECHARTS@@</script>
<script>
(function () {
  var DATA = @@DATA_JSON@@;
  var AXES = DATA.axes || [];
  var SERIES = DATA.series || [];
  var TIME_FORMAT = DATA.time_format;
  var T_MIN_STR = DATA.t_min_str;
  var chart = echarts.init(document.getElementById('chart'), null, { renderer: 'canvas' });
  var showMean = true;
  var selectedMap = {};
  SERIES.forEach(function (s) { selectedMap[s.name] = true; });

  function escHtml(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function fmtNum(v) {
    if (v === null || v === undefined || !isFinite(v)) return '\\u2014';
    var a = Math.abs(v);
    if (a !== 0 && (a < 1e-4 || a >= 1e7)) return v.toExponential(3);
    var r = Math.round(v * 1e6) / 1e6;
    return String(r);
  }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function fmtAbs(t, shortLabel) {
    var m = /^(\\d{4})-(\\d{2})-(\\d{2}) (\\d{2}):(\\d{2}):(\\d{2})(?:\\.(\\d+))?$/.exec(T_MIN_STR || '');
    if (!m || !isFinite(t)) return fmtNum(t) + ' s';
    var micro = m[7] ? parseInt((m[7] + '000000').slice(0, 6), 10) : 0;
    var base = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], Math.floor(micro / 1000));
    var d = new Date(base + Math.round(t * 1000));
    if (!isFinite(d.getTime())) return fmtNum(t) + ' s';
    var hms = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ':' + pad2(d.getUTCSeconds()) +
      '.' + ('00' + d.getUTCMilliseconds()).slice(-3);
    if (shortLabel) return hms;
    return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate()) + ' ' + hms;
  }
  function fmtTime(t) {
    if (!isFinite(t)) return '\\u2014';
    if (TIME_FORMAT === 'absolute') return fmtAbs(t, false);
    if (TIME_FORMAT === 'relative_ms') return fmtNum(t * 1000) + ' ms';
    if (TIME_FORMAT === 'unix_s') {
      var d = new Date(t * 1000);
      if (!isFinite(d.getTime())) return fmtNum(t) + ' s';
      return d.toISOString().replace('T', ' ').slice(0, 23) + ' UTC';
    }
    return fmtNum(t) + ' s';
  }
  function nearestIndex(arr, t) {
    if (!arr || !arr.length) return -1;
    var lo = 0, hi = arr.length - 1;
    while (lo < hi) { var mid = (lo + hi) >> 1; if (arr[mid] < t) lo = mid + 1; else hi = mid; }
    var i = lo;
    if (i > 0 && Math.abs(arr[i - 1] - t) < Math.abs(arr[i] - t)) i = i - 1;
    return i;
  }
  function axisLabel(v) {
    if (!isFinite(v)) return '';
    if (TIME_FORMAT === 'absolute') return fmtAbs(v, true);
    if (TIME_FORMAT === 'relative_ms') return fmtNum(v * 1000);
    if (TIME_FORMAT === 'unix_s') {
      var d = new Date(v * 1000);
      if (!isFinite(d.getTime())) return fmtNum(v);
      return d.toISOString().slice(11, 23);
    }
    return fmtNum(v);
  }
  function denorm(s, pct) {
    if (!s.normalized || !s.orig_range || pct === null || pct === undefined || !isFinite(pct)) return pct;
    var lo = s.orig_range[0], hi = s.orig_range[1];
    if (!isFinite(lo) || !isFinite(hi)) return pct;
    if (!(hi > lo)) return lo;
    return lo + (pct / 100.0) * (hi - lo);
  }

  function syncSwatches(dark) {
    var els = document.querySelectorAll('.swatch[data-light]');
    for (var i = 0; i < els.length; i++) {
      els[i].style.background = dark ? els[i].getAttribute('data-dark') : els[i].getAttribute('data-light');
    }
  }

  function renderChart(themeMode) {
    var dark = themeMode === 'dark';
    syncSwatches(dark);
    var bg = dark ? '#141412' : '#FAF9F6';
    var txt = dark ? '#F2EFE9' : '#181715';
    var muted = dark ? '#A6A197' : '#59554E';
    var gridLine = dark ? '#2A2925' : '#E3DFD6';
    var border = dark ? '#383631' : '#D6D1C6';
    var accent = dark ? '#C8472B' : '#B8381E';
    var tipBg = dark ? '#1E1D1B' : '#FFFFFF';

    var chartSeries = [];
    var META = {};
    var fullSelected = {};
    SERIES.forEach(function (s) {
      var col = dark ? (s.color_dark || s.color) : s.color;
      var vis = selectedMap[s.name] !== false;
      fullSelected[s.name] = vis;
      fullSelected[s.name + '\\u00b7mean'] = vis && showMean;
      var comb = [];
      for (var i = 0; i < s.t.length; i++) {
        if (s.min[i] !== null && s.max[i] !== null) {
          comb.push([s.t[i], s.min[i]]);
          comb.push([s.t[i], s.max[i]]);
        }
      }
      chartSeries.push({
        name: s.name, type: 'line', showSymbol: false, symbol: 'none', sampling: 'none',
        large: comb.length > 4000, largeThreshold: 4000,
        lineStyle: { width: 1.3, color: col }, itemStyle: { color: col },
        data: comb, yAxisIndex: s.yAxis, z: 2, emphasis: { disabled: true }
      });
      var meanData = [];
      for (var j = 0; j < s.t.length; j++) {
        if (s.mean[j] !== null) meanData.push([s.t[j], s.mean[j]]);
      }
      chartSeries.push({
        name: s.name + '\\u00b7mean', type: 'line', showSymbol: false, symbol: 'none',
        large: meanData.length > 4000, largeThreshold: 4000,
        lineStyle: { width: 1.0, color: col, opacity: 0.45 }, itemStyle: { color: col },
        data: meanData, yAxisIndex: s.yAxis, z: 3, silent: true
      });
      META[s.name] = Object.assign({}, s, { _col: col });
    });

    var axDefs = AXES.map(function (a, i) {
      var col = dark ? (a.color_dark || a.color) : a.color;
      return {
        type: 'value', name: a.name, position: 'left', offset: i * 64,
        min: a.vmin, max: a.vmax,
        axisLine: { show: true, lineStyle: { color: col } },
        axisTick: { show: true, lineStyle: { color: col } },
        axisLabel: { color: col, fontSize: 10.5, formatter: function (v) { return fmtNum(v); } },
        nameTextStyle: { color: col, fontSize: 11 },
        splitLine: { show: i === 0, lineStyle: { color: gridLine, type: 'dashed' } }
      };
    });
    if (!axDefs.length) { axDefs = [{ type: 'value', position: 'left', name: '' }]; }

    chart.setOption({
      animation: false,
      backgroundColor: bg,
      textStyle: { color: txt },
      toolbox: {
        right: 16, top: 2,
        iconStyle: { borderColor: muted },
        feature: {
          dataZoom: { yAxisIndex: 'none', title: { zoom: '框选放大', back: '还原缩放' } },
          restore: { title: '复位' },
          saveAsImage: { title: '保存 PNG', pixelRatio: 2, backgroundColor: bg }
        }
      },
      grid: { left: 48 + 64 * AXES.length, right: 24, top: 44, bottom: 82 },
      legend: {
        type: 'scroll', top: 6, left: 16, right: 120, textStyle: { color: txt },
        pageIconColor: muted, pageTextStyle: { color: muted },
        selected: fullSelected,
        data: SERIES.map(function (s) { return s.name; })
      },
      tooltip: {
        trigger: 'axis',
        confine: true,
        extraCssText: 'max-height:360px;overflow-y:auto;',
        axisPointer: { type: 'cross', lineStyle: { color: muted }, label: { backgroundColor: accent } },
        backgroundColor: tipBg, borderColor: border, textStyle: { color: txt, fontSize: 12 },
        formatter: function (params) {
          if (!params || !params.length) return '';
          var t = params[0].value[0];
          var out = '<div style="margin-bottom:4px;color:' + muted + ';font-family:var(--mono)">时间：' + escHtml(fmtTime(t)) + '</div>';
          var seen = {};
          var shown = 0;
          params.forEach(function (p) {
            var s = META[p.seriesName];
            if (!s || seen[p.seriesName]) return;
            seen[p.seriesName] = 1;
            var i = nearestIndex(s.t, t);
            if (i < 0) return;
            shown += 1;
            var unit = s.unit ? ' ' + escHtml(s.unit) : '';
            var vMin = denorm(s, s.min[i]);
            var vMax = denorm(s, s.max[i]);
            var vMean = denorm(s, s.mean[i]);
            out += '<div><span style="color:' + escHtml(s._col) + '">\\u25cf</span> <b>' + escHtml(p.seriesName) +
              '</b>: <span style="font-family:var(--mono)">' + fmtNum(vMin) + ' ~ ' + fmtNum(vMax) +
              ' (mean ' + fmtNum(vMean) + ')' + unit + '</span>';
            if (s.normalized) {
              out += ' <span style="color:' + muted + '">｜归一化 ' + fmtNum(s.mean[i]) + '%（量程 ' +
                fmtNum(s.orig_range[0]) + ' ~ ' + fmtNum(s.orig_range[1]) + '）</span>';
            }
            out += '</div>';
          });
          return shown ? out : '';
        }
      },
      xAxis: {
        type: 'value', min: DATA.t_min, max: DATA.t_max, name: '时间',
        nameTextStyle: { color: muted },
        axisLabel: { color: muted, formatter: axisLabel, hideOverlap: true },
        axisLine: { lineStyle: { color: border } }, splitLine: { show: false }
      },
      yAxis: axDefs,
      dataZoom: [
        { type: 'inside', xAxisIndex: 0 },
        { type: 'slider', xAxisIndex: 0, bottom: 24, height: 24,
          backgroundColor: dark ? '#1B1A18' : '#EFECE5', borderColor: border, textStyle: { color: muted },
          dataBackground: { lineStyle: { color: border }, areaStyle: { color: dark ? '#2A2622' : '#E5DFD3' } },
          fillerColor: dark ? 'rgba(200,71,43,0.22)' : 'rgba(184,56,30,0.16)',
          handleStyle: { color: accent, borderColor: accent } }
      ],
      series: chartSeries
    }, true);
  }

  chart.on('legendselectchanged', function (ev) {
    var nextSel = Object.assign({}, ev.selected || {});
    SERIES.forEach(function (s) {
      var vis = nextSel[s.name] !== false;
      selectedMap[s.name] = vis;
      nextSel[s.name + '\\u00b7mean'] = vis && showMean;
    });
    chart.setOption({ legend: { selected: nextSel } });
  });

  function applySelectionAll(mode) {
    var nextSel = {};
    SERIES.forEach(function (s) {
      var cur = selectedMap[s.name] !== false;
      var vis = mode === 'all' ? true : (mode === 'none' ? false : !cur);
      selectedMap[s.name] = vis;
      nextSel[s.name] = vis;
      nextSel[s.name + '\\u00b7mean'] = vis && showMean;
    });
    chart.setOption({ legend: { selected: nextSel } });
  }

  var btnAllOn = document.getElementById('btnAllOn');
  var btnAllOff = document.getElementById('btnAllOff');
  var btnInvert = document.getElementById('btnInvert');
  var btnMean = document.getElementById('btnToggleMean');
  if (btnAllOn) btnAllOn.addEventListener('click', function () { applySelectionAll('all'); });
  if (btnAllOff) btnAllOff.addEventListener('click', function () { applySelectionAll('none'); });
  if (btnInvert) btnInvert.addEventListener('click', function () { applySelectionAll('invert'); });
  if (btnMean) btnMean.addEventListener('click', function () {
    showMean = !showMean;
    btnMean.textContent = showMean ? '均值线：开' : '均值线：关';
    btnMean.classList.toggle('active', showMean);
    var nextSel = {};
    SERIES.forEach(function (s) {
      var vis = selectedMap[s.name] !== false;
      nextSel[s.name] = vis;
      nextSel[s.name + '\\u00b7mean'] = vis && showMean;
    });
    chart.setOption({ legend: { selected: nextSel } });
  });

  // 统计表：实时搜索 + 列头排序 + 一键导出 CSV
  var statsSearch = document.getElementById('statsSearch');
  var statsTable = document.getElementById('statsTable');
  if (statsSearch && statsTable) {
    statsSearch.addEventListener('input', function () {
      var q = statsSearch.value.trim().toLowerCase();
      var rows = statsTable.tBodies[0].rows;
      for (var i = 0; i < rows.length; i++) {
        rows[i].style.display = (!q || rows[i].textContent.toLowerCase().indexOf(q) >= 0) ? '' : 'none';
      }
    });
  }
  if (statsTable) {
    var sortDir = {};
    var ths = statsTable.tHead.rows[0].cells;
    for (var c = 0; c < ths.length; c++) {
      (function (colIdx, isNum) {
        ths[colIdx].addEventListener('click', function () {
          var dir = sortDir[colIdx] === 1 ? -1 : 1;
          sortDir[colIdx] = dir;
          var tbody = statsTable.tBodies[0];
          var arr = Array.prototype.slice.call(tbody.rows);
          arr.sort(function (a, b) {
            var ca = a.cells[colIdx], cb = b.cells[colIdx];
            if (isNum) {
              var va = parseFloat(ca.getAttribute('data-sort'));
              var vb = parseFloat(cb.getAttribute('data-sort'));
              if (isNaN(va) && isNaN(vb)) return 0;
              if (isNaN(va)) return 1;
              if (isNaN(vb)) return -1;
              return (va - vb) * dir;
            }
            return ca.textContent.localeCompare(cb.textContent, 'zh-CN') * dir;
          });
          arr.forEach(function (tr) { tbody.appendChild(tr); });
        });
      })(c, ths[c].getAttribute('data-num') === '1');
    }
  }
  var exportBtn = document.getElementById('exportStatsCsv');
  if (exportBtn && statsTable) {
    exportBtn.addEventListener('click', function () {
      var lines = [];
      var allRows = [statsTable.tHead.rows[0]].concat(Array.prototype.slice.call(statsTable.tBodies[0].rows));
      allRows.forEach(function (tr) {
        if (tr.style.display === 'none') return;
        var cols = Array.prototype.slice.call(tr.cells).map(function (cell) {
          var t = cell.textContent.replace(/\\s+/g, ' ').trim();
          return '"' + t.replace(/"/g, '""') + '"';
        });
        lines.push(cols.join(','));
      });
      var blob = new Blob(['\\uFEFF' + lines.join('\\r\\n')], { type: 'text/csv;charset=utf-8' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'signal_stats.csv';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    });
  }

  var root = document.documentElement;
  var btn = document.getElementById('themeToggle');
  function syncLabel() {
    var mode = root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    if (btn) btn.textContent = mode === 'dark' ? '切换浅色模式' : '切换深色模式';
    return mode;
  }
  renderChart(syncLabel());
  if (btn) {
    btn.addEventListener('click', function () {
      var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      root.setAttribute('data-theme', next);
      renderChart(syncLabel());
    });
  }
  window.addEventListener('resize', function () { chart.resize(); });
})();
</script>
</body>
</html>
"""


def _json_for_script(payload) -> str:
    """安全内嵌 JSON 进 ``<script>``：禁止 NaN/Infinity，转义 ``<`` / ``>`` / ``&`` 与行分隔符。"""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        text.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _header_html(meta: dict, plot_data: dict, series: list[dict]) -> str:
    total_points = sum(int(item.get("count", 0) or 0) for item in series)
    time_format = str(meta.get("time_format") or plot_data.get("time_format") or "relative_s")
    t_min_f = _finite_float(plot_data.get("t_min"))
    t_max_f = _finite_float(plot_data.get("t_max"))
    if time_format == "absolute" and plot_data.get("t_min_str"):
        time_range = f"{plot_data.get('t_min_str')} → {plot_data.get('t_max_str')}（BLF 墙钟）"
    elif time_format == "relative_ms" and t_min_f is not None and t_max_f is not None:
        time_range = f"{_fmt_num(t_min_f * 1000.0)} ms → {_fmt_num(t_max_f * 1000.0)} ms"
    else:
        time_range = f"{_fmt_num(t_min_f)} s → {_fmt_num(t_max_f)} s"
    generated = str(meta.get("generated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    version = str(meta.get("version") or "—")
    kpis = [
        ("时间范围", time_range, True),
        ("信号数 / 原始采样点", f"{len(series)} 路 · {total_points:,} 点", True),
        ("时间口径", time_format, True),
        ("生成时间", generated, True),
        ("软件版本", version, True),
    ]
    cards = "".join(
        f"<div class='kpi'><div class='kpi-label'>{label}</div>"
        f"<div class='kpi-value{' mono' if mono else ''}'>{_html.escape(val)}</div></div>"
        for label, val, mono in kpis
    )
    alerts = []
    errors = list(plot_data.get("errors") or [])
    if errors:
        detail = "；".join(
            f"{os.path.basename(str(e.get('file') or ''))}: {e.get('code')} {e.get('message')}"
            for e in errors)
        alerts.append(f"<div class='alert alert-bad'><b>文件错误：</b>{_html.escape(detail)}</div>")
    warnings = list(plot_data.get("warnings") or [])
    if warnings:
        alerts.append(f"<div class='alert alert-warn'><b>警告：</b>"
                      f"{_html.escape('；'.join(str(w) for w in warnings))}</div>")
    alert_html = f"<div class='alerts'>{''.join(alerts)}</div>" if alerts else ""
    ai_blocks: list[str] = []
    conclusion = str(meta.get("conclusion") or "").strip()
    if conclusion:
        body_html = _html.escape(conclusion).replace("\n", "<br>")
        ai_blocks.append(
            "<div class='alert' style='border-left:3px solid var(--accent);background:var(--surface)'>"
            f"<b>分析结论：</b><div style='margin-top:4px;line-height:1.5'>{body_html}</div></div>"
        )
    annotations = list(meta.get("annotations") or [])
    if annotations:
        ann_rows: list[str] = []
        for idx, ann in enumerate(annotations, start=1):
            if not isinstance(ann, dict):
                continue
            s_val = _finite_float(ann.get("start"))
            e_val = _finite_float(ann.get("end"))
            t_txt = _fmt_num(s_val, 4) if s_val is not None else "—"
            if e_val is not None and (s_val is None or abs(e_val - s_val) > 1e-9):
                t_txt = f"{t_txt} → {_fmt_num(e_val, 4)}"
            lbl = _html.escape(str(ann.get("label") or f"事件 #{idx}"))
            note = _html.escape(str(ann.get("note") or ""))
            peak_v = _finite_float(ann.get("peak"))
            peak_txt = _fmt_num(peak_v, 4) if peak_v is not None else "—"
            ann_rows.append(
                f"<tr><td class='mono'>{idx}</td><td class='mono'>{_html.escape(t_txt)}</td>"
                f"<td><b>{lbl}</b></td><td class='mono'>{peak_txt}</td><td>{note}</td></tr>"
            )
        if ann_rows:
            ai_blocks.append(
                "<div class='card' style='margin-top:10px;padding:10px 14px'>"
                "<div style='font-weight:700;margin-bottom:6px'>事件标注</div>"
                "<table class='stats-table'><thead><tr><th>#</th><th>时间窗</th><th>标签</th><th>峰值</th><th>说明</th></tr></thead>"
                f"<tbody>{''.join(ann_rows)}</tbody></table></div>"
            )
    ai_html = "".join(ai_blocks)
    return f"<div class='kpi-grid'>{cards}</div>{alert_html}{ai_html}"


def _unique_series_names(series: list[dict]) -> list[str]:
    """为全部信号生成全局唯一名称（多通道同报文同名信号按 `Ch{ch}:{sig}@{msg}` 区分）。"""
    sig_counts: dict[str, int] = {}
    sig_msg_counts: dict[tuple[str, str], int] = {}
    for item in series:
        sig = str(item.get("signal") or "?")
        msg = str(item.get("message") or "")
        sig_counts[sig] = sig_counts.get(sig, 0) + 1
        sig_msg_counts[(sig, msg)] = sig_msg_counts.get((sig, msg), 0) + 1

    used: set[str] = set()
    names: list[str] = []
    for item in series:
        sig = str(item.get("signal") or "?")
        msg = str(item.get("message") or "")
        ch = item.get("channel", "?")
        if sig_counts.get(sig, 0) == 1:
            candidate = sig
        elif sig_msg_counts.get((sig, msg), 0) == 1:
            candidate = f"{sig}@{msg}"
        else:
            candidate = f"Ch{ch}:{sig}@{msg}"
        if candidate in used:
            idx = 2
            while f"{candidate}#{idx}" in used:
                idx += 1
            candidate = f"{candidate}#{idx}"
        used.add(candidate)
        names.append(candidate)
    return names


def build_report_html(plot_data: dict, meta: dict | None = None,
                      series: list[dict] | None = None,
                      buckets: int | None = None, shrink_note: str | None = None,
                      echarts_text: str | None = None) -> str:
    meta = dict(meta or {})
    series = list(series if series is not None else (plot_data.get("series") or []))
    dbc_errors = dict(plot_data.get("dbc_errors") or {})
    actual_max_len = max((len(item.get("t") or []) for item in series), default=0)
    buckets = int(buckets or actual_max_len or plot_data.get("buckets") or 1)
    total_points = sum(int(item.get("count", 0) or 0) for item in series)

    axes, mapping = _build_axes(series)
    unique_names = _unique_series_names(series)

    data_series = []
    for index, item in enumerate(series):
        name = unique_names[index]
        unit = (item.get("unit") or "").strip()
        axis_index = mapping[index] if index < len(mapping) else 0
        normalized = bool(axes[axis_index]["normalized"]) if axes else False
        bounds = _series_bounds(item)
        lo = bounds[0] if bounds is not None else 0.0
        hi = bounds[1] if bounds is not None else 0.0

        def _scale(values):
            out = []
            for raw in values:
                fv = _finite_float(raw)
                if fv is None:
                    out.append(None)
                elif not normalized:
                    out.append(round(fv, 6))
                elif hi > lo:
                    out.append(round((fv - lo) / (hi - lo) * 100.0, 4))
                else:
                    out.append(50.0)
            return out

        raw_t = list(item.get("t") or [])
        raw_min = list(item.get("min") or [])
        raw_max = list(item.get("max") or [])
        raw_mean = list(item.get("mean") or [])
        n = min(len(raw_t), len(raw_min), len(raw_max), len(raw_mean))
        t_values = []
        s_min = []
        s_max = []
        s_mean = []
        scaled_min = _scale(raw_min[:n])
        scaled_max = _scale(raw_max[:n])
        scaled_mean = _scale(raw_mean[:n])
        for i in range(n):
            tv = _finite_float(raw_t[i])
            if tv is None:
                continue
            t_values.append(round(tv, 6))
            s_min.append(scaled_min[i])
            s_max.append(scaled_max[i])
            s_mean.append(scaled_mean[i])

        data_series.append({
            "name": name,
            "unit": unit,
            "color": series_color(index),
            "color_dark": series_color_dark(index),
            "count": int(item.get("count", 0) or 0),
            "yAxis": axis_index,
            "normalized": normalized,
            "orig_range": [lo, hi],
            "t": t_values,
            "min": s_min,
            "max": s_max,
            "mean": s_mean,
        })

    t_min = _finite_float(plot_data.get("t_min"))
    t_max = _finite_float(plot_data.get("t_max"))
    if t_min is None:
        t_min = 0.0
    if t_max is None or not (t_max > t_min):
        t_max = t_min + 1.0
    t_axis = []
    for tick in plot_data.get("t_axis") or []:
        tv = _finite_float(tick.get("t")) if isinstance(tick, dict) else None
        if tv is not None:
            t_axis.append({"t": tv, "label": str(tick.get("label") or "")})

    payload = {
        "series": data_series,
        "axes": axes,
        "time_format": str(meta.get("time_format") or plot_data.get("time_format")
                           or "relative_s"),
        "t_axis": t_axis,
        "t_min": t_min,
        "t_max": t_max,
        "t_min_str": plot_data.get("t_min_str"),
        "t_max_str": plot_data.get("t_max_str"),
        "annotations": list(meta.get("annotations") or []),
    }

    title = str(meta.get("title") or "Fast BLF Converter · 数据预览报告")
    footer = [
        decimation_note(buckets, total_points),
        f"版本号：{_html.escape(str(meta.get('version') or '—'))}",
        "本报告为离线自包含文件（图表库与数据均已内嵌，无需联网）。",
        "图表库：Apache ECharts 5.5.1（Apache-2.0）",
    ]
    if shrink_note:
        footer.insert(0, f"<span class='note'>{_html.escape(shrink_note)}</span>")
    init_theme = "dark" if str(meta.get("theme") or "light").strip().lower() == "dark" else "light"
    replacements = {
        "@@INIT_THEME@@": init_theme,
        "@@TITLE@@": _html.escape(title),
        "@@HEADER@@": _header_html(meta, plot_data, series),
        "@@FILES@@": _files_section(meta),
        "@@DBC@@": _dbc_section(meta, dbc_errors),
        "@@STATS@@": _stats_table(series),
        "@@FOOTER@@": "<br>".join(footer),
        "@@DATA_JSON@@": _json_for_script(payload),
        "@@ECHARTS@@": echarts_text if echarts_text is not None else load_echarts_text(),
    }
    # 单遍正则替换：杜绝标题/路径/错误文案里出现 @@ECHARTS@@ 等字面量导致的二次注入。
    return _PLACEHOLDER_RE.sub(lambda m: replacements.get(m.group(0), m.group(0)), _TEMPLATE)


# --------------------------------------------------------------- 落盘入口 ----
def generate_report(plot_data: dict, meta: dict | None,
                    out_path: str | os.PathLike[str],
                    max_bytes: int = MAX_REPORT_BYTES) -> dict:
    result = {"ok": False, "path": str(out_path), "bytes": 0, "buckets": 0,
              "shrunk": False, "error": None}
    try:
        echarts_text = load_echarts_text()
    except (OSError, FileNotFoundError) as exc:
        result["error"] = f"缺少内嵌图表库：{exc}"
        return result

    series = list(plot_data.get("series") or [])
    actual_max = max((len(item.get("t") or []) for item in series), default=0)
    effective = actual_max or int(plot_data.get("buckets") or 0)
    shrink_note = None
    html_text = ""
    while True:
        try:
            html_text = build_report_html(
                plot_data, meta, series=series,
                buckets=effective, shrink_note=shrink_note,
                echarts_text=echarts_text,
            )
        except (OSError, FileNotFoundError) as exc:
            result["error"] = f"生成报告失败：{exc}"
            return result
        size = len(html_text.encode("utf-8"))
        if size < max_bytes:
            break
        if effective <= MIN_REPORT_BUCKETS:
            shrink_note = (f"文件体积接近上限（{human_size(size)}）：曲线已降到最低 "
                           f"{effective} 桶；统计表仍基于全量原始数据。")
            html_text = build_report_html(
                plot_data, meta, series=series,
                buckets=effective, shrink_note=shrink_note,
                echarts_text=echarts_text,
            )
            size = len(html_text.encode("utf-8"))
            break
        # 按实际数据体积占比估算目标桶数（比固定 //2 收敛更快且不会过早腰斩）。
        overhead = len(echarts_text.encode("utf-8")) + 32_768
        data_bytes = max(1, size - overhead)
        budget_data = max(1, int((max_bytes - overhead) * 0.88))
        ratio = min(0.65, budget_data / data_bytes)
        target = max(MIN_REPORT_BUCKETS, int(effective * ratio))
        if target >= effective:
            target = max(MIN_REPORT_BUCKETS, effective // 2)
        series = _merge_series(series, target)
        actual_after = max((len(item.get("t") or []) for item in series), default=target)
        effective = min(target, actual_after) if actual_after > 0 else target
        result["shrunk"] = True
        shrink_note = (f"为把文件控制在 8MB 以内，曲线已从原始抽稀结果进一步降采样为约 "
                       f"{effective} 桶（min/max 包络仍不丢峰）；统计表不受影响。")

    if not is_self_contained(html_text):
        result["error"] = "生成的报告仍包含外部资源引用（src/href/fetch 指向 http(s)），已中止"
        return result

    out = Path(out_path).expanduser()
    temp_path: str | None = None
    handle: int | None = None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_path = tempfile.mkstemp(prefix=".fblf_report_", suffix=".tmp",
                                             dir=str(out.parent))
        stream = os.fdopen(handle, "w", encoding="utf-8", newline="")
        handle = None  # 所有权已移交 stream
        with stream:
            stream.write(html_text)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            try:
                os.chmod(temp_path, 0o644)
            except OSError:
                pass
        last_err: OSError | None = None
        for attempt in range(4):
            try:
                os.replace(temp_path, out)
                temp_path = None
                last_err = None
                break
            except OSError as exc:
                last_err = exc
                if attempt < 3:
                    time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except OSError as exc:
        result["error"] = f"写入报告失败：{exc}"
        return result
    finally:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

    result.update({"ok": True, "bytes": size, "buckets": effective,
                   "path": str(out), "error": None})
    return result
