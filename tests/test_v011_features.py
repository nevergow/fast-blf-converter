#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v0.11.0 全部 10 项新功能与体验改进的端到端回归测试（含真实 Rust PlotSession）。"""

from __future__ import annotations

import math
import os
import sys
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QToolButton

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fast_blf_core as core  # noqa: E402
from gui import computed_expr  # noqa: E402
from gui import main as gui_main  # noqa: E402
from gui import palettes as color_palettes  # noqa: E402
from gui import plot_view  # noqa: E402
from gui import presets as preset_store  # noqa: E402
from gui import signal_history  # noqa: E402
from gui import theme_tokens  # noqa: E402
from gui import updater  # noqa: E402

FIXTURES = ROOT / "fixtures"
MULTI_BLF = FIXTURES / "multi_channel.blf"
DEMO_DBC = FIXTURES / "demo.dbc"


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-v011"])
    assert isinstance(app, QApplication)
    gui_main.load_theme(app, theme_tokens.LIGHT_MODE)
    return app


def _make_window(tmp_path: Path, monkeypatch) -> gui_main.MainWindow:
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    preset_store._DIR_CACHE.clear()
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    return win


def _populate_demo_tree(win: gui_main.MainWindow, dbc_path: Path) -> None:
    win.dbc_by_channel = {1: str(dbc_path)}
    win.channel_summary = {
        "1": {
            "dbc": str(dbc_path),
            "messages": [
                {
                    "id": 0x123,
                    "id_hex": "0x123",
                    "name": "VehSpd",
                    "frame_count": 200,
                    "cycle_ms": 10.0,
                    "signals": [
                        {
                            "name": "Spd", "unit": "km/h", "bit_len": 16,
                            "byte_order": "intel", "is_signed": False,
                            "factor": 0.01, "offset": 0.0,
                        },
                        {
                            "name": "SpdValid", "unit": "", "bit_len": 1,
                            "byte_order": "intel", "is_signed": False,
                            "factor": 1.0, "offset": 0.0,
                        },
                    ],
                },
                {
                    "id": 0x1A2,
                    "id_hex": "0x1A2",
                    "name": "BattTemp",
                    "frame_count": 200,
                    "cycle_ms": 20.0,
                    "signals": [
                        {
                            "name": "Temp1", "unit": "degC", "bit_len": 8,
                            "byte_order": "motorola", "is_signed": True,
                            "factor": 1.0, "offset": 0.0,
                        },
                        {
                            "name": "Temp2", "unit": "", "bit_len": 12,
                            "byte_order": "motorola", "is_signed": False,
                            "factor": 1.0, "offset": 0.0,
                        },
                    ],
                },
            ],
        }
    }
    win._populate_signal_tree()


def _check_keys(win: gui_main.MainWindow, keys: list[str]) -> None:
    """通过与拖拽/点击常用信号一致的路径勾选指定信号。"""
    win._on_signals_dragged_in(list(keys), -1)


# =========================================================================
# Item 1：版本信息与关于区
# =========================================================================

def test_item1_version_and_diagnostics(qapp, tmp_path, monkeypatch):
    import re
    cargo_txt = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo_txt)
    assert m is not None
    expected = m.group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+", expected)
    assert core.version() == expected
    assert gui_main.app_version() == expected
    win = _make_window(tmp_path, monkeypatch)
    try:
        assert f"v{expected}" in win.windowTitle()
        diag = win._collect_diagnostics_text()
        assert expected in diag
        assert "Config Dir:" in diag
        assert "Log Dir:" in diag
        assert hasattr(win, "btn_settings_check_update")
        assert hasattr(win, "btn_settings_copy_diag")
    finally:
        win.close()


# =========================================================================
# Item 2：在线更新（版本比较 / SHA-256 / 资产筛选 / Zip-Slip / 保留 configs/）
# =========================================================================

