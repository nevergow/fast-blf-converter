#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台界面显示优化与 Windows 高分屏/标题栏/字体适配（``gui/platform_polish.py``）。

目标：让 Windows 10/11（含 125% / 150% / 175% 分数缩放与深/浅色双主题）具备与 macOS
一致的清晰度、字体排版层级与标题栏视觉融合，同时保持 macOS / Linux 原生体验不变。

仅依赖 Python 标准库与 ``PySide6.QtCore/QtGui/QtWidgets``，所有 Win32 DWM 调用在非
Windows 平台或受限环境下自动静默降级，不阻断启动，并支持在任意平台做单元测试。
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QWidget

try:
    import theme_tokens  # type: ignore
except ImportError:
    from gui import theme_tokens  # type: ignore

# Win32 DWM 窗口属性常量（Windows 10 1809+ / Windows 11）
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

#: Windows 优先使用 Segoe UI Variable / Segoe UI 绘制拉丁字符与数字，中文自然回落到 Microsoft YaHei UI，
#: 避免直接以 Microsoft YaHei UI 为首选导致的英文/数字偏窄与缺少中等字重问题。
WIN_UI_FONT_FAMILIES: tuple[str, ...] = (
    "Segoe UI Variable",
    "Segoe UI",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "PingFang SC",
)
MAC_UI_FONT_FAMILIES: tuple[str, ...] = (
    "PingFang SC",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "Segoe UI",
)

WIN_MONO_FONT_FAMILIES: tuple[str, ...] = (
    "Cascadia Mono",
    "Consolas",
    "JetBrains Mono",
    "Menlo",
    "Courier New",
)
MAC_MONO_FONT_FAMILIES: tuple[str, ...] = (
    "SF Mono",
    "Menlo",
    "Monaco",
    "JetBrains Mono",
    "Cascadia Mono",
    "Consolas",
    "Courier New",
)

_TITLEBAR_FILTER: _WindowsTitlebarFilter | None = None


def _effective_platform(platform: str | None = None) -> str:
    return (platform or sys.platform).lower()


def is_windows(platform: str | None = None) -> bool:
    return _effective_platform(platform) == "win32"


def ui_font_families(platform: str | None = None) -> tuple[str, ...]:
    """按目标平台返回 UI 字体候选顺序。"""
    return WIN_UI_FONT_FAMILIES if is_windows(platform) else MAC_UI_FONT_FAMILIES


def mono_font_families(platform: str | None = None) -> tuple[str, ...]:
    """按目标平台返回等宽字体候选顺序。"""
    return WIN_MONO_FONT_FAMILIES if is_windows(platform) else MAC_MONO_FONT_FAMILIES


def configure_high_dpi_before_app(platform: str | None = None) -> bool:
    """在创建 ``QApplication`` 前配置分数 DPI 透传，避免 Windows 125%/150%/175% 缩放模糊。"""
    if not is_windows(platform):
        return False
    if QApplication.instance() is not None:
        return False
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        return True
    except Exception:  # noqa: BLE001 - 非致命
        return False


def configure_app_font(font: QFont, platform: str | None = None) -> QFont:
    """为应用默认字体应用抗锯齿与平台适配的微调策略（不破坏原对象引用）。"""
    font.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality
    )
    if is_windows(platform):
        # DirectWrite 在 100%~175% 缩放下采用 PreferVerticalHinting 可显著改善水平字距
        # 与中英混排锯齿感，同时保持横笔画清晰；9.75pt @ 96dpi ≈ 13px，与 theme.qss 一致。
        font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
        if font.pixelSize() <= 0 and font.pointSizeF() <= 9.2:
            font.setPointSizeF(9.75)
    return font


