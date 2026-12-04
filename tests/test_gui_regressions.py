#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：主窗口、预设存储、主题切换与曲线画布（离屏 PySide6）。

覆盖我们在两轮审查中修复的关键 P0 与交互问题：
1. Ch9+ 通道绑定 DBC 不再触发 CHANNEL_CHOICES IndexError，且清除缺失红字态；
2. 搜索报文名可完整显示其下全部子信号；搜索信号名点「全选/全不选」绝不误伤隐藏信号；
3. clear_dbc_bindings 完整重置 missing_dbc_channels / channel_summary / 全选框；
4. _mark_all 传入 error=None 时清空旧错误；
5. 取消分表且选中重采样频率时，隐藏合并警告；
6. 预设 safe_name 拦截 Windows 保留设备名（CON/NUL/COM1 等）；
7. PlotCanvas 在 unix_s 口径下将时间坐标归一化到相对秒，曲线正确落入绘图区；
8. PlotCanvas 对单点信号、1e16 大常值、1e12 超大时间戳与 pending 统计安全渲染不崩；
9. PlotCanvas 恢复已保存 mode、双主题切换同步刷新画布与颜色；
10. PreviewWindow 关闭时正确释放会话并清理孤儿 worker，不泄漏。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import main as gui_main  # noqa: E402
from gui import plot_view  # noqa: E402
from gui import presets as preset_store  # noqa: E402
from gui import theme_tokens  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-gui"])
    assert isinstance(app, QApplication)
    gui_main.load_theme(app, theme_tokens.LIGHT_MODE)
    return app


def _make_window(tmp_path: Path, monkeypatch) -> gui_main.MainWindow:
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "cfg"))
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
                    "frame_count": 500,
                    "cycle_ms": 10.0,
                    "signals": [
                        {"name": "Spd", "unit": "km/h", "bit_len": 16, "byte_order": "intel",
                         "is_signed": False, "factor": 0.01, "offset": 0.0},
                        {"name": "SpdValid", "unit": "", "bit_len": 1, "byte_order": "intel",
                         "is_signed": False, "factor": 1.0, "offset": 0.0},
                    ],
                },
                {
                    "id": 0x1A2,
                    "id_hex": "0x1A2",
                    "name": "BattTemp",
                    "frame_count": 0,
                    "cycle_ms": None,
                    "signals": [
                        {"name": "Temp1", "unit": "degC", "bit_len": 8, "byte_order": "motorola",
                         "is_signed": True, "factor": 1.0, "offset": 0.0},
                    ],
                },
            ],
        }
    }
    win._populate_signal_tree()


def test_ch9_dbc_binding_no_index_error_and_clears_missing(qapp, tmp_path: Path, monkeypatch) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        dbc = tmp_path / "ch9.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        win._add_channel(9)
        win.missing_dbc_channels.add(9)

        captured_titles: list[str] = []

        def fake_open(parent, title, start_dir, flt):
            captured_titles.append(title)
            return str(dbc), flt

        monkeypatch.setattr(gui_main.QFileDialog, "getOpenFileName", fake_open)
        win.add_dbc_dialog(9)

        assert captured_titles == ["为 Ch9 选择 DBC"]
        assert win.dbc_by_channel[9] == str(dbc.resolve())
        assert 9 not in win.missing_dbc_channels
        # 单通道移除不影响其它通道
        win.bind_dbc_to_channel(1, str(dbc))
        win.remove_channel_dbc(9)
        assert 9 not in win.dbc_by_channel
        assert 1 in win.dbc_by_channel
    finally:
        win.close()


