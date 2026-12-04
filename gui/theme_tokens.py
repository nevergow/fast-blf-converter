#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双主题设计令牌系统（Tableau 经典分析工作台浅色 / Tableau 深色分析工作台）。

色彩科学参考 Tableau 10 Classic（Maureen Stone）与精密数据分析界面规范：
* 浅色模式（默认）：清透中性浅灰画布（#F5F6F8）+ 纯白数据工作区（#FFFFFF）+
  Tableau 钢蓝主色（#2B6CB0 / #4E79A7）+ 标志性浅蓝维度胶囊 / 翠绿度量状态；
* 深色模式：沉稳中性石墨画布（#16191E）+ 炭灰卡片（#1E2229）+
  提亮版 Tableau 钢蓝（#4E89C5）与暗底校准 Tableau 10 曲线色板；
* 品牌徽标 FBC 保留克制的暖橙红标识点缀（Tableau Orange-Red），呼应项目图标。

本模块是全应用（主窗口、自绘勾选框、曲线画布、离线 HTML 报告）的唯一配色真相源；
主题偏好保存在 ``<config_dir>/ui_prefs.v1``（不碰 ``settings.json``，不污染预设扫描）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DARK_MODE = "dark"
LIGHT_MODE = "light"
VALID_MODES = (DARK_MODE, LIGHT_MODE)
DEFAULT_MODE = LIGHT_MODE

VALID_WORKSPACES = ("preview", "convert")
DEFAULT_WORKSPACE = "preview"


@dataclass(frozen=True)
class MotionTokens:
    """统一动效时长令牌（毫秒）。"""

    instant_ms: int = 80
    fast_ms: int = 150
    base_ms: int = 220
    magic_move_ms: int = 240
    slow_ms: int = 360


MOTION = MotionTokens()


@dataclass(frozen=True)
class ThemePalette:
    mode: str
    # 基础层级
    canvas: str
    surface: str
    surface_header: str
    control: str
    hover: str
    border: str
    border_hover: str
    # 文字
    text_primary: str
    text_secondary: str
    text_muted: str
    # 主色（Tableau Steel Blue）
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft_bg: str
    accent_soft_border: str
    accent_soft_text: str
    # 树与列表选中高亮
    row_hover: str
    row_selected: str
    row_selected_inactive: str
    # 语义色（Tableau 10）
    success: str
    warning: str
    error: str
    # 图标三态
    icon_normal: str
    icon_active: str
    icon_disabled: str
    icon_on_primary: str
    icon_on_primary_disabled: str
    icon_search: str
    icon_empty: str
    # CheckStateDelegate 自绘勾选框
    chk_bg_unchecked: str
    chk_bg_partial: str
    chk_border_unchecked: str
    chk_border_hover: str
    chk_partial_bar: str
    chk_mark: str
    # PlotCanvas 曲线画布
    plot_bg: str
    plot_lane_even: str
    plot_lane_odd: str
    plot_grid: str
    plot_border: str
    plot_axis_text: str
    plot_crosshair: str
    plot_select_fill: tuple[int, int, int, int]
    plot_select_stroke: str
    series_palette: tuple[str, ...]