def build_app_palette(mode: str | None = None) -> QPalette:
    """构造与当前 ThemePalette 严格对齐的 Fusion ``QPalette``。

    防止 Windows Fusion 风格在菜单、滚动条、占位符、高亮选中与未覆写控件上露出
    默认灰/蓝原生底色或启动闪白。
    """
    pal = theme_tokens.palette_for(mode)
    qpal = QPalette()

    c_canvas = QColor(pal.canvas)
    c_surface = QColor(pal.surface)
    c_header = QColor(pal.surface_header)
    c_control = QColor(pal.control)
    c_border = QColor(pal.border)
    c_text = QColor(pal.text_primary)
    c_text_sec = QColor(pal.text_secondary)
    c_text_muted = QColor(pal.text_muted)
    c_accent = QColor(pal.accent)
    c_on_accent = QColor(pal.icon_on_primary)

    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        qpal.setColor(group, QPalette.ColorRole.Window, c_canvas)
        qpal.setColor(group, QPalette.ColorRole.WindowText, c_text)
        qpal.setColor(group, QPalette.ColorRole.Base, c_surface)
        qpal.setColor(group, QPalette.ColorRole.AlternateBase, c_header)
        qpal.setColor(group, QPalette.ColorRole.ToolTipBase, c_header)
        qpal.setColor(group, QPalette.ColorRole.ToolTipText, c_text)
        qpal.setColor(group, QPalette.ColorRole.Text, c_text)
        qpal.setColor(group, QPalette.ColorRole.Button, c_control)
        qpal.setColor(group, QPalette.ColorRole.ButtonText, c_text)
        qpal.setColor(group, QPalette.ColorRole.BrightText, c_on_accent)
        qpal.setColor(group, QPalette.ColorRole.Link, c_accent)
        qpal.setColor(group, QPalette.ColorRole.Highlight, c_accent)
        qpal.setColor(group, QPalette.ColorRole.HighlightedText, c_on_accent)
        qpal.setColor(group, QPalette.ColorRole.Mid, c_border)
        qpal.setColor(group, QPalette.ColorRole.Dark, c_border)
        qpal.setColor(group, QPalette.ColorRole.PlaceholderText, c_text_muted)

    qpal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c_text_muted)
    qpal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c_text_muted)
    qpal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c_text_muted)
    qpal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, c_border)
    qpal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.HighlightedText, c_text_sec)
    return qpal


def apply_app_palette(app: QApplication, mode: str | None = None) -> None:
    """将双主题 ``QPalette`` 同步到 ``QApplication``。"""
    app.setPalette(build_app_palette(mode))


def hex_to_colorref(hex_color: str) -> int:
    """将 ``#RRGGBB`` 转为 Win32 ``COLORREF``（``0x00BBGGRR``）。"""
    c = QColor(hex_color)
    if not c.isValid():
        return 0
    return (c.blue() << 16) | (c.green() << 8) | c.red()


def _windows_dwmapi() -> Any | None:
    if not is_windows():
        return None
    try:
        return ctypes.windll.dwmapi  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return None


def apply_windows_titlebar_theme(
    widget: QWidget,
    mode: str | None = None,
    *,
    dwmapi: Any | None = None,
    platform: str | None = None,
) -> bool:
    """同步 Windows 10/11 原生标题栏深浅模式及 Win11 标题栏/边框底色。

    非 Windows 平台（除非测试显式传入 ``dwmapi`` + ``platform="win32"``）直接返回 ``False``。
    """
    if not is_windows(platform):
        return False
    if widget is None or not widget.isWindow():
        return False
    flags = widget.windowFlags()
    if bool(flags & Qt.WindowType.FramelessWindowHint):
        return False
    dll = dwmapi if dwmapi is not None else _windows_dwmapi()
    if dll is None:
        return False
    try:
        hwnd = int(widget.winId())
    except Exception:  # noqa: BLE001
        return False
    if hwnd == 0:
        return False

    pal = theme_tokens.palette_for(mode)
    dark_val = ctypes.c_int(1 if pal.mode == theme_tokens.DARK_MODE else 0)
    applied = False
    try:
        hr = dll.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(dark_val),
            ctypes.c_uint(ctypes.sizeof(dark_val)),
        )
        if hr == 0:
            applied = True
        else:
            hr_old = dll.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1),
                ctypes.byref(dark_val),
                ctypes.c_uint(ctypes.sizeof(dark_val)),
            )
            applied = hr_old == 0
    except Exception:  # noqa: BLE001
        return False

    # Windows 11 (22000+) 扩展：让标题栏底色/文字色/外框色与工作台顶栏无缝衔接；Win10 自动忽略非 0 返回。
    for attr, color_hex in (
        (DWMWA_CAPTION_COLOR, pal.surface_header),
        (DWMWA_TEXT_COLOR, pal.text_primary),
        (DWMWA_BORDER_COLOR, pal.border),
    ):
        try:
            cref = ctypes.c_uint(hex_to_colorref(color_hex))
            dll.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(cref),
                ctypes.c_uint(ctypes.sizeof(cref)),
            )
        except Exception:  # noqa: BLE001
            pass
    return applied


class _WindowsTitlebarFilter(QObject):
    """全局事件过滤器：任意顶层窗口首次显示或句柄重建时自动同步 Windows 标题栏主题。"""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype in (QEvent.Type.Show, QEvent.Type.WinIdChange) and isinstance(watched, QWidget):
            if watched.isWindow():
                apply_windows_titlebar_theme(watched, theme_tokens.get_mode())
        return False


