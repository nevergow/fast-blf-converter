#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多风格曲线配色系统（通用 / 学术期刊 ggsci / 统计绘图 / ColorBrewer / 色盲友好 / 高基数 Glasbey）。

设计目标：
* 为工程波形分析提供 20 套精心校准的配色方案，满足日常分析、论文出图、色盲友好与 50+ 高密度信号场景；
* 浅色/深色主题切换时自动微调内置色板明度（保持色相），用户手动挑选的自定义颜色永不被覆盖；
* 当信号数量超过色板长度时，先通过黄金角补色扩展色相，再按「实线 → 虚线 → 点划线 → 点线」组合区分，
  保证 50+ 条曲线依然清晰可辨。
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap


@dataclass(frozen=True)
class PaletteSpec:
    """一套曲线配色方案的定义。"""

    id: str
    name: str
    category: str
    colors: tuple[str, ...]
    description: str = ""


DEFAULT_PALETTE_ID = "swiss_instrument"

#: 超出纯色上限后依次组合的画笔线型（与 plot_view.REF_PEN_STYLES 口径一致）。
PEN_STYLE_CYCLE: tuple[str, ...] = ("solid", "dash", "dashdot", "dot")

PEN_STYLE_LABELS: dict[str, str] = {
    "solid": "实线",
    "dash": "虚线",
    "dashdot": "点划线",
    "dot": "点线",
}


def _generate_glasbey(count: int) -> tuple[str, ...]:
    """生成确定性的高区分度 Glasbey 风格离散色表（最大视觉间隔，适配 32/64 条以上信号）。"""
    # 前 16 色精选高区分度种子，兼顾浅/深底与常见色盲区分，随后在 HSL 空间用最大最小距离贪心扩展。
    seeds: list[str] = [
        "#1F77B4", "#E6550D", "#2CA02C", "#D62728",
        "#9467BD", "#17BECF", "#BCBD22", "#E377C2",
        "#8C564B", "#393B79", "#637939", "#8C6D31",
        "#843C39", "#7B4173", "#3182BD", "#31A354",
    ]
    if count <= len(seeds):
        return tuple(seeds[:count])

    def _hex_to_rgb(h: str) -> tuple[float, float, float]:
        h = h.lstrip("#")
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)

    def _rgb_to_lab_approx(r: float, g: float, b: float) -> tuple[float, float, float]:
        # 轻量感知加权色空间（Redmean 近似），零外部依赖且确定性 100%
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        cb = (b - luma) * 0.565
        cr = (r - luma) * 0.713
        return (luma * 1.35, cb * 2.1, cr * 2.1)

    chosen_hex: list[str] = list(seeds)
    chosen_pts: list[tuple[float, float, float]] = [
        _rgb_to_lab_approx(*_hex_to_rgb(c)) for c in chosen_hex
    ]

    # 候选网格：覆盖全色相 × 3 档饱和度 × 3 档明度（避开纯白与纯黑）
    candidates: list[tuple[str, tuple[float, float, float]]] = []
    for h_step in range(36):
        hue = (h_step * 10.0) / 360.0
        for sat in (0.78, 0.56, 0.92):
            for lit in (0.46, 0.34, 0.60):
                r, g, b = colorsys.hls_to_rgb(hue, lit, sat)
                hx = f"#{int(round(r * 255)):02X}{int(round(g * 255)):02X}{int(round(b * 255)):02X}"
                candidates.append((hx, _rgb_to_lab_approx(r, g, b)))

    while len(chosen_hex) < count:
        best_hx = None
        best_pt = None
        best_dist = -1.0
        for hx, pt in candidates:
            min_d = min(
                (pt[0] - c[0]) ** 2 + (pt[1] - c[1]) ** 2 + (pt[2] - c[2]) ** 2
                for c in chosen_pts
            )
            if min_d > best_dist:
                best_dist = min_d
                best_hx = hx
                best_pt = pt
        if best_hx is None or best_pt is None:
            break
        chosen_hex.append(best_hx)
        chosen_pts.append(best_pt)

    return tuple(chosen_hex[:count])