LIGHT_PALETTE = ThemePalette(
    mode=LIGHT_MODE,
    canvas="#F4F5F7",
    surface="#FFFFFF",
    surface_header="#F9FAFB",
    control="#FFFFFF",
    hover="#EEF1F5",
    border="#E1E4E8",
    border_hover="#C5CCD6",
    text_primary="#2C323B",
    text_secondary="#555F6C",
    text_muted="#6B7482",
    accent="#2B6CB0",
    accent_hover="#3479C2",
    accent_pressed="#215792",
    accent_soft_bg="#EBF3FA",
    accent_soft_border="#B9D4EE",
    accent_soft_text="#1F568F",
    row_hover="#F3F6FA",
    row_selected="#E5EEF8",
    row_selected_inactive="#EDF2F7",
    success="#2F855A",
    warning="#C97A16",
    error="#D14348",
    icon_normal="#525C68",
    icon_active="#1F242B",
    icon_disabled="#B8C0CA",
    icon_on_primary="#FFFFFF",
    icon_on_primary_disabled="#BBD0E8",
    icon_search="#8B94A0",
    icon_empty="#A8B1BC",
    chk_bg_unchecked="#FFFFFF",
    chk_bg_partial="#EBF3FA",
    chk_border_unchecked="#BCC4CE",
    chk_border_hover="#2B6CB0",
    chk_partial_bar="#2B6CB0",
    chk_mark="#FFFFFF",
    plot_bg="#FAFBFC",
    plot_lane_even="#FFFFFF",
    plot_lane_odd="#F7F8FA",
    plot_grid="#DCE1E8",
    plot_border="#D3D9E2",
    plot_axis_text="#586270",
    plot_crosshair="#788392",
    plot_select_fill=(78, 121, 167, 36),
    plot_select_stroke="#2B6CB0",
    # Tableau 10 Classic 官方分析色板
    series_palette=(
        "#4E79A7", "#F28E2B", "#59A14F", "#E15759",
        "#76B7B2", "#D4A72C", "#B07AA1", "#E07B91",
        "#9C755F", "#6B7280", "#2E7D9B", "#7A9E3E",
    ),
)

DARK_PALETTE = ThemePalette(
    mode=DARK_MODE,
    canvas="#16191E",
    surface="#1E2229",
    surface_header="#22272F",
    control="#252B34",
    hover="#2D3440",
    border="#303744",
    border_hover="#454F61",
    text_primary="#E8ECEF",
    text_secondary="#A1ABB9",
    text_muted="#8590A0",
    accent="#4E89C5",
    accent_hover="#609AD6",
    accent_pressed="#3D76B0",
    accent_soft_bg="#1E2D3E",
    accent_soft_border="#324D6B",
    accent_soft_text="#9BC3EB",
    row_hover="#252B35",
    row_selected="#25364A",
    row_selected_inactive="#222E3D",
    success="#59B578",
    warning="#F29E4C",
    error="#EC6B6E",
    icon_normal="#AAB3C0",
    icon_active="#F3F6F9",
    icon_disabled="#505866",
    icon_on_primary="#FFFFFF",
    icon_on_primary_disabled="#88A4C4",
    icon_search="#76808F",
    icon_empty="#5A6372",
    chk_bg_unchecked="#232831",
    chk_bg_partial="#1E2D3E",
    chk_border_unchecked="#4E5868",
    chk_border_hover="#609AD6",
    chk_partial_bar="#7EB0E2",
    chk_mark="#FFFFFF",
    plot_bg="#16191E",
    plot_lane_even="#1B1F26",
    plot_lane_odd="#1F242C",
    plot_grid="#313947",
    plot_border="#3A4352",
    plot_axis_text="#9FA9B8",
    plot_crosshair="#838E9F",
    plot_select_fill=(78, 137, 197, 42),
    plot_select_stroke="#6FA6DE",
    # Tableau 10 暗底高对比校准版
    series_palette=(
        "#669BD1", "#F5A451", "#6EC064", "#EC7274",
        "#84CBC6", "#F2D66D", "#C593B7", "#F4A3B0",
        "#BA947E", "#9AA4B2", "#4EA6C6", "#9CD87E",
    ),
)

_PALETTES: dict[str, ThemePalette] = {
    DARK_MODE: DARK_PALETTE,
    LIGHT_MODE: LIGHT_PALETTE,
}

_CURRENT_MODE: str = DEFAULT_MODE


def get_mode() -> str:
    return _CURRENT_MODE


def set_mode(mode: str) -> ThemePalette:
    global _CURRENT_MODE
    normalized = str(mode or DEFAULT_MODE).strip().lower()
    _CURRENT_MODE = normalized if normalized in _PALETTES else DEFAULT_MODE
    return _PALETTES[_CURRENT_MODE]


def current() -> ThemePalette:
    return _PALETTES[_CURRENT_MODE]


def palette_for(mode: str | None) -> ThemePalette:
    key = str(mode or _CURRENT_MODE).strip().lower()
    return _PALETTES.get(key, LIGHT_PALETTE)


