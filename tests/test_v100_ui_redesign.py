#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.0.0 Spatial Telemetry Workbench 界面重构全量回归测试。"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "gui") not in sys.path:
    sys.path.insert(0, str(ROOT / "gui"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import fast_blf_core as core
from gui import main as gui_main
from gui import palettes as color_palettes
from gui import plot_view
from gui import presets as preset_store
from gui import theme_tokens


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_window(tmp_path: Path, monkeypatch) -> gui_main.MainWindow:
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(preset_store, "config_dir", lambda: cfg_dir)
    monkeypatch.setattr(theme_tokens, "load_last_workspace", lambda: "preview")
    monkeypatch.setattr(theme_tokens, "save_last_workspace", lambda _m: None)
    monkeypatch.setattr(theme_tokens, "load_ui_prefs", lambda: {
        "restore_last_workspace": False,
        "show_frequent_signals": True,
        "auto_check_updates": False,
    })
    theme_tokens.set_reduce_motion(True)
    theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    return win


def test_v100_version_and_themes(qapp, tmp_path: Path, monkeypatch) -> None:
    """1.0.0 版本号全仓一致，浅色瑞士仪表与深色阳极氧化石墨配色令牌准确。"""
    cargo_txt = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo_txt)
    assert m is not None and m.group(1) == "1.0.0"
    assert core.version() == "1.0.0"

    gui_main._CACHED_APP_VERSION = None
    assert gui_main.app_version() == "1.0.0"
    assert "v1.0.0" in gui_main.window_title_with_version()

    light = theme_tokens.LIGHT_PALETTE
    dark = theme_tokens.DARK_PALETTE
    assert light.canvas == "#F3F1EC"
    assert light.plot_bg == "#FCFBF9"
    assert light.text_primary == "#1C1B19"
    assert dark.canvas == "#181816"
    assert dark.plot_bg == "#141413"
    assert dark.text_primary == "#ECEAE4"
    assert color_palettes.DEFAULT_PALETTE_ID == "swiss_instrument"
    assert len(color_palettes.PALETTES) >= 22

    win = _make_window(tmp_path, monkeypatch)
    try:
        win.set_theme_mode(theme_tokens.DARK_MODE, persist=False, animate=False)
        assert theme_tokens.get_mode() == theme_tokens.DARK_MODE
        win.set_theme_mode(theme_tokens.LIGHT_MODE, persist=False, animate=False)
        assert theme_tokens.get_mode() == theme_tokens.LIGHT_MODE
    finally:
        win.close()


def test_v100_unified_topbar_tabs_and_pin_icon(qapp, tmp_path: Path, monkeypatch) -> None:
    """单行 46px 架构顶栏挂载标签页与主出口、图钉图标按钮无多余文字、三态筛选联动。"""
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1360, 840)
        win.show()
        qapp.processEvents()

        # 唯一单行 46px 顶栏，且 ViewTabStrip 与主出口直接挂在顶栏内
        assert win.global_top_bar.height() == 46
        ws = win.preview_workspace
        assert ws.tab_strip.parentWidget() is win._topbar_tabs_host
        assert ws.btn_start_preview.parentWidget() is win._topbar_preview_actions
        assert ws.btn_export.parentWidget() is win._topbar_preview_actions
        assert ws.local_bar.isVisible() is False

        # 标签页有独立外槽与清晰样式区分
        assert hasattr(ws.tab_strip, "_tab_well")
        assert ws.tab_strip._tab_well.objectName() == "viewTabWell"
        assert ws.tab_strip.btn_link_time.text() == ""
        assert not ws.tab_strip.btn_link_time.icon().isNull()

        # 固定侧栏按钮采用纯图钉图标（无「固定侧栏」文字）
        assert hasattr(win, "btn_pin_sidebar")
        assert win.btn_pin_sidebar.text() == ""
        assert not win.btn_pin_sidebar.icon().isNull()
        assert win.btn_pin_sidebar.isChecked() is True
        win.btn_pin_sidebar.setChecked(False)
        assert win._sidebar_pinned is False

        # 数据源胶囊与左侧栏联动
        assert win.btn_source_pill.isChecked() is True
        win.btn_source_pill.click()
        qapp.processEvents()
        assert win._preview_sidebar_open is False
        assert win.btn_source_pill.isChecked() is False
        win.btn_source_pill.click()
        qapp.processEvents()
        assert win._preview_sidebar_open is True

        # 三态分段筛选：全部 / 有数据 / 已选
        assert win.btn_preview_flt_all.isChecked() is True
        win.preview_btn_hide_zero.setChecked(True)
        qapp.processEvents()
        assert win.btn_preview_flt_all.isChecked() is False
        assert win.btn_hide_zero.isChecked() is True
        win.btn_preview_flt_all.click()
        qapp.processEvents()
        assert win.btn_preview_flt_all.isChecked() is True
        assert win.btn_hide_zero.isChecked() is False
        assert win.btn_only_checked.isChecked() is False
    finally:
        win.close()