def install_windows_window_polish(app: QApplication, platform: str | None = None) -> bool:
    """为 Windows 应用安装全局标题栏同步过滤器（幂等）。"""
    global _TITLEBAR_FILTER
    if not is_windows(platform):
        return False
    if _TITLEBAR_FILTER is None:
        _TITLEBAR_FILTER = _WindowsTitlebarFilter(app)
        app.installEventFilter(_TITLEBAR_FILTER)
    return True


def refresh_all_windows_titlebar(
    app: QApplication,
    mode: str | None = None,
    *,
    dwmapi: Any | None = None,
    platform: str | None = None,
) -> int:
    """刷新当前应用所有已创建顶层窗口的 Windows 标题栏配色，返回成功数量。"""
    if not is_windows(platform):
        return 0
    count = 0
    for w in app.topLevelWidgets():
        if w.isWindow() and not w.isHidden():
            if apply_windows_titlebar_theme(w, mode, dwmapi=dwmapi, platform=platform):
                count += 1
    return count


def windows_qss_overlay(mode: str | None = None, platform: str | None = None) -> str:
    """返回仅在 Windows 上追加的精修 QSS（改善 DirectWrite 字重、菜单/下拉/表格与滚动条观感）。"""
    if not is_windows(platform):
        return ""
    pal = theme_tokens.palette_for(mode)
    # 1. Microsoft YaHei UI 缺少 500 Medium 字重，标题类控件显式使用 600 以还原 macOS PingFang Medium 的层级；
    # 2. Windows 菜单/下拉/列表项补充呼吸感与清晰 1px 边界，消除 Fusion 偏紧凑/发灰感；
    # 3. 表格与树头、Tooltip 与按钮焦点保持克制高质感。
    return (
        "\n/* === Windows Display Polish Overlay (platform_polish.py) === */\n"
        f"QLabel#panelTitle, QLabel#dockDrawerTitle {{ font-weight: 600; }}\n"
        f"QLabel#fieldLabel {{ font-weight: 600; }}\n"
        f"QMenu {{ background-color: {pal.surface}; color: {pal.text_primary}; "
        f"border: 1px solid {pal.border_hover}; border-radius: 6px; padding: 4px; }}\n"
        f"QMenu::item {{ padding: 6px 24px 6px 12px; border-radius: 4px; margin: 1px 0; }}\n"
        f"QMenu::item:selected {{ background-color: {pal.hover}; color: {pal.text_primary}; }}\n"
        f"QMenu::separator {{ height: 1px; background: {pal.border}; margin: 4px 8px; }}\n"
        f"QComboBox QAbstractItemView {{ background-color: {pal.surface}; color: {pal.text_primary}; "
        f"border: 1px solid {pal.border_hover}; selection-background-color: {pal.row_selected}; "
        f"selection-color: {pal.text_primary}; outline: 0; padding: 3px; }}\n"
        f"QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 3px 8px; }}\n"
        f"QHeaderView::section {{ font-weight: 600; padding: 4px 8px; }}\n"
        f"QToolTip {{ background-color: {pal.surface_header}; color: {pal.text_primary}; "
        f"border: 1px solid {pal.border_hover}; border-radius: 5px; padding: 6px 10px; }}\n"
        f"QScrollBar:vertical {{ width: 9px; background: transparent; margin: 2px 1px; }}\n"
        f"QScrollBar::handle:vertical {{ background: {pal.border_hover}; border-radius: 4px; min-height: 28px; }}\n"
        f"QScrollBar::handle:vertical:hover {{ background: {pal.text_muted}; }}\n"
        f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}\n"
        f"QScrollBar:horizontal {{ height: 9px; background: transparent; margin: 1px 2px; }}\n"
        f"QScrollBar::handle:horizontal {{ background: {pal.border_hover}; border-radius: 4px; min-width: 28px; }}\n"
        f"QScrollBar::handle:horizontal:hover {{ background: {pal.text_muted}; }}\n"
        f"QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}\n"
    )


class _CornerResizeGrip(QWidget):
    """无边框浮层右下角可拖拽调尺寸手柄，兼顾视觉提示与稳定缩放体验。"""

    resized = Signal()

    def __init__(self, target: QWidget) -> None:
        super().__init__(target)
        self._target = target
        self.setObjectName("framelessCornerGrip")
        self.setFixedSize(14, 14)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setToolTip("拖动调整窗口大小")
        self._dragging = False
        self._start_global = QPoint()
        self._start_geo = QRect()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_global = event.globalPosition().toPoint()
            self._start_geo = self._target.geometry()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._start_global
            new_w = max(
                self._target.minimumWidth(),
                min(self._target.maximumWidth(), self._start_geo.width() + delta.x()),
            )
            new_h = max(
                self._target.minimumHeight(),
                min(self._target.maximumHeight(), self._start_geo.height() + delta.y()),
            )
            self._target.resize(new_w, new_h)
            self.resized.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.resized.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(pal.text_muted), 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        w, h = self.width(), self.height()
        painter.drawLine(w - 3, h - 7, w - 7, h - 3)
        painter.drawLine(w - 3, h - 11, w - 11, h - 3)
        painter.end()