# --------------------------------------------------------------- 偏好持久化 --
def _prefs_path() -> Path | None:
    try:
        try:
            import presets as preset_store  # type: ignore
        except ImportError:
            from gui import presets as preset_store  # type: ignore
        return Path(preset_store.config_dir()) / "ui_prefs.v1"
    except Exception:  # noqa: BLE001
        return None


def load_ui_prefs() -> dict:
    """读取 UI 偏好（主题、上次目录、窗口尺寸与分栏位置等）；坏文件静默回落空 dict。"""
    path = _prefs_path()
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_ui_prefs(patch: dict) -> None:
    """合并并原子保存 UI 偏好字段；失败静默不影响运行。"""
    if not isinstance(patch, dict) or not patch:
        return
    path = _prefs_path()
    if path is None:
        return
    data = load_ui_prefs()
    data.update(patch)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def load_saved_mode() -> str:
    """读取上次保存的主题（默认 Tableau 经典浅色；支持环境变量 ``FBLF_THEME_MODE`` 覆盖）。"""
    env_mode = (os.environ.get("FBLF_THEME_MODE") or "").strip().lower()
    if env_mode in VALID_MODES:
        return env_mode
    data = load_ui_prefs()
    mode = str(data.get("theme") or "").strip().lower()
    return mode if mode in VALID_MODES else DEFAULT_MODE


def save_mode(mode: str) -> None:
    """原子保存当前主题模式（保留其它 UI 偏好字段）；失败静默不影响运行。"""
    if mode not in VALID_MODES:
        return
    save_ui_prefs({"theme": mode})


# ----------------------------------------------------------- 动效与工作区偏好 --
_REDUCE_MOTION_CACHE: bool | None = None


def _env_reduce_motion() -> bool | None:
    raw = os.environ.get("FBLF_REDUCE_MOTION")
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return None


def load_reduce_motion() -> bool:
    """读取减弱动画偏好（优先环境变量 ``FBLF_REDUCE_MOTION``，其次 ``ui_prefs.v1``），并刷新内存缓存。"""
    global _REDUCE_MOTION_CACHE
    env_val = _env_reduce_motion()
    if env_val is not None:
        _REDUCE_MOTION_CACHE = env_val
        return env_val
    data = load_ui_prefs()
    enabled = bool(data.get("reduce_motion", False))
    _REDUCE_MOTION_CACHE = enabled
    return enabled


def get_reduce_motion() -> bool:
    """快速读取减弱动画状态（优先环境变量；内存缓存命中时不读盘）。"""
    env_val = _env_reduce_motion()
    if env_val is not None:
        return env_val
    if _REDUCE_MOTION_CACHE is None:
        return load_reduce_motion()
    return _REDUCE_MOTION_CACHE


def set_reduce_motion(enabled: bool) -> None:
    """更新减弱动画的内存缓存（不写盘）。"""
    global _REDUCE_MOTION_CACHE
    _REDUCE_MOTION_CACHE = bool(enabled)


def save_reduce_motion(enabled: bool) -> None:
    """更新内存缓存并原子持久化减弱动画偏好。"""
    flag = bool(enabled)
    set_reduce_motion(flag)
    save_ui_prefs({"reduce_motion": flag})


def effective_duration(ms: int) -> int:
    """返回考虑减弱动画后的有效时长（ms）；减弱动画开启时恒为 0。"""
    if get_reduce_motion():
        return 0
    return max(0, int(ms))


def load_last_workspace() -> str:
    """读取上次使用的工作区模式（``preview`` 或 ``convert``）。"""
    data = load_ui_prefs()
    mode = str(data.get("workspace") or "").strip().lower()
    return mode if mode in VALID_WORKSPACES else DEFAULT_WORKSPACE


def save_last_workspace(mode: str) -> None:
    """原子保存当前工作区模式；非法值静默忽略。"""
    normalized = str(mode or "").strip().lower()
    if normalized not in VALID_WORKSPACES:
        return
    save_ui_prefs({"workspace": normalized})
