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
    canvas="#F3F1EC",
    surface="#FFFFFF",
    surface_header="#F6F4EF",
    control="#FFFFFF",
    hover="#EAE7DF",
    border="#E4E1D9",
    border_hover="#CEC9BE",
    text_primary="#1C1B19",
    text_secondary="#5A5751",
    text_muted="#8A857C",
    accent="#245B7A",
    accent_hover="#1D4B65",
    accent_pressed="#163A4E",
    accent_soft_bg="#E9F0F4",
    accent_soft_border="#B7CEDB",
    accent_soft_text="#1B4760",
    row_hover="#F3F1EC",
    row_selected="#EAE7DF",
    row_selected_inactive="#EFECE5",
    success="#2E6F56",
    warning="#C24D2C",
    error="#B83B2A",
    icon_normal="#5A5751",
    icon_active="#1C1B19",
    icon_disabled="#BEB9AF",
    icon_on_primary="#FCFBF9",
    icon_on_primary_disabled="#B8B4AC",
    icon_search="#8A857C",
    icon_empty="#A8A399",
    chk_bg_unchecked="#FFFFFF",
    chk_bg_partial="#EAE7DF",
    chk_border_unchecked="#B9B4A9",
    chk_border_hover="#1C1B19",
    chk_partial_bar="#1C1B19",
    chk_mark="#FCFBF9",
    plot_bg="#FCFBF9",
    plot_lane_even="#FCFBF9",
    plot_lane_odd="#F8F7F3",
    plot_grid="#EFECE6",
    plot_border="#E4E1D9",
    plot_axis_text="#6E6A63",
    plot_crosshair="#8A857C",
    plot_select_fill=(36, 91, 122, 24),
    plot_select_stroke="#245B7A",
    # Swiss Instrument 精密绘图色板
    series_palette=(
        "#245B7A", "#C24D2C", "#2E6F56", "#73486E",
        "#B58428", "#4B6B7C", "#9E5347", "#3D7A6E",
        "#7D6652", "#596069", "#2A6B8F", "#6B7F3D",
    ),
)

DARK_PALETTE = ThemePalette(
    mode=DARK_MODE,
    canvas="#181816",
    surface="#1E1E1C",
    surface_header="#222220",
    control="#252522",
    hover="#2E2D2A",
    border="#2D2C29",
    border_hover="#43413C",
    text_primary="#ECEAE4",
    text_secondary="#A39F97",
    text_muted="#78746C",
    accent="#D4724E",
    accent_hover="#DF8260",
    accent_pressed="#BC603E",
    accent_soft_bg="#2B211C",
    accent_soft_border="#593B2F",
    accent_soft_text="#E89A7B",
    row_hover="#242421",
    row_selected="#2B2A27",
    row_selected_inactive="#242320",
    success="#6CA58B",
    warning="#D49A4E",
    error="#D8655B",
    icon_normal="#A39F97",
    icon_active="#ECEAE4",
    icon_disabled="#4E4C46",
    icon_on_primary="#181816",
    icon_on_primary_disabled="#6E6B64",
    icon_search="#78746C",
    icon_empty="#5A5852",
    chk_bg_unchecked="#222220",
    chk_bg_partial="#2E2A26",
    chk_border_unchecked="#4E4C46",
    chk_border_hover="#ECEAE4",
    chk_partial_bar="#ECEAE4",
    chk_mark="#181816",
    plot_bg="#141413",
    plot_lane_even="#141413",
    plot_lane_odd="#171715",
    plot_grid="#21201E",
    plot_border="#2A2926",
    plot_axis_text="#8D8980",
    plot_crosshair="#78746C",
    plot_select_fill=(107, 158, 184, 34),
    plot_select_stroke="#6B9EB8",
    # Anodized Charcoal 暗底校准色板
    series_palette=(
        "#6B9EB8", "#D4724E", "#6CA58B", "#B48EA6",
        "#CBA154", "#7BB5AE", "#CC7872", "#88A874",
        "#AD937B", "#98948C", "#5E92B5", "#A5B56E",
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