def test_item2_updater_version_sha_and_configs_preservation(tmp_path):
    assert updater.parse_version("v0.11.0") == (0, 11, 0)
    assert updater.is_newer_version("v0.11.0", "0.10.2")
    assert not updater.is_newer_version("v0.11.0", "0.11.0")
    assert not updater.is_newer_version("v0.11.0", "0.12.0")

    notes = (
        "## 文件校验（SHA-256）\n"
        "| 文件 | SHA-256 |\n"
        "| --- | --- |\n"
        "| `FastBLFConverter-portable.zip` | `0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |\n"
        "| `FastBLFConverter-macos-arm64.dmg` | `fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210` |\n"
    )
    sha_win = updater.extract_sha256_from_notes(notes, "FastBLFConverter-portable.zip")
    sha_mac = updater.extract_sha256_from_notes(notes, "FastBLFConverter-macos-arm64.dmg")
    assert sha_win == "0123456789abcdef" * 4
    assert sha_mac == "fedcba9876543210" * 4

    assets = [
        {"name": "FastBLFConverter-portable.zip", "browser_download_url": "https://example.com/win.zip", "size": 1024},
        {"name": "FastBLFConverter-macos-arm64.dmg", "browser_download_url": "https://example.com/mac.dmg", "size": 2048},
    ]
    assert updater.select_platform_asset(assets, "win32")["name"] == "FastBLFConverter-portable.zip"
    assert updater.select_platform_asset(assets, "darwin")["name"] == "FastBLFConverter-macos-arm64.dmg"

    # Zip-Slip 防护
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(ValueError):
        updater.safe_extract_zip(evil_zip, tmp_path / "out_evil")

    # 绿色包原地更新必须完整保留 configs/ 里的用户预设与设置
    app_dir = tmp_path / "app"
    (app_dir / "configs").mkdir(parents=True)
    (app_dir / "configs" / "my_preset.json").write_text('{"name": "keep_me"}', encoding="utf-8")
    (app_dir / "FastBLFConverter.exe").write_text("old-binary", encoding="utf-8")

    stage_zip = tmp_path / "portable.zip"
    with zipfile.ZipFile(stage_zip, "w") as zf:
        zf.writestr("FastBLFConverter/FastBLFConverter.exe", "new-binary-v0.11")
        zf.writestr("FastBLFConverter/configs/default.json", '{"overwrite": true}')
        zf.writestr("FastBLFConverter/new_file.txt", "hello")
    extracted_root = updater.safe_extract_zip(stage_zip, tmp_path / "stage")
    res = updater.apply_portable_dir_update(extracted_root, app_dir)
    assert res["copied"] >= 2
    assert res["skipped_configs"] >= 1
    assert (app_dir / "FastBLFConverter.exe").read_text(encoding="utf-8") == "new-binary-v0.11"
    assert (app_dir / "new_file.txt").read_text(encoding="utf-8") == "hello"
    # 用户原有 configs/ 文件原封不动，且新包里的 configs/ 未覆盖
    assert (app_dir / "configs" / "my_preset.json").read_text(encoding="utf-8") == '{"name": "keep_me"}'
    assert not (app_dir / "configs" / "default.json").exists()

    # Windows 更新脚本必须排除 configs 目录
    bat_path, _content = updater.prepare_windows_update_script(
        stage_zip,
        app_dir,
        exe_name="FastBLFConverter.exe",
        pid=12345,
        stage_parent=tmp_path / "scripts",
    )
    bat_text = bat_path.read_text(encoding="utf-8")
    assert "/XD configs" in bat_text
    assert "FastBLFConverter.exe" in bat_text

    # GitHub API 403 限流时的网页端点解析降级测试
    sample_html = (
        '<div class="markdown-body my-3"><h2>发布说明</h2>'
        '<table><tr><td>FastBLFConverter-portable.zip</td>'
        '<td>0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef</td></tr></table>'
        '</div>'
    )
    sample_assets = (
        '<a href="/nevergow/fast-blf-converter/releases/download/v0.11.1/FastBLFConverter-portable.zip">win</a>'
        '<a href="/nevergow/fast-blf-converter/releases/download/v0.11.1/FastBLFConverter-macos-arm64.dmg">mac</a>'
    )
    web_info = updater.parse_web_release_html(
        "https://github.com/nevergow/fast-blf-converter/releases/tag/v0.11.1",
        sample_html,
        sample_assets,
        platform_name="win32",
    )
    assert web_info is not None
    assert web_info.tag_name == "v0.11.1"
    assert web_info.asset_name == "FastBLFConverter-portable.zip"
    assert web_info.asset_url.endswith("/v0.11.1/FastBLFConverter-portable.zip")
    assert web_info.expected_sha256 == "0123456789abcdef" * 4


# =========================================================================
# Item 3：配置保存补全（未打开预览也完整保存）+ 启动自动恢复工作区
# =========================================================================