_GLASBEY_32 = _generate_glasbey(32)
_GLASBEY_64 = _generate_glasbey(64)


PALETTES: tuple[PaletteSpec, ...] = (
    # ---- 通用 ----
    PaletteSpec(
        id="swiss_instrument",
        name="Swiss Instrument (默认)",
        category="通用",
        colors=(
            "#245B7A", "#C24D2C", "#2E6F56", "#73486E",
            "#B58428", "#4B6B7C", "#9E5347", "#3D7A6E",
            "#7D6652", "#596069", "#2A6B8F", "#6B7F3D",
        ),
        description="瑞士精密仪表色板，克制高雅、久看不累",
    ),
    PaletteSpec(
        id="tableau10",
        name="Tableau 10 Classic",
        category="通用",
        colors=(
            "#4E79A7", "#F28E2B", "#59A14F", "#E15759",
            "#76B7B2", "#D4A72C", "#B07AA1", "#E07B91",
            "#9C755F", "#6B7280", "#2E7D9B", "#7A9E3E",
        ),
        description="经典数据分析色板，均衡柔和",
    ),
    PaletteSpec(
        id="tableau20",
        name="Tableau 20",
        category="通用",
        colors=(
            "#4E79A7", "#A0CBE8", "#F28E2B", "#FFBE7D",
            "#59A14F", "#8CD17D", "#B6992D", "#F1CE63",
            "#499894", "#86BCB6", "#E15759", "#FF9D9A",
            "#79706E", "#BAB0AC", "#D37295", "#FABFD2",
            "#B07AA1", "#D4A6C8", "#9D7660", "#D7B5A6",
        ),
        description="Tableau 扩展 20 色（明暗成对）",
    ),
    PaletteSpec(
        id="matplotlib_tab10",
        name="Matplotlib tab10",
        category="通用",
        colors=(
            "#1F77B4", "#FF7F0E", "#2CA02C", "#D62728",
            "#9467BD", "#8C564B", "#E377C2", "#7F7F7F",
            "#BCBD22", "#17BECF",
        ),
        description="Python Matplotlib 标准 10 色",
    ),
    PaletteSpec(
        id="d3_category10",
        name="D3 Category10",
        category="通用",
        colors=(
            "#1F77B4", "#AEC7E8", "#FF7F0E", "#FFBB78",
            "#2CA02C", "#98DF8A", "#D62728", "#FF9896",
            "#9467BD", "#C5B0D5", "#8C564B", "#C49C94",
            "#E377C2", "#F7B6D2", "#7F7F7F", "#C7C7C7",
            "#BCBD22", "#DBDB8D", "#17BECF", "#9EDAE5",
        ),
        description="D3.js 经典 20 色分类调色板",
    ),
    # ---- 学术期刊 (ggsci) ----
    PaletteSpec(
        id="npg",
        name="Nature (NPG)",
        category="学术期刊",
        colors=(
            "#E64B35", "#4DBBD5", "#00A087", "#3C5488",
            "#F39B7F", "#8491B4", "#91D1C2", "#DC0000",
            "#7E6148", "#B09C85",
        ),
        description="Nature Publishing Group 期刊风格",
    ),
    PaletteSpec(
        id="aaas",
        name="Science (AAAS)",
        category="学术期刊",
        colors=(
            "#3B4992", "#EE0000", "#008B45", "#631879",
            "#008280", "#BB0021", "#5F559B", "#A20056",
            "#808180", "#1B1919",
        ),
        description="Science / AAAS 期刊高对比配色",
    ),
    PaletteSpec(
        id="lancet",
        name="Lancet",
        category="学术期刊",
        colors=(
            "#00468B", "#ED0000", "#42B540", "#0099B4",
            "#925E9F", "#FDAF91", "#AD002A", "#ADB6B6",
            "#1B1919",
        ),
        description="柳叶刀期刊风格",
    ),
    PaletteSpec(
        id="nejm",
        name="NEJM",
        category="学术期刊",
        colors=(
            "#BC3C29", "#0072B5", "#E18727", "#20854E",
            "#7876B1", "#6F99AD", "#FFDC91", "#EE4C97",
        ),
        description="新英格兰医学杂志期刊风格",
    ),
    PaletteSpec(
        id="jco",
        name="JCO",
        category="学术期刊",
        colors=(
            "#0073C2", "#EFC000", "#868686", "#CD534C",
            "#7AA6DC", "#003C67", "#8F7700", "#3B3B3B",
            "#A73030", "#4A6990",
        ),
        description="Journal of Clinical Oncology 沉稳学术配色",
    ),
    # ---- 统计绘图 ----
    PaletteSpec(
        id="ggplot2",
        name="ggplot2 Hue (12)",
        category="统计绘图",
        colors=(
            "#F8766D", "#DE8C00", "#B79F00", "#7CAE00",
            "#00BA38", "#00C08B", "#00BFC4", "#00B4F0",
            "#619CFF", "#C77CFF", "#F564E3", "#FF64B0",
        ),
        description="R ggplot2 默认等距色相 12 色",
    ),
    PaletteSpec(
        id="seaborn_deep",
        name="Seaborn Deep",
        category="统计绘图",
        colors=(
            "#4C72B0", "#DD8452", "#55A868", "#C44E52",
            "#8172B3", "#937860", "#DA8BC3", "#8C8C8C",
            "#CCB974", "#64B5CD",
        ),
        description="Seaborn 默认深沉色板",
    ),
    PaletteSpec(
        id="seaborn_muted",
        name="Seaborn Muted",
        category="统计绘图",
        colors=(
            "#4878D0", "#EE854A", "#6ACC64", "#D65F5F",
            "#956CB4", "#8C613C", "#DC7EC0", "#797979",
            "#D5BB67", "#82C6E2",
        ),
        description="Seaborn 柔和低疲劳色板",
    ),
    PaletteSpec(
        id="seaborn_bright",
        name="Seaborn Bright",
        category="统计绘图",
        colors=(
            "#023EFF", "#FF7C00", "#1AC938", "#E8000B",
            "#8B2BE2", "#9F4800", "#F14CC1", "#A3A3A3",
            "#FFC400", "#00D7FF",
        ),
        description="Seaborn 高饱和鲜明色板",
    ),
    # ---- ColorBrewer ----
    PaletteSpec(
        id="brewer_set1",
        name="ColorBrewer Set1",
        category="ColorBrewer",
        colors=(
            "#E41A1C", "#377EB8", "#4DAF4A", "#984EA3",
            "#FF7F00", "#A65628", "#F781BF", "#666666",
            "#D4AF37",
        ),
        description="高对比分类色板",
    ),
    PaletteSpec(
        id="brewer_set2",
        name="ColorBrewer Set2",
        category="ColorBrewer",
        colors=(
            "#66C2A5", "#FC8D62", "#8DA0CB", "#E78AC3",
            "#A6D854", "#FFD92F", "#E5C494", "#B3B3B3",
        ),
        description="柔和清新分类色板",
    ),
    PaletteSpec(
        id="brewer_dark2",
        name="ColorBrewer Dark2",
        category="ColorBrewer",
        colors=(
            "#1B9E77", "#D95F02", "#7570B3", "#E7298A",
            "#66A61E", "#E6AB02", "#A6761D", "#666666",
        ),
        description="印刷友好的深色分类色板",
    ),
    PaletteSpec(
        id="brewer_paired",
        name="ColorBrewer Paired (12)",
        category="ColorBrewer",
        colors=(
            "#1F78B4", "#A6CEE3", "#33A02C", "#B2DF8A",
            "#E31A1C", "#FB9A99", "#FF7F00", "#FDBF6F",
            "#6A3D9A", "#CAB2D6", "#B15928", "#D4B830",
        ),
        description="适合成对对比信号（目标值 vs 实测值）",
    ),
    # ---- 色盲友好 ----
    PaletteSpec(
        id="okabe_ito",
        name="Okabe-Ito (色盲友好)",
        category="色盲友好",
        colors=(
            "#0072B2", "#E69F00", "#009E73", "#D55E00",
            "#CC79A7", "#56B4E9", "#C4B400", "#333333",
        ),
        description="国际学术界公认的色觉障碍安全色板",
    ),
    PaletteSpec(
        id="ibm_colorblind",
        name="IBM 色盲友好",
        category="色盲友好",
        colors=(
            "#648FFF", "#785EF0", "#DC267F", "#FE6100",
            "#FFB000", "#009E73", "#22A7F0", "#8A94A6",
        ),
        description="IBM Design Language 无障碍高对比配色",
    ),
    # ---- 大量信号专用 ----
    PaletteSpec(
        id="glasbey32",
        name="Glasbey 32 (多信号)",
        category="大量信号",
        colors=_GLASBEY_32,
        description="32 色最大视觉间隔色表，适合高密度总线分析",
    ),
    PaletteSpec(
        id="glasbey64",
        name="Glasbey 64 (超多信号)",
        category="大量信号",
        colors=_GLASBEY_64,
        description="64 色最大视觉间隔色表，适合大规模整车信号",
    ),
)

