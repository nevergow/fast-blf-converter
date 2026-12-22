#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题样式、字体探测、应用图标与冻结态资源路径解析（``gui/theme_loader.py``）。

统一适配开发态与 PyInstaller 冻结态资源根目录，并提供按模式缓存的 QSS / 图标加载能力。
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QFont, QFontDatabase, QIcon
from PySide6.QtWidgets import QApplication

try:
    import icons as ui_icons  # type: ignore
    import platform_polish  # type: ignore
    import theme_tokens  # type: ignore
    from log_setup import LOGGER_NAME  # type: ignore
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import platform_polish  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.log_setup import LOGGER_NAME  # type: ignore

logger = logging.getLogger(LOGGER_NAME)

APP_ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
WINDOWS_APP_USER_MODEL_ID = "FastBLFConverter.Desktop"

_APP_ICON_CACHE: dict[str, QIcon] = {}
_FONT_FAMILIES_CACHE: set[str] | None = None
_THEME_QSS_CACHE: dict[str, str] = {}

#: UI 字体候选：Windows 优先 Segoe UI Variable / Segoe UI（拉丁+数字清晰，中文自然回落 YaHei UI），macOS 优先 PingFang SC。
UI_FONT_FAMILIES = platform_polish.ui_font_families()
#: 等宽字体候选：Windows 优先 Cascadia Mono / Consolas，macOS 优先 SF Mono / Menlo。
MONO_FONT_FAMILIES = platform_polish.mono_font_families()
#: theme.qss 里的全局字体声明（加载时会被替换成本机可用的族，见 load_theme）。
THEME_FONT_DECL = ('font-family: "Microsoft YaHei UI", "Microsoft YaHei", '
                   '"PingFang SC", "Segoe UI", sans-serif;')
#: theme.qss 里进度区的等宽字体声明（加载时同样替换成本机可用的族）。
THEME_MONO_DECL = ('font-family: "Consolas", "Cascadia Mono", "Menlo", "Courier New", '
                   'monospace;')


def _resource_roots() -> list[Path]:
    """返回只读资源的候选根目录（冻结态优先，开发态兜底）。

    * 冻结态（PyInstaller onedir）：可执行文件同级目录优先（绿色包在该处复制了一份
      可手工改的 ``gui/theme.qss``），其次 ``sys._MEIPASS``（onedir 下即 ``_internal``，
      spec 的 datas 落点），最后同级 ``_internal`` 目录，以兼容不同 PyInstaller 版本。
    * 开发态：本文件所在目录（``gui/``）与当前工作目录。
    """
    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for candidate in (exe_dir, getattr(sys, "_MEIPASS", None), exe_dir / "_internal"):
            if candidate:
                path = Path(candidate)
                if path not in roots:
                    roots.append(path)
    for candidate in (Path(__file__).resolve().parent, Path.cwd()):
        if candidate not in roots:
            roots.append(candidate)
    return roots


def resolve_theme_path(mode: str | None = None) -> Path:
    """定位对应主题的 QSS：``FBLF_THEME`` 环境变量 > 资源根 ``gui/theme[_light].qss``。"""
    override = os.environ.get("FBLF_THEME")
    active = (mode or theme_tokens.get_mode()).strip().lower()
    filename = "theme_light.qss" if active == theme_tokens.LIGHT_MODE else "theme.qss"
    candidates: list[Path] = []
    if override and active == theme_tokens.DARK_MODE:
        candidates.append(Path(override).expanduser())
    for root in _resource_roots():
        candidates.append(root / "gui" / filename)  # spec datas 目标目录
        candidates.append(root / filename)          # 扁平布局兜底
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


THEME_PATH = resolve_theme_path(theme_tokens.DARK_MODE)