def test_item3_preset_full_snapshot_and_workspace_restore(qapp, tmp_path, monkeypatch):
    win = _make_window(tmp_path, monkeypatch)
    try:
        _populate_demo_tree(win, DEMO_DBC)
        _check_keys(win, ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp1"])
        win._selected_order = ["ch1/BattTemp/Temp1", "ch1/VehSpd/Spd"]
        win._pre_load_visible["ch1/VehSpd/Spd"] = False

        # 在从未打开预览会话的状态下直接配置调色板、参考线、自定义单位、计算信号与多标签页
        ws = win.preview_workspace
        ws.canvas.set_palette("npg", recolor_all=True)
        ws.canvas.add_reference_line(
            plot_view.ReferenceLine(
                id="ref_spd_80",
                target_key="ch1/VehSpd/Spd",
                value=80.0,
                label="限速",
                color="#E64B35",
                pen_style="dash",
            )
        )
        ws.canvas.set_signal_display_override(
            "ch1/VehSpd/Spd", unit_override="m/s", decimals_override=3,
        )
        calc_spec = computed_expr.ComputedSignalSpec(
            key="calc/spd_half",
            name="SpdHalf",
            expr="A * 0.5",
            vars={"A": "ch1/VehSpd/Spd"},
            unit="km/h",
        )
        ws.register_computed_signal(calc_spec)
        win.create_view_tab("温度视图")
        _check_keys(win, ["ch1/BattTemp/Temp1"])
        win.switch_view_tab(0)

        preset_path = win.save_preset("完整快照测试")
        assert preset_path.is_file()

        # 保存工作区快照，且确认 .v1 文件不会污染预设列表
        ws_path = win.save_last_workspace()
        assert ws_path is not None and ws_path.name == preset_store.LAST_WORKSPACE_FILENAME
        presets_found, skipped = preset_store.scan_presets()
        assert skipped == 0
        assert [p.name for p in presets_found] == ["完整快照测试"]
    finally:
        win.close()

    # 用全新窗口加载该预设，验证全部字段完整恢复
    win2 = _make_window(tmp_path, monkeypatch)
    try:
        presets_found, _ = preset_store.scan_presets()
        raw_pv = win2._read_preview_settings(presets_found[0].path)
        assert raw_pv.get("palette_id") == "npg"
        assert len(raw_pv.get("reference_lines") or []) == 1
        assert raw_pv["reference_lines"][0]["label"] == "限速"
        assert (raw_pv.get("unit_overrides") or {}).get("ch1/VehSpd/Spd") == "m/s"
        assert (raw_pv.get("decimals_overrides") or {}).get("ch1/VehSpd/Spd") == 3
        assert len(raw_pv.get("tabs") or []) == 2
        assert raw_pv["tabs"][1]["title"] == "温度视图"
        assert any(c.get("key") == "calc/spd_half" for c in (raw_pv.get("computed_signals") or []))

        win2._apply_preview_settings_snapshot(raw_pv)
        assert win2.preview_workspace.canvas.palette_id() == "npg"
        assert win2.preview_workspace.canvas.effective_unit("ch1/VehSpd/Spd") == "m/s"
        assert win2.preview_workspace.canvas.effective_decimals("ch1/VehSpd/Spd") == 3
        assert len(win2._view_tabs) == 2
        assert any(s.key == "calc/spd_half" for s in win2.preview_workspace.computed_specs())

        # 工作区快照也能无报错恢复
        assert win2.restore_last_workspace() is True
    finally:
        win2.close()


# =========================================================================
# Item 4：多套配色方案 + 60+ 信号颜色/线型扩展 + 主题适配
# =========================================================================

def test_item4_palettes_overflow_and_canvas_recolor(qapp):
    all_p = color_palettes.PALETTES
    assert len(all_p) >= 21
    for p in all_p:
        assert len(p.colors) >= 6

    # 65 条信号不崩溃，且溢出后自动进入虚线/点划线区分
    seen_pairs = set()
    pens_used = set()
    for i in range(65):
        col, pen = color_palettes.color_and_pen_for_index("tableau10", i, theme_mode="light")
        assert col.startswith("#") and len(col) == 7
        seen_pairs.add((col, pen))
        pens_used.add(pen)
    assert len(seen_pairs) >= 40
    assert {"solid", "dash", "dashdot", "dot"}.issubset(pens_used)

    # PlotCanvas 切换调色板：recolor_all=True 重绘全部，recolor_all=False 保留旧色
    canvas = plot_view.PlotCanvas()
    canvas._keys = ["s1", "s2"]
    canvas._visible = {"s1": True, "s2": True}
    canvas._styles = {
        "s1": plot_view.SeriesStyle(color="#112233", custom_color=True),
        "s2": plot_view.SeriesStyle(color="#445566", custom_color=False),
    }
    canvas.set_palette("ggplot2", recolor_all=False)
    assert canvas._styles["s1"].color == "#112233"
    assert canvas._styles["s2"].color == "#445566"

    # 深浅主题切换 remap_palette_for_theme 保留用户 custom_color，仅更新非自定义色
    canvas.remap_palette_for_theme()
    assert canvas._styles["s1"].color == "#112233"
    assert canvas._styles["s2"].color != "#445566"

    # recolor_all=True 全量应用新调色板
    canvas.set_palette("aaas", recolor_all=True)
    assert canvas._styles["s1"].color != "#112233"
    assert canvas.palette_id() == "aaas"

    # 双标签页曲线取色对话框（Tab 1 配色方案色块 / Tab 2 自定义颜色）
    from PySide6.QtGui import QColor

    dlg = plot_view.CurveColorPickerDialog("#112233", palette_id="npg")
    try:
        assert dlg.tabs.count() == 2
        assert dlg.tabs.tabText(0) == "配色方案"
        assert dlg.tabs.tabText(1) == "自定义颜色"
        assert dlg.tabs.currentIndex() == 0
        assert len(dlg._swatch_buttons) == len(color_palettes.get_palette("npg").colors)

        # 点选色板中的某个色块，同步更新结果与第 2 页自定义取色器
        target_hex = dlg._swatch_buttons[2][0]
        dlg._select_palette_color(target_hex)
        assert dlg.selected_color().name().upper() == target_hex
        assert dlg.custom_dialog.currentColor().name().upper() == target_hex

        # 切换到 64 色方案，色块网格动态刷新
        for i in range(dlg.combo_palette.count()):
            if dlg.combo_palette.itemData(i) == "glasbey64":
                dlg.combo_palette.setCurrentIndex(i)
                break
        assert len(dlg._swatch_buttons) == 64

        # 在第 2 页修改自定义颜色同步生效
        dlg.tabs.setCurrentIndex(1)
        dlg.custom_dialog.setCurrentColor(QColor("#AA55CC"))
        assert dlg.selected_color().name().upper() == "#AA55CC"
    finally:
        dlg.close()


# =========================================================================
# Item 5：自定义显示单位与小数位数（只改显示，不改数值）
# =========================================================================

def test_item5_custom_display_unit_and_decimals(qapp):
    canvas = plot_view.PlotCanvas()
    canvas._keys = ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp1"]
    canvas._visible = {"ch1/VehSpd/Spd": True, "ch1/BattTemp/Temp1": True}
    canvas._signal_meta = {
        "ch1/VehSpd/Spd": {"key": "ch1/VehSpd/Spd", "signal": "Spd", "unit": "km/h"},
        "ch1/BattTemp/Temp1": {"key": "ch1/BattTemp/Temp1", "signal": "Temp1", "unit": "degC"},
    }
    canvas._styles = {
        "ch1/VehSpd/Spd": plot_view.SeriesStyle(color="#1f77b4"),
        "ch1/BattTemp/Temp1": plot_view.SeriesStyle(color="#ff7f0e"),
    }

    assert canvas.effective_unit("ch1/VehSpd/Spd") == "km/h"
    assert canvas.original_unit("ch1/VehSpd/Spd") == "km/h"
    assert len(canvas._unit_groups()) == 2

    # 覆盖单位为同单位 degC + 3 位小数，验证同单位合并与格式化生效
    canvas.set_signal_display_override(
        "ch1/VehSpd/Spd", unit_override="degC", decimals_override=3,
    )
    assert canvas.effective_unit("ch1/VehSpd/Spd") == "degC"
    assert canvas.original_unit("ch1/VehSpd/Spd") == "km/h"
    assert canvas.effective_decimals("ch1/VehSpd/Spd") == 3
    groups = canvas._unit_groups()
    assert len(groups) == 1 and groups[0][0] == "degC"
    assert plot_view._fmt_legend_val(12.3, decimals=3) == "12.300"

    # 还原默认
    canvas.set_signal_display_override(
        "ch1/VehSpd/Spd", unit_override=None, decimals_override=None,
    )
    assert canvas.effective_unit("ch1/VehSpd/Spd") == "km/h"
    assert canvas.effective_decimals("ch1/VehSpd/Spd") is None


# =========================================================================
# Item 6：参考线右侧按钮清晰文案 + 删除撤销
# =========================================================================

def test_item6_ref_line_clear_buttons_and_undo(qapp, tmp_path, monkeypatch):
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.quiet_dialogs = False
        win.show()
        ws = win.preview_workspace
        line = plot_view.ReferenceLine(
            id="ref_warn_42",
            target_key="ch1/BattTemp/Temp1",
            value=42.5,
            label="告警阈值",
            color="#E64B35",
        )
        ws.canvas.add_reference_line(line)
        ws._sync_ref_lines_panel()

        panel = ws.axis_view_panel
        btn_texts = [b.text() for b in panel.findChildren(QToolButton)]
        assert "编辑" in btn_texts
        assert "删除" in btn_texts

        # 删除并触发 Toast 撤销回调
        deleted_capture: list = []
        ws.ref_line_deleted.connect(lambda removed: deleted_capture.append(removed))
        ws._on_delete_ref_line_requested("ref_warn_42")
        assert len(ws.canvas.reference_lines()) == 0
        assert len(deleted_capture) == 1
        assert deleted_capture[0].label == "告警阈值"

        # 通过 Toast 的撤销按钮回调还原参考线
        assert win.toast._on_action is not None
        win.toast._on_action()
        restored = ws.canvas.reference_lines()
        assert len(restored) == 1
        assert restored[0].label == "告警阈值"
        assert math.isclose(restored[0].value, 42.5)
    finally:
        win.close()


# =========================================================================
# Item 7：多标签页视图 + 共享 PlotSession 零重建懒切换
# =========================================================================

def test_item7_multi_tabs_and_shared_session_lazy_switch(qapp, tmp_path, monkeypatch):
    win = _make_window(tmp_path, monkeypatch)
    try:
        _populate_demo_tree(win, DEMO_DBC)
        win.uncheck_all_items()
        _check_keys(win, ["ch1/VehSpd/Spd"])
        assert len(win._view_tabs) == 1

        # 新建、重命名、复制、重排标签页
        idx2 = win.create_view_tab("热管理")
        assert idx2 == 1
        assert win._active_tab_index == 1
        assert win._selected_order == []  # 新标签页独立选择
        _check_keys(win, ["ch1/BattTemp/Temp1"])

        win.rename_view_tab(1, "电池温升")
        assert win._view_tabs[1].title == "电池温升"

        dup_idx = win.duplicate_view_tab(1)
        assert len(win._view_tabs) == 3
        assert win._view_tabs[dup_idx].selected_keys == ["ch1/BattTemp/Temp1"]

        # 切回标签页 0，验证原信号选择完好
        win.switch_view_tab(0)
        assert win._selected_order == ["ch1/VehSpd/Spd"]

        # 绑定真实 PlotSession，验证跨标签页切换复用同一 session 对象（零重解析）
        session = core.open_plot_session({
            "blf_paths": [str(MULTI_BLF)],
            "dbc_by_channel": {1: str(DEMO_DBC)},
            "selected": {"1": {"VehSpd": ["Spd"], "BattTemp": ["Temp1"]}},
            "time_format": "relative_s",
            "cache_dir": str(tmp_path / "cache"),
        })
        try:
            info = session.info()
            win.preview_workspace.set_session(
                session, info,
                config={"time_format": "relative_s"},
                active_tab_keys=["ch1/VehSpd/Spd"],
            )
            sess_id = id(win.preview_workspace._session)
            win.switch_view_tab(1)
            assert id(win.preview_workspace._session) == sess_id
            assert win.preview_workspace.canvas.keys() == ["ch1/BattTemp/Temp1"]

            # 时间轴联动开关：关闭时切回已访问标签页应命中跨页视窗缓存（0 次 view() FFI，不拉起后台线程）
            win._on_link_time_toggled(False)
            win.preview_workspace.canvas.request_view(coarse=False)
            win.switch_view_tab(0)
            win.preview_workspace.canvas.request_view(coarse=False)
            win.switch_view_tab(1)
            vc_before = win.preview_workspace.canvas._view_call_count
            win.switch_view_tab(0)
            assert id(win.preview_workspace._session) == sess_id
            assert win.preview_workspace.canvas._view_call_count == vc_before
            assert win.preview_workspace._add_worker is None

            # 时间轴联动开关：开启后切换标签页同步 X 视窗
            win._on_link_time_toggled(True)
            win.preview_workspace.canvas._view = (0.05, 0.25)
            win.switch_view_tab(1)
            win.switch_view_tab(0)
            assert id(win.preview_workspace._session) == sess_id
            vx = win.preview_workspace.canvas._view
            assert math.isclose(vx[0], 0.05, abs_tol=1e-6)

            # Ctrl+W / close_view_tab：关闭当前页回到已访问视图应零 view() FFI、不拉起后台线程，
            # 且时间轴联动开启时同步保留当前视窗；关闭非当前页不触发任何重绘或 FFI
            win._on_link_time_toggled(False)
            win.switch_view_tab(2)
            win.preview_workspace.canvas.request_view(coarse=False)
            idx_tmp = win.create_view_tab("临时页")
            assert idx_tmp == 3
            idx_bg = win.create_view_tab("后台页", switch=False)
            assert idx_bg == 4
            vc_before_bg = win.preview_workspace.canvas._view_call_count
            assert win.close_view_tab(idx_bg) is True
            assert win.preview_workspace.canvas._view_call_count == vc_before_bg
            vc_before_close = win.preview_workspace.canvas._view_call_count
            assert win.close_view_tab(idx_tmp) is True
            assert win._active_tab_index == 2
            assert win.preview_workspace.canvas._view_call_count == vc_before_close
            assert win.preview_workspace._add_worker is None
            assert win._selected_order == ["ch1/BattTemp/Temp1"]

            # 时间轴联动开启时，关闭当前页也保留联动视窗
            win._on_link_time_toggled(True)
            idx_link = win.create_view_tab("联动关闭页")
            win.preview_workspace.canvas._view = (0.04, 0.20)
            assert win.close_view_tab(idx_link) is True
            assert math.isclose(win.preview_workspace.canvas._view[0], 0.04, abs_tol=1e-6)
        finally:
            win.preview_workspace.clear_session()

        # 关闭其他标签页只保留当前 1 个
        win.close_other_view_tabs(0)
        assert len(win._view_tabs) == 1
    finally:
        win.close()


# =========================================================================
# Item 8：高频信号建议气泡（衰减 / 同名降级 / 隐藏 / 开关）
# =========================================================================

def test_item8_frequent_signals_store_and_bar(qapp, tmp_path, monkeypatch):
    store = signal_history.SignalHistoryStore(path=tmp_path / "signal_history.v1")
    store.record(["ch1/VehSpd/Spd", "ch1/VehSpd/Spd", "ch1/BattTemp/Temp1"])

    # 精确匹配
    exact = store.suggest(
        ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp1", "ch1/VehSpd/SpdValid"],
        exclude_keys={"ch1/BattTemp/Temp1"},
    )
    assert [it["key"] for it in exact] == ["ch1/VehSpd/Spd"]

    # 更换通道/DBC 后按信号名降级匹配
    fallback = store.suggest(
        ["ch2/NewMsg/Spd"],
        exclude_keys=set(),
    )
    assert [it["key"] for it in fallback] == ["ch2/NewMsg/Spd"]
    assert fallback[0]["exact"] is False

    # 忽略后不再推荐
    store.dismiss("ch1/VehSpd/Spd")
    after_dismiss = store.suggest(
        ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp1"],
        exclude_keys=set(),
    )
    assert "ch1/VehSpd/Spd" not in [it["key"] for it in after_dismiss]

    # GUI 集成：开关与点击添加
    win = _make_window(tmp_path, monkeypatch)
    try:
        _populate_demo_tree(win, DEMO_DBC)
        win.uncheck_all_items()
        win._signal_history.record(["ch1/VehSpd/Spd"])
        win._refresh_frequent_suggestions()
        assert len(win.frequent_signals_bar.suggestions()) >= 1
        win._on_frequent_signal_clicked("ch1/VehSpd/Spd")
        assert "ch1/VehSpd/Spd" in win._selected_order

        win._on_frequent_signals_toggled(False)
        assert not win._show_frequent_signals_enabled
        assert win.frequent_signals_bar.isHidden()
    finally:
        win.close()


# =========================================================================
# Item 9：Rust 端计算信号（安全白名单 + 11 预设 + 真实 PlotSession 求值/view/stats/xy/filter）
# =========================================================================

def test_item9_computed_expr_security_and_real_rust_session(tmp_path):
    # 1) AST 白名单安全检查：禁止注入代码、属性访问、lambda、未登记函数
    for bad in [
        "__import__('os').system('echo hi')",
        "A.__class__",
        "(lambda x: x)(A)",
        "eval('1+1')",
        "unknown_fn(A)",
    ]:
        with pytest.raises(computed_expr.ExprCompileError):
            computed_expr.compile_expression(bad, var_map={"A": "ch1/VehSpd/Spd"})

    # 2) 所有 11 个预设都能编译
    assert len(computed_expr.COMPUTED_PRESETS) >= 10
    for preset in computed_expr.COMPUTED_PRESETS:
        bindings = {"A": "ch1/VehSpd/Spd"}
        if preset.needs_b:
            bindings["B"] = "ch1/BattTemp/Temp1"
        ast_obj, deps = computed_expr.compile_expression(preset.expr, var_map=bindings)
        assert isinstance(ast_obj, dict) and "op" in ast_obj
        assert "ch1/VehSpd/Spd" in deps

    # 3) 真实 BLF + DBC 会话端到端测试 Rust 计算引擎
    session = core.open_plot_session({
        "blf_paths": [str(MULTI_BLF)],
        "dbc_by_channel": {1: str(DEMO_DBC)},
        "selected": {"1": {"VehSpd": ["Spd"], "BattTemp": ["Temp1", "Temp2"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "calc_cache"),
    })
    try:
        info = session.info()
        sig_keys = [s["key"] for s in info["signals"]]
        assert "ch1/VehSpd/Spd" in sig_keys
        assert "ch1/BattTemp/Temp1" in sig_keys

        # 3a) A - B（默认 union + ZOH，与 CANalyzer 一致）
        spec_diff = computed_expr.ComputedSignalSpec(
            key="calc/spd_minus_temp",
            name="SpdMinusTemp",
            expr="A - B",
            vars={"A": "ch1/VehSpd/Spd", "B": "ch1/BattTemp/Temp1"},
            unit="u",
            align_mode="union",
        )
        spec_json, _deps, _missing = computed_expr.build_rust_spec_json(spec_diff)
        preview = session.preview_computed_signal(spec_json)
        assert preview["ok"] is True
        assert preview["count"] > 0
        added = session.add_computed_signal(spec_json)
        assert added["ok"] is True
        assert added["key"] == "calc/spd_minus_temp"
        assert added["count"] == preview["count"]

        # 3b) 有状态算子 & 固定频对齐 & 触发对齐
        for idx, (expr_txt, mode, trig, hz) in enumerate([
            ("diff(A)", "union", "", 100.0),
            ("integral(A)", "union", "", 100.0),
            ("lowpass(A, 0.25)", "union", "", 100.0),
            ("movavg(A, 3)", "union", "", 100.0),
            ("delay(A, 1)", "union", "", 100.0),
            ("where(A >= 0, A * 2, 0)", "trigger", "ch1/VehSpd/Spd", 100.0),
            ("A + B", "fixed", "", 50.0),
        ]):
            sp = computed_expr.ComputedSignalSpec(
                key=f"calc/op_{idx}",
                name=f"Op{idx}",
                expr=expr_txt,
                vars={"A": "ch1/VehSpd/Spd", "B": "ch1/BattTemp/Temp1"},
                align_mode=mode,
                trigger_key=trig,
                fixed_hz=hz,
            )
            sp_json, _, _ = computed_expr.build_rust_spec_json(sp)
            res = session.add_computed_signal(sp_json)
            assert res["ok"] is True
            assert res["count"] > 0

        # 3c) view / stats / xy_series / set_signal_filter / remove 全部一等支持
        t_min, t_max = float(info["t_min"]), float(info["t_max"])
        view = session.view(t_min, t_max, 120)
        view_keys = {s["key"] for s in view["series"]}
        assert "calc/spd_minus_temp" in view_keys

        st = session.stats(["calc/spd_minus_temp"])
        assert len(st) == 1 and st[0]["count"] == added["count"]

        xy = session.xy_series("ch1/VehSpd/Spd", ["calc/spd_minus_temp"], t_min, t_max)
        assert len(xy["series"]) == 1 and len(xy["series"][0]["y"]) > 0

        flt = session.set_signal_filter(
            "calc/spd_minus_temp", {"mode": "range", "min": -1e6, "max": 1e6}
        )
        assert flt["kept"] > 0
        assert flt["stats"]["count"] > 0

        assert session.remove_computed_signal("calc/spd_minus_temp") is True
        assert session.remove_computed_signal("calc/spd_minus_temp") is False
    finally:
        session.close()


# =========================================================================
# Item 10：P5 体验打磨（配置搜索选择器 / 快捷键速查 / 移出撤销 / JSON 拖入 / 动态提示）
# =========================================================================

def test_item10_ux_polish(qapp, tmp_path, monkeypatch):
    # 动态部件提示完整映射
    assert set(plot_view._SelectedSignalList._PART_TOOLTIPS.keys()) == {"check", "dot", "gear", "remove"}

    win = _make_window(tmp_path, monkeypatch)
    try:
        win.quiet_dialogs = False
        win.show()
        _populate_demo_tree(win, DEMO_DBC)
        _check_keys(win, ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp1"])
        p1 = win.save_preset("高速标定方案")
        p2 = win.save_preset("低温热管理方案")
        assert p1.is_file() and p2.is_file()

        # PresetPickerDialog 搜索过滤
        presets_found, _ = preset_store.scan_presets()
        dlg = gui_main.PresetPickerDialog(
            presets_found,
            title="加载配置",
            action_text="加载",
            preview_reader=win._read_preview_settings,
            parent=win,
        )
        assert dlg.list_widget.count() == 2
        dlg.edit_search.setText("热管理")
        assert dlg.list_widget.count() == 1
        dlg._accept_current()
        assert dlg.selected_preset().name == "低温热管理方案"
        dlg.close()

        # ShortcutsDialog 构造不崩（支持中英双语标题）
        sc_dlg = gui_main.ShortcutsDialog(win)
        assert sc_dlg.windowTitle() == gui_main.i18n.tr("快捷键与操作速查")
        sc_dlg.close()

        # 移出信号后通过撤销恢复
        win._on_selected_remove_requested(["ch1/VehSpd/Spd"])
        assert "ch1/VehSpd/Spd" not in win._selected_order
        assert win.toast._on_action is not None
        win.toast._on_action()
        assert "ch1/VehSpd/Spd" in win._selected_order

        # 拖入外部 .json 预设文件可直接导入并应用
        win.quiet_dialogs = True
        win.current_preset_name = None
        ext_json = tmp_path / "shared_preset.json"
        preset_store.export_preset_file(p1, ext_json)
        assert win._handle_external_files_drop([str(ext_json)]) is True
        assert win.current_preset_name == "高速标定方案"
    finally:
        win.close()


# =========================================================================
# Item 11：第一性原理 X-Y 信号选择（先选 X 再选 Y / 显式「绘制」按钮 / 一键互换 / 叠加 Y）
#          + 计算信号弹窗防崩溃 + 新建空白标签页快速选择已加载信号
# =========================================================================

def test_item11_first_principles_xy_selector(qapp, tmp_path, monkeypatch):
    win = _make_window(tmp_path, monkeypatch)
    try:
        # 1) 验证已选信号栏头部已移除易遮挡的 btn_add_computed，计算信号对话框交互与短信号名插入正常
        assert not hasattr(win.selected_panel, "btn_add_computed")
        dlg_one = computed_expr.ComputedSignalDialog(
            available_signals=[
                {"key": "ch1/VehSpd/Spd", "signal": "Spd", "message": "VehSpd", "unit": "km/h"},
                {"key": "ch1/BattTemp/Temp1", "signal": "Temp1", "message": "BattTemp", "unit": "degC"},
            ],
            parent=win,
        )
        try:
            assert dlg_one.windowTitle() == "新建计算信号 (ƒ)"
            dlg_one._on_clear_expr()
            assert dlg_one.edit_expr.text() == ""
            dlg_one._insert_snippet("abs()", -1)
            dlg_one.list_signals.setCurrentRow(0)
            dlg_one._on_insert_selected_signal()
            assert dlg_one.edit_expr.text() == "abs([Spd])"
            assert dlg_one._compiled_ok is True
            assert "Spd" in dlg_one.lbl_status.text()
            dlg_one.btn_toggle_examples.setChecked(True)
            assert not dlg_one._examples_box.isHidden()
        finally:
            dlg_one.close()

        session = core.open_plot_session({
            "blf_paths": [str(MULTI_BLF)],
            "dbc_by_channel": {1: str(DEMO_DBC)},
            "selected": {"1": {"VehSpd": ["Spd", "SpdValid"], "BattTemp": ["Temp1", "Temp2"]}},
            "time_format": "relative_s",
            "cache_dir": str(tmp_path / "xy_cache"),
        })
        try:
            info = session.info()
            ws = win.preview_workspace
            ws.set_session(session, info, config={"time_format": "relative_s"})

            # 2) 工具栏一键进入 X-Y 模式：显示控制条但不自动触发重算，等待点击「绘制」
            ws.set_x_mode("xy")
            assert ws._stage_stack.currentWidget() is ws.xy_canvas
            assert not ws._xy_bar.isHidden()
            assert ws._btn_xy_mode.isChecked()
            assert ws.xy_canvas.series_data() == []  # 尚未点「绘制」，不自动计算

            # 选 X 轴、选 Y 轴也不自动重算；点击「绘制」后精准绘制 1 对 1
            ws.set_xy_signal("ch1/VehSpd/Spd")
            ws.set_xy_y_signal("ch1/BattTemp/Temp1")
            assert ws.xy_canvas.series_data() == []
            assert ws.combo_xy_bar_x.currentData() == "ch1/VehSpd/Spd"
            assert ws.combo_xy_bar_y.currentData() == "ch1/BattTemp/Temp1"
            assert ws.axis_view_panel.combo_x_signal.currentData() == "ch1/VehSpd/Spd"
            assert ws.axis_view_panel.combo_y_signal.currentData() == "ch1/BattTemp/Temp1"

            ws.plot_xy_now()
            assert [s["key"] for s in ws.xy_canvas.series_data()] == ["ch1/BattTemp/Temp1"]

            # 一键互换 X <-> Y 后标记待重新绘制，点击「绘制」更新曲线
            ws.swap_xy_signals()
            assert ws._xy_x_key == "ch1/BattTemp/Temp1"
            assert ws._xy_y_keys == ["ch1/VehSpd/Spd"]
            assert "●" in ws.btn_xy_bar_plot.text()
            ws.plot_xy_now()
            assert [s["key"] for s in ws.xy_canvas.series_data()] == ["ch1/VehSpd/Spd"]
            assert ws.btn_xy_bar_plot.text() == "绘制"

            # 可选叠加第 2 条 Y 信号与清空叠加
            ws.toggle_xy_extra_y("ch1/BattTemp/Temp2", True)
            assert ws._xy_y_keys == ["ch1/VehSpd/Spd", "ch1/BattTemp/Temp2"]
            assert "叠加 +1" in ws.btn_xy_bar_extra_y.text()
            ws.plot_xy_now()
            assert len(ws.xy_canvas.series_data()) == 2
            ws.clear_xy_extra_y()
            ws.plot_xy_now()
            assert ws._xy_y_keys == ["ch1/VehSpd/Spd"]
            assert len(ws.xy_canvas.series_data()) == 1

            # 选 Y == 当前 X 时自动互换
            ws.set_xy_y_signal("ch1/BattTemp/Temp1")
            assert ws._xy_x_key == "ch1/VehSpd/Spd"
            assert ws._xy_y_keys == ["ch1/BattTemp/Temp1"]

            # 点击车道模式按钮自动退回 T-Y 模式并隐藏 X-Y 选择条
            ws.apply_mode("lanes")
            assert ws._x_mode == "time"
            assert ws._xy_bar.isHidden()
            assert not ws._btn_xy_mode.isChecked()

            # 3) 新建空白标签页时自动展示「从已加载信号快速添加」内联选择器
            _populate_demo_tree(win, DEMO_DBC)
            win.create_view_tab("快速视图")
            assert ws._stage_stack.currentWidget() is ws._empty_tab_picker
            assert ws._empty_tab_picker.list_widget.count() >= 2
            # 选中一条已加载信号后一键添加，立刻切回画布展示
            ws._empty_tab_picker.signals_chosen.emit(["ch1/VehSpd/Spd"])
            assert "ch1/VehSpd/Spd" in win._selected_order
            assert ws._stage_stack.currentWidget() is ws.scroll
        finally:
            win.preview_workspace.clear_session()
    finally:
        win.close()