PALETTE_BY_ID: dict[str, PaletteSpec] = {p.id: p for p in PALETTES}


def get_palette(palette_id: str | None) -> PaletteSpec:
    """按 id 获取色板；未知或空值回落到默认 Tableau 10。"""
    key = str(palette_id or "").strip().lower()
    return PALETTE_BY_ID.get(key, PALETTE_BY_ID[DEFAULT_PALETTE_ID])


def adapt_color_for_theme(hex_color: str, theme_mode: str = "light") -> str:
    """根据当前主题（light/dark）自动微调内置色板明度，保证足够对比度而不偏色相。"""
    col = QColor(str(hex_color or ""))
    if not col.isValid():
        return "#4E79A7"
    r, g, b = col.redF(), col.greenF(), col.blueF()
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    mode = str(theme_mode or "light").strip().lower()
    if mode == "dark":
        # 深色背景（#16191E）下将过暗颜色提亮，略提高饱和度防止发灰
        if l < 0.50:
            l = 0.50 + (l * 0.36)
        elif l > 0.85:
            l = 0.82
        if s > 0.08:
            s = min(0.92, s * 1.06)
    else:
        # 浅色背景（#FFFFFF）下压低过亮荧光色，防止看不清
        if l > 0.70:
            l = 0.58 - (l - 0.70) * 0.2
        elif l < 0.16:
            l = 0.22
    nr, ng, nb = colorsys.hls_to_rgb(h, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return f"#{int(round(nr * 255)):02X}{int(round(ng * 255)):02X}{int(round(nb * 255)):02X}"


def _golden_angle_color(base_hex: str, step: int, theme_mode: str) -> str:
    """使用黄金角（137.508°）在色相环上生成与既有色不重合的扩展颜色。"""
    col = QColor(base_hex)
    r, g, b = (col.redF(), col.greenF(), col.blueF()) if col.isValid() else (0.3, 0.47, 0.65)
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    golden = 0.3819660112501051  # 137.508 / 360
    nh = (h + golden * (step + 1)) % 1.0
    # 交替微调明度与饱和度进一步拉开区分度
    lit_shifts = (0.0, -0.09, 0.09, -0.15, 0.14)
    sat_shifts = (0.0, 0.08, -0.10)
    nl = max(0.28, min(0.68, l + lit_shifts[step % len(lit_shifts)]))
    ns = max(0.45, min(0.90, (s if s > 0.25 else 0.68) + sat_shifts[step % len(sat_shifts)]))
    nr, ng, nb = colorsys.hls_to_rgb(nh, nl, ns)
    raw = f"#{int(round(nr * 255)):02X}{int(round(ng * 255)):02X}{int(round(nb * 255)):02X}"
    return adapt_color_for_theme(raw, theme_mode)


_THEME_TOKENS_MODULE: object | None = None
_THEME_TOKENS_RESOLVED: bool = False


def _theme_tokens_module() -> object | None:
    """缓存 theme_tokens 模块引用。

    ``palette_colors`` 在打开预览时会被逐条信号调用（495 条信号 → 495 次），
    而函数内的 ``import theme_tokens`` 每次都会走一遍 importlib 查找（约 90µs/次，
    合计 ~45ms）。模块引用只需解析一次。
    """
    global _THEME_TOKENS_MODULE, _THEME_TOKENS_RESOLVED
    if not _THEME_TOKENS_RESOLVED:
        try:
            import theme_tokens as _tt  # type: ignore
        except ImportError:
            try:
                from gui import theme_tokens as _tt  # type: ignore
            except Exception:  # noqa: BLE001
                _tt = None
        _THEME_TOKENS_MODULE = _tt
        _THEME_TOKENS_RESOLVED = True
    return _THEME_TOKENS_MODULE


def palette_colors(palette_id: str | None, theme_mode: str = "light") -> list[str]:
    """返回某套色板在指定主题下的完整颜色列表。"""
    spec = get_palette(palette_id)
    if spec.id == DEFAULT_PALETTE_ID:
        # 优先使用 theme_tokens 中精调的浅/深色仪表色板（确保主题切换与测试口径完全一致）
        try:
            tt = _theme_tokens_module()
            if tt is None:
                raise ImportError("theme_tokens unavailable")
            if str(theme_mode).lower() == "dark":
                return list(tt.DARK_PALETTE.series_palette)  # type: ignore[attr-defined]
            return list(tt.LIGHT_PALETTE.series_palette)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    return [adapt_color_for_theme(c, theme_mode) for c in spec.colors]


def color_and_pen_for_index(
    palette_id: str | None,
    index: int,
    theme_mode: str = "light",
) -> tuple[str, str]:
    """为第 ``index`` 条信号分配 ``(hex_color, pen_style)``。

    分配策略：
    1. ``index < len(colors)``：直接取色板颜色 + 实线；
    2. ``len(colors) <= index < color_cap``：按黄金角扩展色相 + 实线（最多补到 ``max(len*2, 24)`` 色）；
    3. ``index >= color_cap``：按「颜色 × 线型（solid / dash / dashdot / dot）」组合循环，
       即使 50~100 条信号也能保持视觉可区分。
    """
    idx = max(0, int(index))
    colors = palette_colors(palette_id, theme_mode)
    n = max(1, len(colors))
    if idx < n:
        return colors[idx], "solid"

    # 色板本身的扩展池上限（Glasbey 64 已足够多，不再额外造色，直接进线型组合）
    extra_cap = n if n >= 32 else max(n * 2, 24)
    if idx < extra_cap:
        step = idx - n
        return _golden_angle_color(colors[step % n], step, theme_mode), "solid"

    # 超出纯色池后进入 颜色 × 线型 组合
    overflow = idx - extra_cap
    pen_idx = 1 + (overflow // n) % (len(PEN_STYLE_CYCLE) - 1)
    color_hex = colors[overflow % n]
    return color_hex, PEN_STYLE_CYCLE[pen_idx]


def is_known_palette_color(hex_color: str) -> bool:
    """判断给定颜色是否属于任意内置色板（浅色或深色校准值）。"""
    key = str(hex_color or "").strip().lower()
    if not key:
        return False
    for spec in PALETTES:
        for raw in spec.colors:
            if raw.lower() == key:
                return True
            if adapt_color_for_theme(raw, "dark").lower() == key:
                return True
            if adapt_color_for_theme(raw, "light").lower() == key:
                return True
    return False


def palette_strip_icon(
    palette_id: str | None,
    theme_mode: str = "light",
    *,
    width: int = 72,
    height: int = 12,
    max_swatches: int = 8,
) -> QIcon:
    """渲染色板预览色带小图标（用于下拉菜单条目）。"""
    colors = palette_colors(palette_id, theme_mode)
    shown = colors[:max(1, min(len(colors), max_swatches))]
    pm = QPixmap(width, height)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    seg_w = width / max(1, len(shown))
    for i, hx in enumerate(shown):
        x0 = int(round(i * seg_w))
        x1 = int(round((i + 1) * seg_w))
        painter.fillRect(x0, 1, max(1, x1 - x0), height - 2, QColor(hx))
    painter.end()
    return QIcon(pm)
