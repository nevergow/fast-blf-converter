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
    """版本号全仓一致（Cargo.toml / core / GUI），浅色瑞士仪表与深色阳极氧化石墨配色令牌准确。"""
    cargo_txt = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo_txt)
    assert m is not None
    expected = m.group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+", expected)
    assert core.version() == expected

    gui_main._CACHED_APP_VERSION = None
    assert gui_main.app_version() == expected
    assert f"v{expected}" in gui_main.window_title_with_version()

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
        assert ws.signal_chip_strip.isVisible() is True  # 所有视图统一显示可折叠顶部信号胶囊条
        assert len(ws.signal_chip_strip._chip_frames) == 2
        ws.signal_chip_strip.set_collapsed(True)
        qapp.processEvents()
        assert ws.signal_chip_strip.is_collapsed() is True
        ws.signal_chip_strip.set_collapsed(False)
        qapp.processEvents()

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


def test_v100_export_time_range_slicing(qapp, tmp_path: Path, monkeypatch) -> None:
    """CANalyzer 风格时间范围截取：Rust 拆表/宽表重采样/参数校验 + GUI 波形视窗/AB 游标一键填入 + 预设持久化。"""
    import csv
    import fast_blf_core as core
    from gui import presets as preset_store

    blf_path = str(ROOT / "fixtures" / "multi_channel.blf")
    dbc_path = str(ROOT / "fixtures" / "demo.dbc")
    selected = {"1": {"VehSpd": ["Spd"], "BattTemp": ["Temp1"]}}

    # 1) 全量导出基线，拿到实际时间跨度
    out_full = tmp_path / "full"
    rep_full = core.convert(
        {
            "blf_paths": [blf_path],
            "dbc_by_channel": {1: dbc_path},
            "selected": selected,
            "split_by_message": True,
            "resample_hz": None,
            "export_format": "csv",
            "out_dir": str(out_full),
            "temp_dir": str(tmp_path / "tmp_full"),
            "time_format": "relative_s",
        },
        None,
    )
    assert rep_full["ok"] is True
    veh_full = next(t for t in rep_full["tables"] if "VehSpd" in t["name"])
    with open(veh_full["path"], "r", encoding="utf-8") as fh:
        full_ts = [float(r["timestamp"]) for r in csv.DictReader(fh)]
    assert len(full_ts) >= 10
    mid_lo = round(full_ts[len(full_ts) // 4], 4)
    mid_hi = round(full_ts[(len(full_ts) * 3) // 4], 4)
    assert mid_hi > mid_lo

    # 2) 拆表截取 [mid_lo, mid_hi]：所有导出行时间戳严格落入闭区间内，行数显著减少
    out_slice = tmp_path / "slice_split"
    rep_slice = core.convert(
        {
            "blf_paths": [blf_path],
            "dbc_by_channel": {1: dbc_path},
            "selected": selected,
            "split_by_message": True,
            "resample_hz": None,
            "export_format": "csv",
            "out_dir": str(out_slice),
            "temp_dir": str(tmp_path / "tmp_slice"),
            "time_format": "relative_s",
            "time_start_s": mid_lo,
            "time_end_s": mid_hi,
        },
        None,
    )
    assert rep_slice["ok"] is True
    veh_slice = next(t for t in rep_slice["tables"] if "VehSpd" in t["name"])
    with open(veh_slice["path"], "r", encoding="utf-8") as fh:
        slice_ts = [float(r["timestamp"]) for r in csv.DictReader(fh)]
    assert 0 < len(slice_ts) < len(full_ts)
    assert min(slice_ts) >= mid_lo - 1e-6
    assert max(slice_ts) <= mid_hi + 1e-6

    # 3) 宽表重采样截取：网格严格限定在 [mid_lo, mid_hi]，起始边界 ZOH 保持非空
    out_wide = tmp_path / "slice_wide"
    rep_wide = core.convert(
        {
            "blf_paths": [blf_path],
            "dbc_by_channel": {1: dbc_path},
            "selected": selected,
            "split_by_message": False,
            "resample_hz": 20.0,
            "fill_policy": "hold",
            "export_format": "csv",
            "out_dir": str(out_wide),
            "temp_dir": str(tmp_path / "tmp_wide"),
            "time_format": "relative_s",
            "time_start_s": mid_lo,
            "time_end_s": mid_hi,
        },
        None,
    )
    assert rep_wide["ok"] is True
    wide_tbl = rep_wide["tables"][0]
    with open(wide_tbl["path"], "r", encoding="utf-8") as fh:
        wide_rows = list(csv.DictReader(fh))
    assert len(wide_rows) >= 2
    assert abs(float(wide_rows[0]["timestamp"]) - mid_lo) < 1e-4
    assert float(wide_rows[-1]["timestamp"]) <= mid_hi + 1e-4
    assert wide_rows[0]["Spd"] != ""  # 起点处由前值 ZOH 保持，非空

    # 4) 非法时间范围（end <= start）与空交集返回结构化 CoreError
    with pytest.raises(Exception, match="BAD_CONFIG"):
        core.convert(
            {
                "blf_paths": [blf_path],
                "dbc_by_channel": {1: dbc_path},
                "selected": selected,
                "split_by_message": True,
                "resample_hz": None,
                "export_format": "csv",
                "out_dir": str(tmp_path / "bad"),
                "temp_dir": str(tmp_path / "tmp_bad"),
                "time_start_s": 5.0,
                "time_end_s": 2.0,
            },
            None,
        )
    with pytest.raises(Exception, match="EMPTY_RESULT"):
        core.convert(
            {
                "blf_paths": [blf_path],
                "dbc_by_channel": {1: dbc_path},
                "selected": selected,
                "split_by_message": True,
                "resample_hz": None,
                "export_format": "csv",
                "out_dir": str(tmp_path / "empty"),
                "temp_dir": str(tmp_path / "tmp_empty"),
                "time_start_s": 9999.0,
                "time_end_s": 10010.0,
            },
            None,
        )

    # 5) GUI 控件、波形视窗 / A-B 游标一键填入与预设往返持久化
    win = _make_window(tmp_path, monkeypatch)
    try:
        ws = win.preview_workspace
        ws.set_static_data(
            {
                "t_min": 10.0, "t_max": 30.0, "t_min_str": "", "t_max_str": "",
                "series": [
                    {"channel": 1, "message": "EEC1", "signal": "EngSpeed", "unit": "rpm",
                     "t": [10.0, 20.0, 30.0], "min": [800.0, 2000.0, 1200.0],
                     "max": [800.0, 2000.0, 1200.0], "mean": [800.0, 2000.0, 1200.0]},
                ],
            },
            settings={"mode": "lanes"},
        )
        ws.canvas.set_ab_mode(True)
        ws.canvas._cursor_a = 14.5
        ws.canvas._cursor_b = 22.0
        win.switch_workspace("convert", animate=False)
        win.show()
        qapp.processEvents()

        assert win.chk_time_range.isChecked() is False
        assert win._export_time_range() == (None, None)

        win.btn_range_from_ab.click()
        qapp.processEvents()
        assert win.chk_time_range.isChecked() is True
        assert win._export_time_range() == (4.5, 12.0)

        pol = win.current_export_policy()
        assert pol["time_start_s"] == 4.5
        assert pol["time_end_s"] == 12.0
        saved = preset_store.save_preset("slice_test", {}, {}, pol)
        loaded = preset_store.read_preset(saved)
        assert loaded.export["time_start_s"] == 4.5
        assert loaded.export["time_end_s"] == 12.0
    finally:
        win.close()


def test_v100_i18n_auto_locale_and_zero_cjk_leak(qapp, tmp_path: Path, monkeypatch) -> None:
    """客户端系统语言自动选择 + 实时切换中英文 + 英文模式全界面零中文残留审计。"""
    from PySide6.QtWidgets import (
        QAbstractButton, QComboBox, QDoubleSpinBox, QLabel, QLineEdit, QTreeWidget,
    )
    from gui import i18n

    # 1) 环境变量与系统语言自动检测
    monkeypatch.setenv("FBC_LANG", "en")
    assert i18n.detect_system_language() == "en"
    assert i18n.current_language() == "en"
    monkeypatch.setenv("FBC_LANG", "zh")
    assert i18n.detect_system_language() == "zh"
    monkeypatch.delenv("FBC_LANG", raising=False)

    # 模拟非中文系统 locale（例如 en_US）→ 自动选择英文
    class _FakeLocaleEn:
        def uiLanguages(self):  # noqa: N802
            return ["en-US", "en"]

        def name(self):
            return "en_US"

    monkeypatch.setattr(i18n.QLocale, "system", staticmethod(lambda: _FakeLocaleEn()))
    assert i18n.detect_system_language() == "en"

    # 模拟中文系统 locale（zh_CN）→ 自动选择简体中文
    class _FakeLocaleZh:
        def uiLanguages(self):  # noqa: N802
            return ["zh-Hans-CN", "zh-CN"]

        def name(self):
            return "zh_CN"

    monkeypatch.setattr(i18n.QLocale, "system", staticmethod(lambda: _FakeLocaleZh()))
    assert i18n.detect_system_language() == "zh"

    # 2) 主窗口热切换至英文模式并执行全量可见控件零中文残留审计
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1360, 840)
        win.set_language_mode("en", persist=False)
        win.show()
        qapp.processEvents()

        leaks: list[str] = []

        def _audit_visible(tag: str) -> None:
            for w in win.findChildren(QAbstractButton):
                if w.isVisible() and not w.property("i18nSkip"):
                    if i18n.has_cjk(w.text()):
                        leaks.append(f"[{tag}] Button {w.objectName()}: {w.text()!r}")
            for w in win.findChildren(QLabel):
                if w.isVisible() and not w.property("i18nSkip"):
                    if i18n.has_cjk(w.text()):
                        leaks.append(f"[{tag}] Label {w.objectName()}: {w.text()!r}")
            for w in win.findChildren(QLineEdit):
                if w.isVisible() and i18n.has_cjk(w.placeholderText()):
                    leaks.append(f"[{tag}] Placeholder {w.objectName()}: {w.placeholderText()!r}")
            for w in win.findChildren(QComboBox):
                if w.isVisible():
                    for idx in range(w.count()):
                        if i18n.has_cjk(w.itemText(idx)):
                            leaks.append(f"[{tag}] Combo {w.objectName()}[{idx}]: {w.itemText(idx)!r}")
            for w in win.findChildren(QDoubleSpinBox):
                if w.isVisible() and i18n.has_cjk(w.specialValueText()):
                    leaks.append(f"[{tag}] Spin {w.objectName()}: {w.specialValueText()!r}")
            for w in win.findChildren(QTreeWidget):
                if w.isVisible() and w.headerItem() is not None:
                    for col in range(w.columnCount()):
                        txt = w.headerItem().text(col)
                        if i18n.has_cjk(txt):
                            leaks.append(f"[{tag}] TreeHdr {w.objectName()}[{col}]: {txt!r}")

        # 审计波形页（含展开侧栏）
        win.switch_workspace("preview", animate=False)
        win._set_preview_sidebar_open(True, animate=False)
        qapp.processEvents()
        _audit_visible("preview")
        assert win.btn_source_pill.text() == "Sources"
        assert win.mode_switch._items[0][1] == "Waveform"

        # 审计批量导出页（含展开时间范围 + 宽表重采样 + ProgressButton）
        win.switch_workspace("convert", animate=False)
        win.chk_time_range.setChecked(True)
        win.chk_split.setChecked(False)
        qapp.processEvents()
        _audit_visible("convert")
        assert win.chk_time_range.text() == "Slice by time range"
        assert win.btn_convert._display_text == "Start Export"

        # 审计设置抽屉
        win.btn_settings.click()
        qapp.processEvents()
        _audit_visible("settings")
        win._close_settings_drawer()

        assert leaks == [], f"English UI leaked Chinese text:\n" + "\n".join(leaks)

        # 切回中文模式验证完美还原
        win.set_language_mode("zh", persist=False)
        qapp.processEvents()
        assert win.btn_source_pill.text() == "数据源"
        assert win.chk_time_range.text() == "按时间范围截取"
    finally:
        i18n.set_language_pref("zh")
        win.close()


def test_v100_light_dark_app_icon_switching(qapp, tmp_path: Path, monkeypatch) -> None:
    """浅色 / 深色双版本应用图标齐备，且切换主题时窗口图标像素即时切换。"""
    assets_dir = ROOT / "gui" / "assets"
    assert (assets_dir / "icon.png").is_file()
    assert (assets_dir / "icon_light.png").is_file()
    for sz in gui_main.APP_ICON_SIZES:
        assert (assets_dir / "icons" / f"icon_{sz}.png").is_file()
        assert (assets_dir / "icons_light" / f"icon_{sz}.png").is_file()

    win = _make_window(tmp_path, monkeypatch)
    try:
        win.set_theme_mode(theme_tokens.LIGHT_MODE, persist=False)
        qapp.processEvents()
        light_img = win.windowIcon().pixmap(64, 64).toImage()
        assert not light_img.isNull()
        # 浅色象牙底板中心左上区域像素应显著明亮（Luma > 200）
        c_light = light_img.pixelColor(18, 18)
        assert (c_light.red() + c_light.green() + c_light.blue()) / 3.0 > 200.0

        win.set_theme_mode(theme_tokens.DARK_MODE, persist=False)
        qapp.processEvents()
        dark_img = win.windowIcon().pixmap(64, 64).toImage()
        assert not dark_img.isNull()
        # 深色阳极炭黑底板对应区域应显著深沉（Luma < 80）
        c_dark = dark_img.pixelColor(18, 18)
        assert (c_dark.red() + c_dark.green() + c_dark.blue()) / 3.0 < 80.0
    finally:
        win.close()
