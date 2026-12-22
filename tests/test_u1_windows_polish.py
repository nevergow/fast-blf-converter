#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""U1 Windows 显示与跨平台视觉优化单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from gui import platform_polish, theme_loader, theme_tokens


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_font_family_priority_by_platform():
    _app()
    win_ui = platform_polish.ui_font_families("win32")
    mac_ui = platform_polish.ui_font_families("darwin")
    assert win_ui[0].startswith("Segoe UI")
    assert "Microsoft YaHei UI" in win_ui
    assert mac_ui[0] == "PingFang SC"

    win_mono = platform_polish.mono_font_families("win32")
    mac_mono = platform_polish.mono_font_families("darwin")
    assert "Cascadia Mono" in win_mono and "Consolas" in win_mono
    assert "SF Mono" in mac_mono and "Menlo" in mac_mono
    assert theme_loader.mono_font_family() != ""


def test_configure_app_font_windows_vs_mac():
    _app()
    f_win = QFont("Segoe UI", 9)
    platform_polish.configure_app_font(f_win, platform="win32")
    assert f_win.hintingPreference() == QFont.HintingPreference.PreferVerticalHinting
    assert f_win.pointSizeF() >= 9.5

    f_mac = QFont("PingFang SC", 9)
    platform_polish.configure_app_font(f_mac, platform="darwin")
    assert f_mac.pointSizeF() == 9.0


def test_build_app_palette_matches_dark_and_light_tokens():
    _app()
    for mode in (theme_tokens.LIGHT_MODE, theme_tokens.DARK_MODE):
        pal = theme_tokens.palette_for(mode)
        qpal = platform_polish.build_app_palette(mode)
        assert qpal.color(QPalette.ColorRole.Window) == QColor(pal.canvas)
        assert qpal.color(QPalette.ColorRole.Base) == QColor(pal.surface)
        assert qpal.color(QPalette.ColorRole.WindowText) == QColor(pal.text_primary)
        assert qpal.color(QPalette.ColorRole.Highlight) == QColor(pal.accent)


def test_hex_to_colorref_bgr_order():
    assert platform_polish.hex_to_colorref("#123456") == 0x563412
    assert platform_polish.hex_to_colorref("#F6F4EF") == 0xEFF4F6
    assert platform_polish.hex_to_colorref("invalid") == 0


def test_windows_titlebar_theme_dwm_calls_and_fallback():
    _app()
    w = QWidget()
    w.setWindowFlag(Qt.WindowType.Window, True)

    calls: list[tuple[int, int]] = []

    class FakeDwm:
        def __init__(self, fail_attr_20: bool = False):
            self.fail_attr_20 = fail_attr_20

        def DwmSetWindowAttribute(self, hwnd, attr, val_ptr, size):  # noqa: N802
            attr_id = int(attr.value)
            # 读取 ctypes 指针里的 32-bit 值
            raw = int(val_ptr._obj.value)
            calls.append((attr_id, raw))
            if self.fail_attr_20 and attr_id == platform_polish.DWMWA_USE_IMMERSIVE_DARK_MODE:
                return 1
            return 0

    # Win11 深色主题
    assert platform_polish.apply_windows_titlebar_theme(
        w, theme_tokens.DARK_MODE, dwmapi=FakeDwm(), platform="win32"
    )
    attrs = dict(calls)
    assert attrs[platform_polish.DWMWA_USE_IMMERSIVE_DARK_MODE] == 1
    assert attrs[platform_polish.DWMWA_CAPTION_COLOR] == platform_polish.hex_to_colorref(
        theme_tokens.DARK_PALETTE.surface_header
    )
    assert attrs[platform_polish.DWMWA_TEXT_COLOR] == platform_polish.hex_to_colorref(
        theme_tokens.DARK_PALETTE.text_primary
    )
    assert attrs[platform_polish.DWMWA_BORDER_COLOR] == platform_polish.hex_to_colorref(
        theme_tokens.DARK_PALETTE.border
    )

    # Win10 老版本 attr 20 返回失败 -> 回落到 attr 19
    calls.clear()
    assert platform_polish.apply_windows_titlebar_theme(
        w, theme_tokens.LIGHT_MODE, dwmapi=FakeDwm(fail_attr_20=True), platform="win32"
    )
    attr_ids = [c[0] for c in calls]
    assert platform_polish.DWMWA_USE_IMMERSIVE_DARK_MODE in attr_ids
    assert platform_polish.DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 in attr_ids

    # 非 Windows 平台静默跳过
    calls.clear()
    assert not platform_polish.apply_windows_titlebar_theme(
        w, theme_tokens.DARK_MODE, dwmapi=FakeDwm(), platform="darwin"
    )
    assert calls == []

    # 无边框弹出窗口跳过
    frameless = QWidget()
    frameless.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    assert not platform_polish.apply_windows_titlebar_theme(
        frameless, theme_tokens.DARK_MODE, dwmapi=FakeDwm(), platform="win32"
    )


def test_windows_qss_overlay_only_on_win32():
    assert platform_polish.windows_qss_overlay(theme_tokens.LIGHT_MODE, platform="darwin") == ""
    qss_light = platform_polish.windows_qss_overlay(theme_tokens.LIGHT_MODE, platform="win32")
    qss_dark = platform_polish.windows_qss_overlay(theme_tokens.DARK_MODE, platform="win32")
    assert "QMenu::item" in qss_light
    assert theme_tokens.LIGHT_PALETTE.surface in qss_light
    assert theme_tokens.DARK_PALETTE.surface in qss_dark


def test_load_theme_syncs_palette():
    app = _app()
    theme_loader.load_theme(app, theme_tokens.DARK_MODE)
    assert app.palette().color(QPalette.ColorRole.Window) == QColor(theme_tokens.DARK_PALETTE.canvas)
    theme_loader.load_theme(app, theme_tokens.LIGHT_MODE)
    assert app.palette().color(QPalette.ColorRole.Window) == QColor(theme_tokens.LIGHT_PALETTE.canvas)