def test_search_message_shows_children_and_select_all_preserves_hidden(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        dbc = tmp_path / "demo.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        _populate_demo_tree(win, dbc)
        assert win.build_selection() == {
            "1": {"VehSpd": ["Spd", "SpdValid"], "BattTemp": ["Temp1"]}
        }

        # 1) 搜索报文名 "BattTemp" → 其子信号 Temp1 必须可见
        win.signal_proxy.set_keyword("BattTemp")
        visible_names = [item.data(gui_main.SIG_ROLE) for item in win._visible_signal_items()]
        assert visible_names == ["Temp1"]

        # 2) 搜索信号名 "SpdValid" 并取消全选 → 只取消 SpdValid，不能误取消同报文隐藏的 Spd 与 Temp1！
        win.signal_proxy.set_keyword("SpdValid")
        assert [i.data(gui_main.SIG_ROLE) for i in win._visible_signal_items()] == ["SpdValid"]
        win._set_visible_checked(False)
        win.signal_proxy.set_keyword("")
        assert win.build_selection() == {
            "1": {"VehSpd": ["Spd"], "BattTemp": ["Temp1"]}
        }

        # 3) 搜索 CAN ID "0x123" 也能命中 VehSpd 及其子信号
        win.signal_proxy.set_keyword("0x123")
        visible_by_id = [i.data(gui_main.SIG_ROLE) for i in win._visible_signal_items()]
        assert set(visible_by_id) == {"Spd", "SpdValid"}

        # 4) 隐藏0帧过滤掉 BattTemp (frame_count=0)
        win.signal_proxy.set_keyword("")
        win.signal_proxy.set_hide_zero_frame(True)
        visible_nonzero = [i.data(gui_main.SIG_ROLE) for i in win._visible_signal_items()]
        assert "Temp1" not in visible_nonzero and "Spd" in visible_nonzero
    finally:
        win.close()


def test_mark_all_and_resample_hint_and_clear_dbc(qapp, tmp_path: Path, monkeypatch) -> None:
    win = _make_window(tmp_path, monkeypatch)
    try:
        blf = tmp_path / "a.blf"
        blf.write_bytes(b"LOGG")
        win.add_blf_paths([str(blf)])
        win._mark_all(gui_main.STATUS_FAILED, "old error")
        assert win.entries[0].error == "old error"
        win._mark_all(gui_main.STATUS_PARSING)
        assert win.entries[0].error is None

        # 取消分表且未选重采样 → 警告可见；选了 10Hz 重采样 → 警告自动隐藏
        win.chk_split.setChecked(False)
        assert win.lbl_merge_warning.isVisibleTo(win) is True
        win.combo_resample.setCurrentIndex(2)  # 10 Hz
        assert win.lbl_merge_warning.isVisibleTo(win) is False

        # clear_dbc_bindings 必须清空 missing_dbc_channels 与 channel_summary
        dbc = tmp_path / "demo.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        _populate_demo_tree(win, dbc)
        win.missing_dbc_channels.add(1)
        monkeypatch.setattr(gui_main.QMessageBox, "question",
                            lambda *a, **kw: gui_main.QMessageBox.StandardButton.Yes)
        win.clear_dbc_bindings()
        assert not win.missing_dbc_channels
        assert not win.channel_summary
        assert win._visible_signal_states() == (0, 0)
    finally:
        win.close()


def test_presets_reject_windows_reserved_names() -> None:
    for bad in ("CON", "nul", "PRN.json", "COM1", "lpt9", "   ..."):
        with pytest.raises(preset_store.PresetError):
            preset_store.safe_name(bad)
    assert preset_store.safe_name("BMS_项目A") == "BMS_项目A"


def test_plot_canvas_unix_s_edge_cases_and_mode_restore(qapp) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.closed = False
            self.removed: list[str] = []

        def view(self, t0: float, t1: float, width: int) -> dict:
            # 模拟 unix_s 会话返回带 raw_min 偏移的 Unix 秒时间戳
            return {
                "t": [1_700_000_000.0, 1_700_000_000.5, 1_700_000_001.0],
                "series": [
                    {"key": "ch1/M/ConstHuge", "min": [1e16, 1e16, 1e16],
                     "max": [1e16, 1e16, 1e16], "mean": [1e16, 1e16, 1e16]},
                    {"key": "ch1/M/SinglePt", "min": [42.0, None, None],
                     "max": [42.0, None, None], "mean": [42.0, None, None]},
                ],
            }

        def set_time_format(self, fmt: str) -> None:
            pass

        def remove_signals(self, keys: list[str]) -> None:
            self.removed.extend(keys)

        def prefetch_status(self) -> dict:
            return {"busy": False, "done": 0, "total": 0}

        def close(self) -> None:
            self.closed = True

    sess = FakeSession()
    info = {
        "t_min": 1_700_000_000.0,
        "t_max": 1_700_000_001.0,
        "t_min_str": "2023-11-14 22:13:20.000000",
        "t_max_str": "2023-11-14 22:13:21.000000",
        "signals": [
            {"key": "ch1/M/ConstHuge", "channel": 1, "message": "M",
             "signal": "ConstHuge", "unit": "V", "cached": True},
            {"key": "ch1/M/SinglePt", "channel": 1, "message": "M",
             "signal": "SinglePt", "unit": "A", "cached": True},
        ],
    }
    stats = [
        {"key": "ch1/M/ConstHuge", "count": 3, "vmin": 1e16, "vmax": 1e16, "pending": False},
        {"key": "ch1/M/SinglePt", "count": 0, "vmin": 0.0, "vmax": 0.0, "pending": True},
    ]
    win = plot_view.PreviewWindow(
        sess,
        info=info,
        stats=stats,
        initial_keys=["ch1/M/ConstHuge", "ch1/M/SinglePt"],
        time_format="unix_s",
        format_meta={"raw_min": 1_700_000_000.0, "raw_max": 1_700_000_001.0,
                     "abs_min_str": info["t_min_str"], "abs_max_str": info["t_max_str"]},
        view_settings={"mode": "multi_axis"},
    )
    try:
        win.resize(900, 560)
        win.show()
        qapp.processEvents()
        # 1) mode 必须从 view_settings 恢复为 multi_axis
        assert win.canvas.mode == "multi_axis"
        # 2) unix_s 缓存时间必须已归一化到 [0, 1] 相对秒空间
        c = win.canvas.cache_for("ch1/M/ConstHuge")
        assert c is not None and c.times == [0.0, 0.5, 1.0]
        # 3) pending=True 的 SinglePt 必须忽略 0..0 占位统计并回落缓存值 42.0
        lo, hi = win.canvas._series_range("ch1/M/SinglePt")
        assert lo < 42.0 < hi
        # 4) 1e16 大常值 + 单点信号 + 超大时间戳 1e12 均不抛异常（ZeroDivisionError / OverflowError）
        assert "1000000000000" in plot_view.format_axis_time(1e12, "absolute", info["t_min_str"])
        img = QImage(win.canvas.size(), QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        win.canvas.render(painter, QPoint(0, 0))
        painter.end()
        # 5) 隐藏信号必须调用 session.remove_signals
        win.set_signal_visible("ch1/M/SinglePt", False)
        assert "ch1/M/SinglePt" in sess.removed
        # 6) 切换主题必须平滑刷新
        gui_main.load_theme(qapp, theme_tokens.DARK_MODE)
        win.apply_theme()
        gui_main.load_theme(qapp, theme_tokens.LIGHT_MODE)
        win.apply_theme()
    finally:
        win.close()
    assert sess.closed is True


def test_plot_canvas_sparse_buckets_connect_lines(qapp) -> None:
    """低频信号或放大视口产生间隔 NaN 空像素桶时，line 与 step 模式都必须连线可见。"""
    nan = float("nan")

    class SparseSession:
        def view(self, t0: float, t1: float, width: int) -> dict:
            return {
                "t": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8],
                "series": [
                    {
                        "key": "ch2/BMS/PackCurrent",
                        "min": [10.0, nan, nan, nan, 50.0, nan, nan, nan, 25.0],
                        "max": [10.0, nan, nan, nan, 50.0, nan, nan, nan, 25.0],
                        "mean": [10.0, nan, nan, nan, 50.0, nan, nan, nan, 25.0],
                    }
                ],
            }

        def set_time_format(self, fmt: str) -> None:
            pass

        def remove_signals(self, keys: list[str]) -> None:
            pass

        def prefetch_status(self) -> dict:
            return {"busy": False, "done": 0, "total": 0}

        def close(self) -> None:
            pass

    info = {
        "t_min": 0.0,
        "t_max": 0.8,
        "t_min_str": "",
        "t_max_str": "",
        "signals": [
            {"key": "ch2/BMS/PackCurrent", "channel": 2, "message": "BMS",
             "signal": "PackCurrent", "unit": "A", "cached": True},
        ],
    }
    stats = [{"key": "ch2/BMS/PackCurrent", "count": 3, "vmin": 10.0, "vmax": 50.0, "pending": False}]
    win = plot_view.PreviewWindow(
        SparseSession(),
        info=info,
        stats=stats,
        initial_keys=["ch2/BMS/PackCurrent"],
        time_format="relative_s",
    )
    try:
        win.resize(800, 420)
        win.show()
        qapp.processEvents()
        for style_name in ("line", "step"):
            win.canvas.set_series_line_style("ch2/BMS/PackCurrent", style_name)
            entry = win.canvas._ensure_geometry("ch2/BMS/PackCurrent")
            assert entry is not None
            assert entry["path"].boundingRect().width() > 100.0
            assert entry["path"].boundingRect().height() > 10.0
            assert entry["single_pt"] is None
    finally:
        win.close()


def test_v3_dual_mode_switch_and_option_a_eye_separation(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """双模式切换共享同一 SignalTreeView；方案 A 眼睛隐藏不取消导出勾选；批量取消同步画布。"""
    from gui import check_delegate

    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        dbc = tmp_path / "demo.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        _populate_demo_tree(win, dbc)
        ts = [0.0, 1.0, 2.0]
        win.preview_workspace.set_static_data({
            "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "VehSpd", "signal": "Spd", "unit": "km/h",
                 "t": ts, "min": [0.0, 50.0, 80.0], "max": [0.0, 50.0, 80.0],
                 "mean": [0.0, 50.0, 80.0], "count": 3, "vmin": 0.0, "vmax": 80.0},
                {"channel": 1, "message": "VehSpd", "signal": "SpdValid", "unit": "",
                 "t": ts, "min": [1.0, 1.0, 1.0], "max": [1.0, 1.0, 1.0],
                 "mean": [1.0, 1.0, 1.0], "count": 3, "vmin": 1.0, "vmax": 1.0},
            ],
        })
        win.switch_workspace("preview", animate=False)
        assert win.mode_switch.current_key() == "preview"
        assert win.signal_view.parentWidget() is win.preview_tree_slot
        delegate = win.signal_view.itemDelegate()
        assert delegate._show_eye is True

        # 方案 A：隐藏 SpdValid 的画布曲线，不影响导出勾选集合
        win.preview_workspace.set_signal_visible("ch1/VehSpd/SpdValid", False)
        qapp.processEvents()
        assert "SpdValid" in win.build_selection()["1"]["VehSpd"]
        spd_valid_item = next(
            i for i in win._visible_signal_items() if i.data(gui_main.SIG_ROLE) == "SpdValid"
        )
        assert spd_valid_item.data(check_delegate.PLOT_VIS_ROLE) is False

        # 切换到转换模式：同一个 SignalTreeView 迁入转换页且关闭眼睛模式、开启元信息列
        win.switch_workspace("convert", animate=False)
        assert win.mode_switch.current_key() == "convert"
        assert win.signal_view.parentWidget() is win.convert_tree_slot
        assert delegate._show_eye is False
        assert delegate._show_meta is True

        # 批量取消全选必须同步清空画布可见信号
        win._set_visible_checked(False)
        qapp.processEvents()
        assert win.build_selection() == {}
        assert not win.preview_workspace.visible_keys()
    finally:
        win.close()