class FramelessResizeController(QObject):
    """为无边框浮层 / 弹出窗口赋予八方向边缘拖拽缩放 + 右下角可视手柄能力。"""

    BORDER = 6

    def __init__(self, target: QWidget, *, on_resized=None) -> None:
        super().__init__(target)
        self._target = target
        self._on_resized = on_resized
        self._edges: int = 0
        self._resizing: bool = False
        self._start_global = QPoint()
        self._start_geo = QRect()
        target.setMouseTracking(True)
        target.installEventFilter(self)
        self._grip = _CornerResizeGrip(target)
        self._grip.resized.connect(self._notify_resized)
        self._reposition_grip()

    @property
    def grip(self) -> QWidget:
        return self._grip

    def is_resizing(self) -> bool:
        return self._resizing

    def hit_edges(self, pos: QPoint) -> int:
        """返回位掩码：1=左 2=右 4=上 8=下。"""
        r = self._target.rect()
        b = self.BORDER
        mask = 0
        if pos.x() <= b:
            mask |= 1
        elif pos.x() >= r.width() - b:
            mask |= 2
        if pos.y() <= b:
            mask |= 4
        elif pos.y() >= r.height() - b:
            mask |= 8
        return mask

    @staticmethod
    def _cursor_for_edges(edges: int) -> Qt.CursorShape | None:
        if edges in (1 | 4, 2 | 8):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (2 | 4, 1 | 8):
            return Qt.CursorShape.SizeBDiagCursor
        if edges in (1, 2):
            return Qt.CursorShape.SizeHorCursor
        if edges in (4, 8):
            return Qt.CursorShape.SizeVerCursor
        return None

    def _reposition_grip(self) -> None:
        w, h = self._target.width(), self._target.height()
        gw, gh = self._grip.width(), self._grip.height()
        self._grip.move(max(0, w - gw - 2), max(0, h - gh - 2))
        self._grip.raise_()

    def _notify_resized(self) -> None:
        if callable(self._on_resized):
            self._on_resized()

    def _apply_resize(self, global_pos: QPoint) -> None:
        delta = global_pos - self._start_global
        geo = QRect(self._start_geo)
        min_w = max(120, self._target.minimumWidth())
        max_w = max(min_w, self._target.maximumWidth())
        min_h = max(80, self._target.minimumHeight())
        max_h = max(min_h, self._target.maximumHeight())

        if self._edges & 2:  # right
            new_w = max(min_w, min(max_w, self._start_geo.width() + delta.x()))
            geo.setWidth(new_w)
        elif self._edges & 1:  # left
            new_w = max(min_w, min(max_w, self._start_geo.width() - delta.x()))
            geo.setLeft(self._start_geo.right() - new_w + 1)

        if self._edges & 8:  # bottom
            new_h = max(min_h, min(max_h, self._start_geo.height() + delta.y()))
            geo.setHeight(new_h)
        elif self._edges & 4:  # top
            new_h = max(min_h, min(max_h, self._start_geo.height() - delta.y()))
            geo.setTop(self._start_geo.bottom() - new_h + 1)

        self._target.setGeometry(geo)
        self._notify_resized()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is not self._target:
            return False
        etype = event.type()
        if etype in (QEvent.Type.Resize, QEvent.Type.Show):
            self._reposition_grip()
            return False
        if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            edges = self.hit_edges(pos)
            if edges:
                self._edges = edges
                self._resizing = True
                self._start_global = event.globalPosition().toPoint()
                self._start_geo = self._target.geometry()
                event.accept()
                return True
        elif etype == QEvent.Type.MouseMove:
            if self._resizing and (event.buttons() & Qt.MouseButton.LeftButton):
                self._apply_resize(event.globalPosition().toPoint())
                event.accept()
                return True
            edges = self.hit_edges(event.position().toPoint())
            cur = self._cursor_for_edges(edges)
            if cur is not None:
                self._target.setCursor(cur)
            else:
                self._target.unsetCursor()
        elif etype == QEvent.Type.MouseButtonRelease and self._resizing:
            if event.button() == Qt.MouseButton.LeftButton:
                self._resizing = False
                self._edges = 0
                self._target.unsetCursor()
                self._notify_resized()
                event.accept()
                return True
        elif etype == QEvent.Type.Leave and not self._resizing:
            self._target.unsetCursor()
        return False