def test_v100_fullbleed_inline_lanes_hud_and_popovers(qapp) -> None:
    """全宽无右栏默认态、泳道内嵌 28px 顶条动作命中、叠加胶囊条、悬浮仪表条与视图浮层。"""
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1200, 740)
        ws.set_static_data(
            {
                "t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "",
                "series": [
                    {"channel": 1, "message": "EEC1", "signal": "EngSpeed", "unit": "rpm",
                     "t": [0.0, 5.0, 10.0], "min": [800.0, 3200.0, 1500.0],
                     "max": [800.0, 3200.0, 1500.0], "mean": [800.0, 3200.0, 1500.0]},
                    {"channel": 1, "message": "ESP", "signal": "VehSpd", "unit": "km/h",
                     "t": [0.0, 5.0, 10.0], "min": [0.0, 80.0, 60.0],
                     "max": [0.0, 80.0, 60.0], "mean": [0.0, 80.0, 60.0]},
                ],
            },
            settings={"mode": "lanes"},
        )
        ws.show()
        qapp.processEvents()

        # 默认无右侧常驻图例栏，画布全宽
        assert ws.is_legend_visible() is False
        assert ws._right_pane.isVisible() is False
        assert ws.floating_hud.isVisible() is True
        assert ws.floating_quick_pill.isVisible() is True
        assert ws.signal_chip_strip.isVisible() is False  # 车道模式用泳道内嵌顶条，不重复显示顶部胶囊条

        # 触发绘制并验证泳道内嵌动作按钮命中（solo / hide / style / color）
        ws.canvas.repaint()
        qapp.processEvents()
        actions = {(act, k): r for act, k, r in ws.canvas._lane_action_rects}
        assert ("solo", "ch1/EEC1/EngSpeed") in actions
        assert ("hide", "ch1/EEC1/EngSpeed") in actions
        assert ("style", "ch1/EEC1/EngSpeed") in actions
        assert ("color", "ch1/EEC1/EngSpeed") in actions

        # 点击泳道顶条 [S] 独奏 → 仅显示 EngSpeed；再点一次恢复全部
        solo_pt = actions[("solo", "ch1/EEC1/EngSpeed")].center()
        ev = QMouseEvent(
            QEvent.Type.MouseButtonPress, solo_pt, solo_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        ws.canvas.mousePressEvent(ev)
        qapp.processEvents()
        assert ws.canvas.visible_keys() == ["ch1/EEC1/EngSpeed"]
        assert ws.btn_hud_hidden_sigs.isVisible() is True
        assert ws.btn_hud_hidden_sigs.text() == "1"

        # 再点独奏恢复全部
        ws.canvas.repaint()
        actions2 = {(act, k): r for act, k, r in ws.canvas._lane_action_rects}
        solo_pt2 = actions2[("solo", "ch1/EEC1/EngSpeed")].center()
        ev2 = QMouseEvent(
            QEvent.Type.MouseButtonPress, solo_pt2, solo_pt2,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        ws.canvas.mousePressEvent(ev2)
        qapp.processEvents()
        assert len(ws.canvas.visible_keys()) == 2
        assert ws.btn_hud_hidden_sigs.isVisible() is False

        # 切换到叠加模式 → 自动显示顶部紧凑信号胶囊条
        ws.apply_mode("multi_axis")
        qapp.processEvents()
        assert ws.signal_chip_strip.isVisible() is True
        assert len(ws.signal_chip_strip._chip_frames) == 2

        # 开启 A/B 双游标 → 不强开右侧栏，顶部出现轻浮游标条
        ws.btn_ab.setChecked(True)
        qapp.processEvents()
        assert ws.is_legend_visible() is False
        assert ws.cursor_float_strip.isVisible() is True
        ws._clear_all_cursors()
        qapp.processEvents()
        assert ws.cursor_float_strip.isVisible() is False

        # 点击悬浮条「视图」→ 弹出 ViewStylePopover（承载 AxisViewPanel），不强开右侧栏
        ws.btn_style.setChecked(True)
        qapp.processEvents()
        assert ws.view_popover.isVisible() is True
        assert ws.is_legend_visible() is False
        ws.view_popover.hide()
        qapp.processEvents()
    finally:
        ws.view_popover.hide()
        ws.curve_popover.hide()
        ws.close()


def test_v100_convert_page_docked_config_and_format_tiles(qapp, tmp_path: Path, monkeypatch) -> None:
    """批量导出页右侧导出配置常驻，格式卡片与 combo_format 双向同步。"""
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1360, 840)
        win.switch_workspace("convert", animate=False)
        win.show()
        qapp.processEvents()

        # 顶栏切换为批量导出极简态
        assert win.lbl_convert_title.isVisible() is True
        assert win.btn_source_pill.isVisible() is False
        assert win._topbar_tabs_host.isVisible() is False

        # 右侧配置面板常驻可见，格式卡片与 combo_format 双向同步
        assert win.convert_config_panel.isVisible() is True
        assert len(win._format_tiles) == len(gui_main.FORMAT_CHOICES)
        assert win._format_tiles[0].isChecked() is True
        win._format_tiles[1].click()
        qapp.processEvents()
        assert win.combo_format.currentIndex() == 1
        assert win._format_tiles[1].isChecked() is True
        assert win._format_tiles[0].isChecked() is False

        # 反向同步：程序修改 combo_format 时卡片自动跟随
        win.combo_format.setCurrentIndex(2)
        qapp.processEvents()
        assert win._format_tiles[2].isChecked() is True
    finally:
        win.close()