def test_v3_animated_settings_drawer_nonzero_width(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """P0 回归：开启动效时，非布局叠加的全局设置抽屉必须随动画展开到非零宽度并贴齐右缘。"""
    theme_tokens.set_reduce_motion(False)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1200, 760)
        win.show()
        qapp.processEvents()
        win.open_settings_dialog()
        # 推进动画至结束（测试确定性）
        anim = win.settings_drawer._anim
        if anim.state() == anim.State.Running:
            anim.setCurrentTime(anim.duration())
        qapp.processEvents()
        assert win.settings_drawer.isVisible()
        assert win.settings_drawer.width() >= 300
        assert win.settings_drawer.geometry().right() >= win.width() - 2
    finally:
        theme_tokens.set_reduce_motion(True)
        win.close()


def test_v3_preview_workspace_cursor_rebuild_and_style_theme(qapp) -> None:
    """CursorReadoutDrawer 重建不残留重叠子控件，ChartStyleDrawer 主题切换同步更新色板。"""
    gui_main.load_theme(qapp, theme_tokens.LIGHT_MODE)
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1000, 620)
        ws.show()
        ts = [0.0, 1.0, 2.0]
        ws.set_static_data({
            "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "A", "unit": "V",
                 "t": ts, "min": [1.0, 2.0, 3.0], "max": [1.0, 2.0, 3.0], "mean": [1.0, 2.0, 3.0]},
                {"channel": 1, "message": "M", "signal": "B", "unit": "A",
                 "t": ts, "min": [4.0, 5.0, 6.0], "max": [4.0, 5.0, 6.0], "mean": [4.0, 5.0, 6.0]},
            ],
        })
        ws.drawer.open_page("cursor", animate=False)
        ws.canvas.set_ab_mode(True)
        ws.canvas._cursor_a = 0.0
        ws.canvas._cursor_b = 2.0
        ws.canvas._publish_readout()
        ws.set_signal_visible("ch1/M/B", False)
        ws.set_signal_visible("ch1/M/B", True)
        # 确保 _body 下不存在残留未解绑的旧 _CursorReadoutRow
        live_rows = [
            c for c in ws.cursor_drawer._body.findChildren(plot_view._CursorReadoutRow)
            if c.parentWidget() is ws.cursor_drawer._body
        ]
        assert len(live_rows) == 2

        # 主题切换必须同步刷新 ChartStyleDrawer 的色板颜色
        light_swatch0 = ws.style_drawer._swatch_buttons[0][1]
        gui_main.load_theme(qapp, theme_tokens.DARK_MODE)
        ws.apply_theme()
        dark_swatch0 = ws.style_drawer._swatch_buttons[0][1]
        assert light_swatch0 != dark_swatch0
        assert dark_swatch0 == theme_tokens.DARK_PALETTE.series_palette[0]
    finally:
        gui_main.load_theme(qapp, theme_tokens.LIGHT_MODE)
        ws.shutdown()
        ws.close()


