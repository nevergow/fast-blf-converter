"""商业化桌面 UI 重构专项回归测试：
- 8 大顶部菜单结构与层级（文件 / 配置 / 数据 / 分析 / 导出 / 视图 / 工具 / 帮助）
- 工具栏精简与主窗口结构
- 动态启用/禁用与勾选状态同步（工作区、数据加载、游标、参考线、公式、预设、筛选、布局、面板、主题、语言、缓存）
- 时间窗口导出复用（视窗 / A-B 游标区间）
- 信号统计弹窗（SignalStatsDialog）、关于弹窗（AboutDialog）、快捷键速查（ShortcutsDialog）
- 快捷键无重复冲突且菜单右侧原生展示（无文本内联括号冗余）
- 中英文全菜单零中文残留审计与浅/深色主题 + 多窗口尺寸兼容
"""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu

import gui.main as main_mod
from gui import i18n, presets as preset_store, theme_tokens
from gui.dbc_filter import DbcFilterMode
from gui.plot_view import ReferenceLine


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    i18n.install_on_app(app)
    yield app


def _make_window(tmp_path: Path, monkeypatch) -> main_mod.MainWindow:
    monkeypatch.setenv("FAST_BLF_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    monkeypatch.setattr(main_mod, "save_last_workspace", lambda *a, **k: None, raising=False)
    theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
    i18n.set_language_pref("zh")
    win = main_mod.MainWindow()
    win.quiet_dialogs = True
    win.set_language_mode("zh", persist=False)
    win.resize(1360, 840)
    return win


def _sample_static_data() -> dict:
    return {
        "series": [
            {
                "key": "1:VehSpd:Spd",
                "t": [0.0, 1.0, 2.0, 3.0, 4.0],
                "v": [0.0, 10.0, 20.0, 30.0, 40.0],
                "label": "Spd",
                "signal": "Spd",
                "channel": 1,
                "message": "VehSpd",
                "unit": "km/h",
            },
            {
                "key": "1:Batt:Temp",
                "t": [0.0, 1.0, 2.0, 3.0, 4.0],
                "v": [20.0, 21.0, 22.0, 23.0, 24.0],
                "label": "Temp",
                "signal": "Temp",
                "channel": 1,
                "message": "Batt",
                "unit": "degC",
            },
        ],
        "t_min": 0.0,
        "t_max": 4.0,
    }


def _walk_menu_actions(menu: QMenu):
    for act in menu.actions():
        if act.isSeparator():
            continue
        yield act
        sub = act.menu()
        if sub is not None:
            yield from _walk_menu_actions(sub)


def test_commercial_menubar_structure_and_shortcuts(qapp, tmp_path: Path, monkeypatch) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.show()
        qapp.processEvents()

        bar = win.menuBar()
        assert bar.objectName() == "mainMenuBar"
        assert bar.isNativeMenuBar() is False
        assert bar.isVisible()
        assert bar.height() <= 42

        top_titles = [a.text() for a in bar.actions() if not a.isSeparator()]
        assert top_titles == ["文件", "配置", "数据", "分析", "导出", "视图", "工具", "帮助"]

        # 验证快捷键全部走 QAction 原生右侧展示，而不是硬编码 "(Ctrl+...)" 在菜单文字中
        all_actions: list[QAction] = []
        for top_act in bar.actions():
            sub = top_act.menu()
            if sub is not None:
                all_actions.extend(_walk_menu_actions(sub))
        for act in all_actions:
            txt = act.text()
            assert "(Ctrl+" not in txt, f"Hardcoded shortcut leaked in menu text: {txt!r}"
            assert "(R)" not in txt, f"Hardcoded shortcut leaked in menu text: {txt!r}"

        # 验证关键快捷键正确绑定到对应 QAction
        assert win.act_add_blf.shortcut().toString() != ""
        assert win.act_save_config.shortcut().toString() != ""
        assert win.act_settings.shortcut().toString() != ""
        assert win._act_rescan.shortcut().toString() != ""
        assert win._menu_find_signal.shortcut().toString() != ""
        assert win._menu_sidebar.shortcut().toString() != ""
        assert win._menu_new_tab.shortcut().toString() != ""
        assert win._menu_close_tab.shortcut().toString() != ""
        assert win._menu_quit.shortcut().toString() != ""
        assert win._menu_shortcuts.shortcut().toString() != ""
        assert win.preview_workspace._act_fit_all_m.shortcut().toString() != ""
        assert win.preview_workspace._act_copy_img.shortcut().toString() != ""

        # 验证窗口级快捷键无重复冲突（所有挂在 MainWindow 上的 QAction 快捷键唯一）
        seen_keys: dict[str, str] = {}
        for act in win.actions():
            if act.shortcutContext() == Qt.ShortcutContext.WidgetShortcut:
                continue
            for seq in act.shortcuts():
                ks = seq.toString()
                if not ks:
                    continue
                assert ks not in seen_keys, f"Duplicate window shortcut {ks}: {seen_keys[ks]} vs {act.text()}"
                seen_keys[ks] = act.text()
    finally:
        win.close()


def test_commercial_menu_dynamic_state_and_actions(qapp, tmp_path: Path, monkeypatch) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.show()
        qapp.processEvents()
        ws = win.preview_workspace

        # 1) 空数据态：依赖波形数据的分析/导出动作应禁用
        win._sync_command_menu_state()
        assert not win._menu_measurement.isEnabled()
        assert not win._menu_stats.isEnabled()
        assert not win._menu_ref_lines_sub.isEnabled()
        assert not win._menu_export_view_batch.isEnabled()
        assert not win._menu_export_ab_batch.isEnabled()
        assert not win._menu_close_tab.isEnabled()
        assert win._menu_workspaces["preview"].isChecked()
        assert not win._menu_workspaces["convert"].isChecked()
        assert win._menu_dbc_filters[DbcFilterMode.ALL].isChecked()
        assert win._menu_themes[theme_tokens.LIGHT_MODE].isChecked()

        # 2) 加载静态波形数据后：分析/测量/统计/参考线/视窗导出全部自动启用
        ws.set_static_data(_sample_static_data())
        ws.canvas.fit_all()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert win._menu_measurement.isEnabled()
        assert win._menu_stats.isEnabled()
        assert win._menu_ref_lines_sub.isEnabled()
        assert win._menu_export_view_batch.isEnabled()
        assert not win._menu_export_ab_batch.isEnabled()  # 尚未放置 A/B 游标
        assert not win._menu_ref_lines_clear.isEnabled()  # 尚未添加参考线

        # 3) 游标切换 & 清除
        win._menu_single_cursor.trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert ws.btn_single_cursor.isChecked()
        assert win._menu_single_cursor.isChecked()
        assert win._menu_clear_cursors.isEnabled()

        win._menu_ab_cursor.trigger()
        qapp.processEvents()
        ws.canvas.set_cursor_time("a", 1.0)
        ws.canvas.set_cursor_time("b", 3.0)
        qapp.processEvents()
        win._sync_command_menu_state()
        assert win._menu_ab_cursor.isChecked()
        assert win._menu_export_ab_batch.isEnabled()

        # 4) 按 A/B 游标区间批量导出 → 写入时间切片并切至批量导出工作区
        win._menu_export_ab_batch.trigger()
        qapp.processEvents()
        assert win._workspace_mode == "convert"
        assert win.chk_time_range.isChecked()
        assert win.spin_time_start.value() == pytest.approx(1.0, abs=1e-2)
        assert win.spin_time_end.value() == pytest.approx(3.0, abs=1e-2)
        win._sync_command_menu_state()
        assert win._menu_workspaces["convert"].isChecked()
        assert not win._menu_tabs.isEnabled()
        assert not win._menu_layout.isEnabled()

        # 切回波形分析工作区 & 清除游标
        win._menu_workspaces["preview"].trigger()
        qapp.processEvents()
        assert win._workspace_mode == "preview"
        win._menu_clear_cursors.trigger()
        qapp.processEvents()
        assert not ws.has_active_cursors()

        # 5) 参考线清除
        ws.add_reference_line(ReferenceLine(id="r1", target_key="1:VehSpd:Spd", value=15.0, label="Limit"))
        win._sync_command_menu_state()
        assert win._menu_ref_lines_clear.isEnabled()
        win._menu_ref_lines_clear.trigger()
        qapp.processEvents()
        assert ws.canvas.reference_lines() == []

        # 6) 标签页新建 / 复制 / 关闭
        assert len(win._view_tabs) == 1
        win._menu_new_tab.trigger()
        qapp.processEvents()
        assert len(win._view_tabs) == 2
        win._sync_command_menu_state()
        assert win._menu_close_tab.isEnabled()
        win._menu_close_tab.trigger()
        qapp.processEvents()
        assert len(win._view_tabs) == 1

        # 7) 信号筛选单选同步
        win._menu_dbc_filters[DbcFilterMode.HAS_DATA].trigger()
        qapp.processEvents()
        assert win.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA
        win._sync_command_menu_state()
        assert win._menu_dbc_filters[DbcFilterMode.HAS_DATA].isChecked()

        # 8) 波形布局单选同步
        win._menu_layout_modes["multi_axis"].trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert win._menu_layout_modes["multi_axis"].isChecked()
        assert ws.canvas.mode == "multi_axis"

        # 9) 面板显示勾选同步（左侧栏、右侧栏、实时读数、概览条、独立浮窗）
        before_side = win._preview_sidebar_open
        win._menu_sidebar.trigger()
        qapp.processEvents()
        assert win._preview_sidebar_open != before_side

        win._menu_minimap.trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert win._menu_minimap.isChecked() == ws.is_minimap_visible()

        win._menu_popout_legend.trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert ws.legend_popover.isVisible()
        assert win._menu_popout_legend.isChecked()
        win._menu_popout_legend.trigger()
        qapp.processEvents()
        assert not ws.legend_popover.isVisible()

        # 10) 配置快速加载动态子菜单
        preset_store.save_preset("Bench_Alpha", {}, {}, {})
        win.current_preset_name = "Bench_Alpha"
        win._sync_command_menu_state()
        preset_names = [a.text() for a in win._menu_quick_presets.actions()]
        assert "Bench_Alpha" in preset_names
        alpha_act = next(a for a in win._menu_quick_presets.actions() if a.text() == "Bench_Alpha")
        assert alpha_act.isChecked()

        # 11) 主题切换菜单单选同步
        win._menu_themes[theme_tokens.DARK_MODE].trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        assert theme_tokens.get_mode() == theme_tokens.DARK_MODE
        assert win._menu_themes[theme_tokens.DARK_MODE].isChecked()
    finally:
        theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
        win.close()


def test_commercial_dialogs_stats_about_and_bilingual_zero_cjk(qapp, tmp_path: Path, monkeypatch) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.show()
        ws = win.preview_workspace
        ws.set_static_data(_sample_static_data())
        qapp.processEvents()

        # 1) 信号统计分析弹窗
        stats_dlg = win.build_signal_stats_dialog()
        assert stats_dlg.table.rowCount() == 2
        stats_dlg.edit_filter.setText("Spd")
        qapp.processEvents()
        visible_rows = [r for r in range(stats_dlg.table.rowCount()) if not stats_dlg.table.isRowHidden(r)]
        assert len(visible_rows) == 1
        stats_dlg._copy_tsv()
        clip = QApplication.clipboard().text()
        assert "Spd" in clip and "40" in clip
        stats_dlg.close()

        # 2) 关于弹窗
        about_dlg = win.build_about_dialog()
        assert about_dlg.windowTitle() == "关于 Fast BLF Converter"
        about_dlg.close()

        # 3) 切换英文模式，审计整个菜单栏 + 全部 8 大菜单及嵌套子菜单零中文残留
        win._menu_languages["en"].trigger()
        qapp.processEvents()
        win._sync_command_menu_state()
        i18n.translate_widget_tree(win)
        qapp.processEvents()

        bar = win.menuBar()
        en_top = [a.text() for a in bar.actions() if not a.isSeparator()]
        assert en_top == ["File", "Presets", "Data", "Analysis", "Export", "View", "Tools", "Help"]

        leaks: list[str] = []
        for top_act in bar.actions():
            if i18n.has_cjk(top_act.text()):
                leaks.append(f"TopBar: {top_act.text()!r}")
            sub = top_act.menu()
            if sub is None:
                continue
            for act in _walk_menu_actions(sub):
                if act.property("i18nSkip"):
                    continue
                if i18n.has_cjk(act.text()):
                    leaks.append(f"{top_act.text()} -> {act.text()!r}")
        assert leaks == [], "English menus leaked CJK:\n" + "\n".join(leaks)

        # 英文态弹窗无中文残留
        en_stats = win.build_signal_stats_dialog()
        assert not i18n.has_cjk(en_stats.windowTitle())
        en_stats.close()
        en_about = win.build_about_dialog()
        assert not i18n.has_cjk(en_about.windowTitle())
        en_about.close()

        # 4) 切回中文模式并验证不同窗口尺寸布局无异常
        win._menu_languages["zh"].trigger()
        qapp.processEvents()
        zh_top = [a.text() for a in bar.actions() if not a.isSeparator()]
        assert zh_top == ["文件", "配置", "数据", "分析", "导出", "视图", "工具", "帮助"]

        for w, h in ((1024, 680), (1360, 840), (1680, 980)):
            win.resize(w, h)
            qapp.processEvents()
            assert bar.width() == win.width()
            assert win.global_top_bar.width() > 0
    finally:
        i18n.set_language_pref("zh")
        theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
        win.close()