def resolve_icon_path() -> Path:
    """定位窗口图标 ``gui/assets/icon.png``：``FBLF_ICON`` 环境变量 > 资源根下 ``gui/assets``。

    与 :func:`resolve_theme_path` 共用 :func:`_resource_roots`：spec 的 ``datas`` 把
    ``gui/assets`` 原样放进产物的 ``gui/assets``，所以开发态与冻结态的**相对路径一致**，
    不需要分支。``gui/assets/icon.png`` 由 ``scripts/make_icons.py`` 从设计稿生成，是
    唯一图标源（.ico / .icns 是同一次生成的派生物）。
    """
    override = os.environ.get("FBLF_ICON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    for root in _resource_roots():
        candidates.append(root / "gui" / "assets" / "icon.png")  # spec datas 目标目录
        candidates.append(root / "assets" / "icon.png")         # 扁平布局兜底
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


ICON_PATH = resolve_icon_path()


def _set_windows_app_user_model_id() -> None:
    """在 Windows 上注册独立 AppUserModelID，避免任务栏图标被归并或缓存错乱。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            WINDOWS_APP_USER_MODEL_ID
        )
    except Exception:  # noqa: BLE001 - 非致命，绝不阻断启动
        pass


def _cached_font_families() -> set[str]:
    """缓存本机字体族集合，避免每次切换主题反复查询 QFontDatabase。"""
    global _FONT_FAMILIES_CACHE
    if QApplication.instance() is None:
        return set()
    if _FONT_FAMILIES_CACHE is None:
        _FONT_FAMILIES_CACHE = set(QFontDatabase.families())
    return _FONT_FAMILIES_CACHE


def apply_app_icon(app: QApplication, *, theme_mode: str | None = None) -> bool:
    """设应用图标（逐尺寸注册 16~512px 精确像素专稿，并按浅/深色主题自动切换），返回是否加载成功。

    图标缺失只记日志不抛：它影响观感不影响功能，绝不该拦住启动。
    """
    mode = (theme_mode or theme_tokens.get_mode()).strip().lower()
    use_light = mode == theme_tokens.LIGHT_MODE
    cache_key = f"{mode}:{os.environ.get('FBLF_ICON', '')}"
    cached = _APP_ICON_CACHE.get(cache_key)
    if cached is not None and not cached.isNull():
        app.setWindowIcon(cached)
        return True
    icon = QIcon()
    loaded_sizes: list[int] = []
    override = os.environ.get("FBLF_ICON")
    if not override:
        base_dir = ICON_PATH.parent
        preferred_dir = base_dir / ("icons_light" if use_light else "icons")
        preferred_png = base_dir / ("icon_light.png" if use_light else "icon.png")
        preferred_ico = base_dir / ("icon_light.ico" if use_light else "icon.ico")

        sizes_dir = preferred_dir if preferred_dir.is_dir() else (base_dir / "icons")
        main_png = preferred_png if preferred_png.is_file() else ICON_PATH
        ico_path = preferred_ico if preferred_ico.is_file() else (base_dir / "icon.ico")

        if sizes_dir.is_dir():
            for size in APP_ICON_SIZES:
                candidate = sizes_dir / f"icon_{size}.png"
                if candidate.is_file():
                    icon.addFile(str(candidate), QSize(size, size))
                    loaded_sizes.append(size)
        if main_png.is_file():
            icon.addFile(str(main_png), QSize(512, 512))
            loaded_sizes.append(512)
        if icon.isNull() and ico_path.is_file():
            icon = QIcon(str(ico_path))
    else:
        icon = QIcon(str(ICON_PATH))

    if icon.isNull():
        logger.warning("[GUI] 未能加载窗口图标 %s（不影响启动）", ICON_PATH)
        return False
    _APP_ICON_CACHE[cache_key] = icon
    app.setWindowIcon(icon)
    if loaded_sizes:
        logger.info("[GUI] 多尺寸窗口图标已加载（%s）：%s（%s px）",
                    "light" if use_light else "dark",
                    ICON_PATH.parent, ",".join(str(s) for s in loaded_sizes))
    else:
        logger.info("[GUI] 窗口图标已加载：%s", ICON_PATH)
    return True


def _resolve_font_family() -> str | None:
    """返回本机真实存在的第一个 UI 字体族（都没有则 None）。"""
    available = _cached_font_families()
    return next((family for family in UI_FONT_FAMILIES if family in available), None)


def _resolve_mono_family() -> str | None:
    """返回本机真实存在的第一个等宽字体族（都没有则 None）。"""
    available = _cached_font_families()
    return next((family for family in MONO_FONT_FAMILIES if family in available), None)


def _runtime_font_decl() -> str | None:
    """只保留本机真实存在的字体族，避免 Qt 打印 ``missing font family`` 警告。"""
    available = _cached_font_families()
    families = [f'"{family}"' for family in UI_FONT_FAMILIES if family in available]
    if not families:  # 一个都没有：保持 theme.qss 原样，交给 Qt 自行替换
        return None
    return "font-family: " + ", ".join(families) + ";"


def _runtime_mono_decl() -> str | None:
    """进度区等宽字体的本机可用族声明（避免 ``missing font family`` 警告）。"""
    available = _cached_font_families()
    families = [f'"{family}"' for family in MONO_FONT_FAMILIES if family in available]
    if not families:
        return None
    return "font-family: " + ", ".join(families) + ", monospace;"


def mono_font_family() -> str:
    """返回本机首选等宽字体族名（供 QPainter / 委托绘制数值时跨平台统一使用）。"""
    return _resolve_mono_family() or (
        "Consolas" if platform_polish.is_windows() else "Menlo"
    )


def _ui_font() -> QFont:
    """挑一个本机真实存在的 UI 字体，避免 ``missing font family`` 警告。"""
    family = _resolve_font_family()
    if family:
        font = QFont(family, 9)
    else:
        font = QFont()
        font.setPointSize(9)
    return platform_polish.configure_app_font(font)


def _mono_font() -> QFont:
    """进度区右侧百分比/耗时的等宽字体（本机不存在候选时退回系统固定字体）。"""
    family = _resolve_mono_family()
    font = QFont(family, 9) if family else QFontDatabase.systemFont(
        QFontDatabase.SystemFont.FixedFont)
    font.setPointSize(9)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality
    )
    return font


def _resolve_ui_assets_dir(mode: str | None = None) -> Path | None:
    """定位 ``gui/assets/ui/<mode>/``（供 QSS ``url(assets/ui/...)`` 加载对应主题的 @2x 指示器）。"""
    active = (mode or theme_tokens.get_mode()).strip().lower()
    for root in _resource_roots():
        for candidate in (root / "gui" / "assets" / "ui" / active,
                          root / "assets" / "ui" / active):
            if candidate.is_dir():
                return candidate
    for fallback in (Path(__file__).resolve().parent / "assets" / "ui",
                     Path(tempfile.gettempdir()) / "fast_blf_ui_assets"):
        try:
            return ui_icons.ensure_ui_indicator_assets(fallback, mode=active)
        except OSError:
            continue
    return None


def load_theme(app: QApplication, mode: str | None = None) -> None:
    """加载指定模式（dark / light）的 QSS 主题（结果按模式内存缓存，切换零磁盘 IO）。"""
    requested = (mode or theme_tokens.get_mode()).strip().lower()
    if requested not in theme_tokens.VALID_MODES:
        requested = theme_tokens.DEFAULT_MODE
    cached_qss = _THEME_QSS_CACHE.get(requested)
    if cached_qss is not None:
        theme_tokens.set_mode(requested)
        platform_polish.apply_app_palette(app, requested)
        app.setStyleSheet(cached_qss)
        platform_polish.refresh_all_windows_titlebar(app, requested)
        return
    theme_path = resolve_theme_path(requested)
    try:
        stylesheet = theme_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("[GUI] 未能加载主题 %s：%s", theme_path, exc)
        return
    active = theme_tokens.set_mode(requested).mode
    stylesheet = stylesheet.replace(THEME_FONT_DECL,
                                    _runtime_font_decl() or THEME_FONT_DECL)
    stylesheet = stylesheet.replace(THEME_MONO_DECL,
                                    _runtime_mono_decl() or THEME_MONO_DECL)
    ui_assets = _resolve_ui_assets_dir(active)
    if ui_assets is not None:
        assets_posix = ui_assets.resolve().as_posix()
        stylesheet = stylesheet.replace("url(assets/ui/", f"url({assets_posix}/")
    win_overlay = platform_polish.windows_qss_overlay(active)
    if win_overlay:
        stylesheet = stylesheet + win_overlay
    _THEME_QSS_CACHE[active] = stylesheet
    platform_polish.apply_app_palette(app, active)
    app.setStyleSheet(stylesheet)
    platform_polish.refresh_all_windows_titlebar(app, active)