def test_v3_plot_maximize_collapses_both_sides_and_preserves_ab_cursors(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """预览模式一键最大化同时收起左右侧栏且保留 A/B 游标，再按恢复原面板。"""
    from gui import icons as ui_icons

    assert not ui_icons.icon("maximize", size=14).isNull()
    assert not ui_icons.icon("minimize", size=14).isNull()
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1200, 760)
        ts = [0.0, 1.0, 2.0]
        win.preview_workspace.set_static_data({
            "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "Spd", "unit": "km/h",
                 "t": ts, "min": [0.0, 50.0, 80.0], "max": [0.0, 50.0, 80.0], "mean": [0.0, 50.0, 80.0]},
            ],
        })
        win.switch_workspace("preview", animate=False)
        win.preview_workspace.canvas.set_ab_mode(True)
        win.preview_workspace.canvas._cursor_a = 0.5
        win.preview_workspace.canvas._cursor_b = 1.5
        win.preview_workspace.drawer.open_page("cursor", animate=False)
        win.show()
        qapp.processEvents()

        # 最大化：左右两侧栏全部收起，但 A/B 游标线保持开启与原位置
        win._toggle_plot_maximize(True)
        qapp.processEvents()
        assert win._plot_maximized is True
        assert win._preview_sidebar_open is False
        assert not win.preview_workspace.drawer.is_open()
        assert win.preview_workspace.canvas._ab_enabled is True
        assert win.preview_workspace.canvas._cursor_a == 0.5
        assert win.preview_workspace.canvas._cursor_b == 1.5

        # 还原：恢复左侧信号栏与右侧游标读数抽屉
        win._toggle_plot_maximize(False)
        qapp.processEvents()
        assert win._plot_maximized is False
        assert win._preview_sidebar_open is True
        assert win.preview_workspace.drawer.is_open()
        assert win.preview_workspace.drawer.active_page() == "cursor"

        # 最大化后若手动展开左栏，应自动退出最大化态
        win._toggle_plot_maximize(True)
        win._set_preview_sidebar_open(True, animate=False)
        assert win._plot_maximized is False
        assert win.preview_workspace.btn_maximize.isChecked() is False
    finally:
        win.close()

