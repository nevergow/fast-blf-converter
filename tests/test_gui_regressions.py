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
        win.canvas.fit_all()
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
        ws.set_legend_visible(True)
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


def test_bug1_curve_stays_visible_when_zoomed_between_samples(qapp) -> None:
    """Bug #1 回归：放大到相邻采样点之间（窗内 0 帧）时，折线与阶梯曲线均不得消失；车道跨行框选仅缩 X。"""
    from PySide6.QtCore import QPointF, QRectF

    canvas = plot_view.PlotCanvas()
    try:
        canvas.resize(640, 360)
        canvas.set_static_data({
            "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "SigA", "unit": "V",
                 "t": [0.0, 1.0, 2.0], "min": [10.0, 50.0, 20.0],
                 "max": [10.0, 50.0, 20.0], "mean": [10.0, 50.0, 20.0]},
                {"channel": 1, "message": "M", "signal": "SigB", "unit": "A",
                 "t": [0.0, 1.0, 2.0], "min": [0.0, 5.0, 10.0],
                 "max": [0.0, 5.0, 10.0], "mean": [0.0, 5.0, 10.0]},
            ],
        }, max_initial=None)
        key = "ch1/M/SigA"
        # 严格缩放到帧 0 (t=0.0) 与帧 1 (t=1.0) 之间的空白窗 [0.4, 0.6]
        canvas._view = [0.4, 0.6]
        canvas._cache = canvas._cache_from_static()
        canvas._data_version += 1
        canvas._geometry.clear()
        cache = canvas._cache[key]
        for line_style in ("line", "step"):
            canvas.set_series_line_style(key, line_style)
            entry = canvas._ensure_geometry(key)
            assert entry is not None
            assert entry["path"].elementCount() >= 2, f"{line_style} 模式下窗内 0 帧线段不得消失"
            assert entry["path"].boundingRect().width() > 100.0
            # 读数在窗内 0 帧处也能精确插值/保持
            val = canvas._sample_at_time(cache, 0.5, line_style=line_style)
            assert val is not None
            if line_style == "line":
                assert abs(val - 30.0) < 1e-6
            else:
                assert abs(val - 10.0) < 1e-6

        # 纯锚点缓存（模拟 PlotSession.view 窗内 0 帧返回 left/right 锚点）
        canvas._cache[key] = plot_view.SeriesCache(
            key, [], [], [], [],
            left_anchor=(0.0, 10.0), right_anchor=(1.0, 50.0),
        )
        canvas._data_version += 1
        canvas._geometry.clear()
        canvas.set_series_line_style(key, "line")
        entry_anchor = canvas._ensure_geometry(key)
        assert entry_anchor is not None
        assert entry_anchor["path"].elementCount() >= 2, "纯左右锚点缓存也必须画出跨窗线段"
        assert entry_anchor["path"].boundingRect().width() > 100.0

        # 车道模式下跨车道框选应自动识别为仅缩 X 轴
        canvas.set_mode("lanes")
        lanes = canvas._lane_rects()
        assert len(lanes) == 2
        p_top = QPointF(120.0, lanes[0][1].center().y())
        p_bot = QPointF(300.0, lanes[1][1].center().y())
        assert canvas._selection_is_x_only(QRectF(p_top, p_bot).normalized()) is True
    finally:
        canvas.close()


def test_bug2_and_bug6_preview_splitters_and_blf_panel_prominent(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug #2 & #6 回归：预览左侧栏含 BLF / 其他数据 / DBC 三栏，右侧图例栏支持拖拽缩放。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1280, 820)
        win.switch_workspace("preview", animate=False)
        win.show()
        qapp.processEvents()

        assert win.preview_splitter.count() == 2
        assert win.preview_sidebar_splitter.count() == 3
        assert win.blf_panel.isVisible() is True
        assert win.external_side_panel.isVisible() is True
        assert win.dbc_side_panel.isVisible() is True
        # v1.0 默认隐藏右侧图例栏以提供全宽画布；显式展开时右栏仍正常挂载
        assert win.preview_workspace.is_legend_visible() is False
        win.preview_workspace.set_legend_visible(True)
        qapp.processEvents()
        assert win.selected_panel.isVisible() is True
        assert win.selected_panel.parentWidget() is win.preview_workspace._right_splitter
        assert win.btn_blf_accordion_add.isVisible() is True

        # 验证水平与垂直 splitter 均可拖拽调尺寸
        win.preview_splitter.setSizes([380, 890])
        qapp.processEvents()
        assert win.preview_sidebar.width() >= 340

        win.preview_sidebar_splitter.setSizes([180, 110, 370])
        qapp.processEvents()
        assert win.blf_panel.height() >= 140
        assert win.external_side_panel.height() >= 80
        assert win.dbc_side_panel.height() >= 300
    finally:
        win.close()


def test_bug3_drag_hover_selects_channel_and_drops_dbc(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug #3 回归：拖入 .dbc 悬停在通道行上实时高亮并选中该通道，松手即绑定到该通道。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1200, 760)
        win.switch_workspace("preview", animate=False)
        win.show()
        qapp.processEvents()

        ch3_item = win._channel_item(3)
        ch3_proxy = win.signal_proxy.mapFromSource(win.signal_model.indexFromItem(ch3_item))
        rect = win.signal_view.visualRect(ch3_proxy)
        assert not rect.isNull()

        hovered = win.signal_view.highlight_drop_at_viewport_pos(rect.center())
        assert hovered == 3
        assert win.signal_view.drop_hover_channel() == 3
        assert win.signal_view.currentIndex() == ch3_proxy

        dbc = tmp_path / "powertrain.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        assert win._handle_external_files_drop([str(dbc)], hovered) is True
        assert win.dbc_by_channel.get(3) == str(dbc.resolve())
    finally:
        win.close()


def test_bug4_chart_style_drawer_fits_without_clipping(qapp) -> None:
    """Bug #4 回归：加载全局 QSS 后 ChartStyleDrawer 内容宽度严格不超 304px 抽屉，不再右缘裁切。"""
    for mode in (theme_tokens.DARK_MODE, theme_tokens.LIGHT_MODE):
        gui_main.load_theme(qapp, mode)
        ws = plot_view.PreviewWorkspace()
        try:
            ws.resize(1100, 680)
            ws.set_static_data({
                "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
                "series": [
                    {"channel": 1, "message": "VeryLongMessageNameForCanFdBus",
                     "signal": "ExtremelyLongSignalNameThatPreviouslyOverflowedDrawerWidth",
                     "unit": "km/h",
                     "t": [0.0, 1.0, 2.0], "min": [0.0, 50.0, 80.0],
                     "max": [0.0, 50.0, 80.0], "mean": [0.0, 50.0, 80.0]},
                ],
            })
            ws.show()
            ws.set_legend_visible(True)
            ws.drawer.open_page("style", animate=False)
            qapp.processEvents()

            vp_w = ws.style_drawer._scroll.viewport().width()
            body_w = ws.style_drawer._body.sizeHint().width()
            assert body_w <= ws.drawer.target_width(), (
                f"{mode} 模式下 style_drawer body sizeHint={body_w}px 超出抽屉宽度 {ws.drawer.target_width()}px"
            )
            for btn, _color in ws.style_drawer._swatch_buttons:
                assert btn.width() <= 26, f"色块被全局 QPushButton min-width 撑大：{btn.width()}px"
                assert btn.geometry().right() <= vp_w + 2
        finally:
            ws.shutdown()
            ws.close()
    gui_main.load_theme(qapp, theme_tokens.LIGHT_MODE)


def test_bug5_blf_files_can_be_deleted_in_both_modes(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug #5 回归：已添加的 BLF 文件在预览栏与转换队列中均可单个删除与一键清空。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        f1 = tmp_path / "a.blf"
        f2 = tmp_path / "b.blf"
        f1.write_bytes(b"LOGG" + b"\x00" * 16)
        f2.write_bytes(b"LOGG" + b"\x00" * 32)
        assert win.add_blf_paths([str(f1), str(f2)]) == 2
        assert win.blf_side_list.count() == 2
        assert win.file_tree.topLevelItemCount() == 2
        assert win._blf_side_stack.currentIndex() == 1
        assert win.btn_queue_remove.isEnabled() is True
        assert win.btn_blf_side_clear.isEnabled() is True

        # 单个删除
        win._remove_single_file(str(f1.resolve()))
        assert len(win.entries) == 1
        assert win.blf_side_list.count() == 1
        assert win.file_tree.topLevelItemCount() == 1

        # 清空全部
        win.clear_files()
        assert len(win.entries) == 0
        assert win.blf_side_list.count() == 0
        assert win._blf_side_stack.currentIndex() == 0
    finally:
        win.close()


def test_bug7_preview_requires_explicit_start_no_auto_import(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug #7 回归：切预览/扫描完成/勾选信号绝不自动导入 BLF，必须点击显式「开始预览」按钮。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    started: list[bool] = []
    monkeypatch.setattr(win, "start_plot_preview", lambda *a, **kw: started.append(True))
    try:
        win.quiet_dialogs = False
        win.show()
        dbc = tmp_path / "demo.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        blf = tmp_path / "demo.blf"
        blf.write_bytes(b"LOGG" + b"\x00" * 16)

        # 未加 BLF 时开始按钮禁用
        _populate_demo_tree(win, dbc)
        win.switch_workspace("preview", animate=False)
        qapp.processEvents()
        assert win.preview_workspace.btn_empty_start.isEnabled() is False

        # 加入 BLF 后仍不自动加载，但显式「开始预览」按钮启用
        win.add_blf_paths([str(blf)])
        win._on_auto_preview_timeout()
        qapp.processEvents()
        assert started == [], "绝不能在添加 BLF / 勾选信号后自动触发 start_plot_preview"
        assert win.preview_workspace.btn_start_preview.isEnabled() is True
        assert win.preview_workspace.btn_empty_start.isEnabled() is True

        # 点击开始预览按钮触发加载
        win.preview_workspace.btn_empty_start.click()
        assert started == [True]
    finally:
        win.close()


def test_bug8_selected_signals_panel_more_than_3_double_click_and_drag(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug #8 回归：独立「已选信号」栏、解除 3 信号默认上限、双击选信号、拖入添加与拖拽排序。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        dbc = tmp_path / "six.dbc"
        dbc.write_text('VERSION ""\n', encoding="utf-8")
        win.dbc_by_channel[1] = str(dbc)
        win.channel_summary = {
            "1": {
                "dbc": str(dbc),
                "messages": [
                    {
                        "id": 0x100, "id_hex": "0x100", "name": "MsgA",
                        "frame_count": 100, "cycle_ms": 10.0,
                        "signals": [
                            {"name": f"S{i}", "unit": "V", "bit_len": 16,
                             "byte_order": "little", "is_signed": False,
                             "factor": 1.0, "offset": 0.0}
                            for i in range(1, 7)
                        ],
                    }
                ],
            }
        }
        win._populate_signal_tree()
        win.switch_workspace("preview", animate=False)
        assert win.selected_panel.count() == 6

        # 1) 解除 3 信号默认上限：PreviewWorkspace 一次展示全部 6 条信号（≤ WORKSPACE_DEFAULT_MAX_VISIBLE=12）
        ts = [0.0, 1.0, 2.0]
        win.preview_workspace.set_static_data({
            "t_min": 0.0, "t_max": 2.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "MsgA", "signal": f"S{i}", "unit": "V",
                 "t": ts, "min": [float(i)] * 3, "max": [float(i)] * 3, "mean": [float(i)] * 3}
                for i in range(1, 7)
            ],
        })
        assert win.preview_workspace.canvas.visible_count() == 6

        # 2) 双击 DBC 树信号：已选 → 取消勾选并从已选栏移除；再双击 → 重新勾选并回到已选栏
        s6_item = win._find_signal_item("ch1/MsgA/S6")
        assert s6_item is not None
        s6_idx = win.signal_proxy.mapFromSource(win.signal_model.indexFromItem(s6_item))
        win._on_signal_double_clicked(s6_idx)
        assert win.selected_panel.count() == 5
        assert "ch1/MsgA/S6" not in win.selected_panel.keys()
        win._on_signal_double_clicked(s6_idx)
        assert win.selected_panel.count() == 6
        assert "ch1/MsgA/S6" in win.selected_panel.keys()

        # 3) 从已选栏移出 S5，再模拟从 DBC 树拖入到第 0 行
        win._on_selected_remove_requested(["ch1/MsgA/S5"])
        assert win.selected_panel.count() == 5
        assert win._find_signal_item("ch1/MsgA/S5").checkState() == Qt.CheckState.Unchecked
        win._on_signals_dragged_in(["ch1/MsgA/S5"], 0)
        assert win.selected_panel.count() == 6
        assert win.selected_panel.keys()[0] == "ch1/MsgA/S5"
        assert win.preview_workspace.canvas.keys()[0] == "ch1/MsgA/S5"

        # 4) 在已选栏切换画布可见性（Option A：不取消 DBC 勾选）
        win._on_selected_visibility_toggled("ch1/MsgA/S1", False)
        assert win.preview_workspace.is_signal_visible("ch1/MsgA/S1") is False
        assert win._find_signal_item("ch1/MsgA/S1").checkState() == Qt.CheckState.Checked
    finally:
        win.close()


def test_ux_collapsible_sidebar_sections_and_ergonomics(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """交互顺手性回归：BLF / 其他数据 / DBC / 已选信号均可折叠展开、Ctrl+F 自动展开 DBC、+DBC 选通道、画布 Shift+滚轮平移。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1280, 820)
        win.switch_workspace("preview", animate=False)
        win.show()
        qapp.processEvents()

        # 默认左侧两栏展开；v1.0 默认收起右侧常驻栏，支持一键展开与收起
        assert win.is_sidebar_section_collapsed("blf") is False
        assert win.is_sidebar_section_collapsed("other") is False
        assert win.is_sidebar_section_collapsed("dbc") is False
        assert win.preview_workspace.is_legend_visible() is False

        # 折叠 BLF：高度缩至 34px 标题栏，释放全部空间给 DBC 栏
        win.set_sidebar_section_collapsed("blf", True)
        qapp.processEvents()
        assert win.blf_panel.height() <= 36
        assert win._blf_side_stack.isVisible() is False
        assert win.dbc_side_panel.height() >= 450

        # 折叠 DBC 后再 Ctrl+F：自动展开已折叠的 DBC 栏
        win.set_sidebar_section_collapsed("dbc", True)
        qapp.processEvents()
        assert win.dbc_side_panel.height() <= 36
        assert win.dbc_side_body.isVisible() is False
        win._focus_search_edit()
        qapp.processEvents()
        assert win.is_sidebar_section_collapsed("dbc") is False
        assert win.dbc_side_body.isVisible() is True

        # 右侧图例栏可一键收起与恢复
        win.preview_workspace.set_legend_visible(False)
        qapp.processEvents()
        assert win.preview_workspace.is_legend_visible() is False
        win.preview_workspace.set_legend_visible(True)
        qapp.processEvents()
        assert win.preview_workspace.is_legend_visible() is True

        # +DBC 快捷按钮：Ch1 已绑定时自动选首个未绑定通道 Ch2
        picked: list[int] = []
        monkeypatch.setattr(win, "add_dbc_dialog", lambda ch: picked.append(int(ch)))
        win.dbc_by_channel[1] = str(tmp_path / "c1.dbc")
        win.signal_view.setCurrentIndex(win.signal_proxy.index(-1, -1))
        win.add_dbc_quick_dialog()
        assert picked == [2]

        # 画布 Shift+滚轮横向平移不改变窗口跨度但移动时间范围
        canvas = win.preview_workspace.canvas
        canvas.set_static_data({
            "t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "S", "unit": "V",
                 "t": [0.0, 5.0, 10.0], "min": [0.0, 10.0, 5.0],
                 "max": [0.0, 10.0, 5.0], "mean": [0.0, 10.0, 5.0]},
            ],
        }, max_initial=None)
        canvas.set_view_window(2.0, 4.0, coarse=False, push_undo=False)
        before_v = list(canvas._view)
        canvas.pan_pixels(-100.0, fetch=False)
        assert canvas._view[0] > before_v[0]
        assert abs((canvas._view[1] - canvas._view[0]) - 2.0) < 1e-6
    finally:
        win.close()


def test_ux_manual_parse_buttons_and_single_dbc_parse(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug 2 & 8：禁用自动解析，BLF/DBC 顶部均提供 ▶/■ 手动开始/停止按钮，并支持单 DBC 单独解析与并行合并。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.quiet_dialogs = False
        win.show()
        qapp.processEvents()
        assert win.preview_btn_rescan.isEnabled() is False
        assert win.btn_blf_parse_toggle.isEnabled() is False

        dbc1 = tmp_path / "ch1.dbc"
        dbc1.write_text('VERSION ""\n', encoding="utf-8")
        win.bind_dbc_to_channel(1, str(dbc1))
        # 绝不自动启动解析定时器或后台线程
        assert win._auto_parse_timer.isActive() is False
        assert win.scan_worker is None
        assert win.dbc_worker is None
        assert win.preview_btn_rescan.isEnabled() is True

        # 标记单通道解析中状态只影响对应通道
        dbc2 = tmp_path / "ch2.dbc"
        dbc2.write_text('VERSION ""\n', encoding="utf-8")
        win.bind_dbc_to_channel(2, str(dbc2))
        win._mark_dbc_nodes_status(gui_main.DBC_STATUS_PARSING, channels={2})
        assert gui_main.DBC_STATUS_PENDING in win._channel_item(1).child(0).text()
        assert gui_main.DBC_STATUS_PARSING in win._channel_item(2).child(0).text()

        # 独立 BLF 与 DBC 结果合并：先 DBC Ch1，再单独 DBC Ch2，再 BLF 观测帧数
        win._dbc_parse_target_channels = [1]
        win._on_dbc_parse_ok({
            "channels": {
                "1": {
                    "dbc": str(dbc1), "dbc_error": None, "dbc_note": None,
                    "messages": [{"id": 256, "id_hex": "0x100", "is_extended": False,
                                  "name": "Msg1", "cycle_ms": None, "frame_count": 0,
                                  "is_fd": False, "signals": [{"name": "Sig1", "unit": "V",
                                  "bit_len": 8, "is_signed": False, "byte_order": "intel",
                                  "factor": 1.0, "offset": 0.0}]}],
                }
            }
        })
        win._dbc_parse_target_channels = [2]
        win._on_dbc_parse_ok({
            "channels": {
                "2": {
                    "dbc": str(dbc2), "dbc_error": None, "dbc_note": None,
                    "messages": [{"id": 512, "id_hex": "0x200", "is_extended": False,
                                  "name": "Msg2", "cycle_ms": None, "frame_count": 0,
                                  "is_fd": False, "signals": [{"name": "Sig2", "unit": "A",
                                  "bit_len": 8, "is_signed": False, "byte_order": "intel",
                                  "factor": 1.0, "offset": 0.0}]}],
                }
            }
        })
        # 两个通道均保留在 channel_summary 中，单解析 Ch2 绝不覆盖 Ch1
        assert "1" in win.channel_summary and "2" in win.channel_summary
        assert win.channel_summary["1"]["messages"][0]["name"] == "Msg1"
        assert win.channel_summary["2"]["messages"][0]["name"] == "Msg2"

        # 随后 BLF 扫描完成并入真实帧数
        win._on_scan_ok({
            "files": [],
            "channels": {
                "1": {
                    "dbc": None, "dbc_error": None, "dbc_note": None,
                    "messages": [{"id": 256, "id_hex": "0x100", "is_extended": False,
                                  "name": "ID_0x100", "cycle_ms": 10.0, "frame_count": 42,
                                  "is_fd": False, "signals": []}],
                }
            }
        })
        assert win.channel_summary["1"]["messages"][0]["name"] == "Msg1"
        assert win.channel_summary["1"]["messages"][0]["frame_count"] == 42
    finally:
        win.close()


def test_bug1_collapse_all_three_sidebar_sections_stays_pinned_top(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug 1：同时折叠 BLF / 其他数据 / DBC 三栏时，标题栏紧贴顶部（y≈0）不下移，且展开后正常恢复。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.resize(1280, 820)
        win.switch_workspace("preview", animate=False)
        win.show()
        qapp.processEvents()

        win.set_sidebar_section_collapsed("blf", True)
        win.set_sidebar_section_collapsed("other", True)
        win.set_sidebar_section_collapsed("dbc", True)
        qapp.processEvents()

        assert win.blf_panel.y() <= 4
        assert win.blf_panel.height() <= 36
        assert win.external_side_panel.height() <= 36
        assert win.external_scroll.isVisible() is False
        assert win.dbc_side_panel.height() <= 36
        assert win.preview_sidebar_splitter.y() <= 4
        assert win.preview_sidebar_splitter.height() <= 120

        # 重新展开任一栏：底部占位隐藏，分栏恢复占满侧栏高度
        win.set_sidebar_section_collapsed("dbc", False)
        qapp.processEvents()
        assert win.dbc_side_panel.height() >= 160
        assert win.preview_sidebar_splitter.height() >= 400
    finally:
        win.close()


def test_bug3_bug4_blf_delete_during_scan_and_multiselect_batch_delete(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug 3 & 4：BLF 解析进行中可删除文件，且支持预览侧栏多选批量删除。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.switch_workspace("preview", animate=False)
        win.show()
        files = []
        for idx in range(3):
            p = tmp_path / f"rec_{idx}.blf"
            p.write_bytes(b"LOGG" + b"\x00" * 68)
            files.append(str(p))
        win.add_blf_paths(files)
        qapp.processEvents()
        assert len(win.entries) == 3

        # 模拟 BLF 正在解析（scan_worker 运行中）
        cancelled = []

        class _FakeScanWorker:
            def __init__(self, paths):
                self.blf_paths = paths
                self._running = True

            def isRunning(self):
                return self._running

            def cancel(self):
                cancelled.append(True)
                self._running = False

            def deleteLater(self):
                pass

        win.scan_worker = _FakeScanWorker([e.path for e in win.entries])
        win._refresh_action_state()

        # 解析中多选前 2 个 BLF 并通过顶部批量移除按钮删除
        win.blf_side_list.item(0).setSelected(True)
        win.blf_side_list.item(1).setSelected(True)
        qapp.processEvents()
        assert win.btn_blf_side_remove.isEnabled() is True
        win.btn_blf_side_remove.click()
        qapp.processEvents()

        assert len(win.entries) == 1
        assert cancelled == [True]
        win.scan_worker = None
    finally:
        win.close()


def test_bug5_bug6_drag_second_dbc_and_blf_drop_feedback(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    """Bug 5 & 6：拖入第二个 DBC 不会覆盖 Ch1 且自动分配 Ch2；拖入 BLF 有高亮反馈。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.switch_workspace("preview", animate=False)
        win.show()
        qapp.processEvents()

        dbc1 = tmp_path / "first.dbc"
        dbc2 = tmp_path / "second.dbc"
        dbc1.write_text('VERSION ""\n', encoding="utf-8")
        dbc2.write_text('VERSION ""\n', encoding="utf-8")

        # 拖入第 1 个 DBC → 绑定到 Ch1
        assert win._handle_external_files_drop([str(dbc1)], hovered_ch=None) is True
        assert 1 in win.dbc_by_channel

        # 即使当前树焦点停留在 Ch1 上，拖入第 2 个 DBC（未悬停特定通道行）也应自动绑定到 Ch2 而不覆盖 Ch1
        ch1_idx = win.signal_proxy.mapFromSource(win.signal_model.indexFromItem(win._channel_item(1)))
        win.signal_view.setCurrentIndex(ch1_idx)
        assert win._handle_external_files_drop([str(dbc2)], hovered_ch=None) is True
        assert Path(win.dbc_by_channel[1]).name == "first.dbc"
        assert Path(win.dbc_by_channel[2]).name == "second.dbc"

        # Bug 6：BLF 拖拽高亮态切换与空态文案提示
        win._set_blf_drop_active(True)
        assert bool(win.blf_panel.property("dropActive")) is True
        assert "松开" in win.btn_blf_empty_add.text()
        win._set_blf_drop_active(False)
        assert bool(win.blf_panel.property("dropActive")) is False
    finally:
        win.close()


def test_bug10_axis_wheel_zoom_both_in_and_out(qapp) -> None:
    """Bug 10：在 Y 轴和 X 轴上滑动滚轮既能放大也能缩小（不再被默认全量范围锁死无法缩小）。"""
    canvas = plot_view.PlotCanvas()
    canvas.resize(900, 420)
    canvas.set_static_data({
        "t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "",
        "series": [
            {"channel": 1, "message": "M", "signal": "S", "unit": "V",
             "t": [0.0, 5.0, 10.0], "min": [0.0, 10.0, 5.0],
             "max": [0.0, 10.0, 5.0], "mean": [0.0, 10.0, 5.0]},
        ],
    }, max_initial=None)
    canvas.fit_all()
    key = canvas.visible_keys()[0]

    # 1) Y 轴：初始全量视口下，滚轮向下（delta < 0）应能缩小曲线（扩大 Y 跨度），向上应能放大
    y0_lo, y0_hi = canvas.effective_y_range(key)
    y0_span = y0_hi - y0_lo
    bands = canvas._y_axis_bands()
    assert bands, "应存在 Y 轴命中区域"
    y_center = bands[0][2].center()
    canvas.wheel_at(y_center, -120)
    y_out_lo, y_out_hi = canvas.effective_y_range(key)
    assert (y_out_hi - y_out_lo) > y0_span * 1.1, "Y 轴滚轮缩小未生效"
    canvas.wheel_at(y_center, +120)
    y_back_lo, y_back_hi = canvas.effective_y_range(key)
    assert (y_back_hi - y_back_lo) < (y_out_hi - y_out_lo) * 0.9, "Y 轴滚轮放大未生效"

    # 2) X 轴：初始全量视口下，滚轮向下（delta < 0）应能缩小曲线（扩大 X 跨度），向上应能放大
    x0_span = canvas._view[1] - canvas._view[0]
    x_center = canvas._time_axis_band().center()
    canvas.wheel_at(x_center, -120)
    x_out_span = canvas._view[1] - canvas._view[0]
    assert x_out_span > x0_span * 1.1, "X 轴滚轮缩小未生效"
    canvas.wheel_at(x_center, +120)
    x_back_span = canvas._view[1] - canvas._view[0]
    assert x_back_span < x_out_span * 0.9, "X 轴滚轮放大未生效"


def test_v4_unit_lanes_mode_groups_same_units(qapp) -> None:
    """第 4 种显示模式：同单位合并（unit_lanes）将相同单位曲线融合至同一子图共享 Y 轴。"""
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1100, 680)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "SpeedA", "unit": "km/h",
                 "t": [0.0, 5.0, 10.0], "min": [0.0, 50.0, 100.0],
                 "max": [0.0, 50.0, 100.0], "mean": [0.0, 50.0, 100.0]},
                {"channel": 1, "message": "M", "signal": "SpeedB", "unit": "km/h",
                 "t": [0.0, 5.0, 10.0], "min": [10.0, 80.0, 120.0],
                 "max": [10.0, 80.0, 120.0], "mean": [10.0, 80.0, 120.0]},
                {"channel": 1, "message": "M", "signal": "Temp", "unit": "degC",
                 "t": [0.0, 5.0, 10.0], "min": [20.0, 25.0, 30.0],
                 "max": [20.0, 25.0, 30.0], "mean": [20.0, 25.0, 30.0]},
            ],
        })
        ws.show()
        qapp.processEvents()

        assert "unit_lanes" in ws._mode_buttons
        before_calls = ws.canvas.view_call_count
        ws.apply_mode("unit_lanes")
        qapp.processEvents()
        assert ws.canvas.mode == "unit_lanes"
        assert ws.canvas.view_call_count == before_calls

        groups = ws.canvas._unit_groups()
        assert len(groups) == 2
        assert groups[0][0] == "km/h" and len(groups[0][1]) == 2
        assert groups[1][0] == "degC" and len(groups[1][1]) == 1

        # 同单位曲线共享相同子图矩形与相同 Y 量程
        k_a, k_b = groups[0][1]
        assert ws.canvas._rect_for_key(k_a) == ws.canvas._rect_for_key(k_b)
        assert ws.canvas.effective_y_range(k_a) == ws.canvas.effective_y_range(k_b)
        # 渲染无异常
        pm = ws.canvas.grab()
        assert not pm.isNull()
    finally:
        ws.close()


def test_v4_absolute_time_cross_day_axis_and_delta(qapp) -> None:
    """CANalyzer 风格绝对时间 X 轴：跨天自动检测、带日期刻度与跨天 Δt 格式。"""
    # 跨 2 天（2026-12-07 20:00:00 -> 2026-12-09 20:00:00，共 172800 秒）
    assert plot_view._format_delta_time(172800.0 + 3661.5) == "+2天 1h 1m 1.50s"
    tick_with_date = plot_view.format_tick_time(
        86400.0 + 3600.0, "absolute", "2026-12-07 20:00:00.000000",
        decimals=0, include_date=True,
    )
    assert tick_with_date == "12-08 21:00:00"

    canvas = plot_view.PlotCanvas(time_format="absolute")
    try:
        canvas.resize(900, 420)
        canvas.set_static_data({
            "t_min": 0.0, "t_max": 172800.0,
            "t_min_str": "2026-12-07 20:00:00.000000",
            "t_max_str": "2026-12-09 20:00:00.000000",
            "series": [
                {"channel": 1, "message": "M", "signal": "Volt", "unit": "V",
                 "t": [0.0, 86400.0, 172800.0],
                 "min": [12.0, 13.0, 12.5], "max": [12.0, 13.0, 12.5], "mean": [12.0, 13.0, 12.5]},
            ],
        }, time_format="absolute", max_initial=None)
        canvas.set_view_window(0.0, 172800.0, coarse=False, push_undo=False)
        assert canvas._view_is_cross_day() is True
        pm = canvas.grab()
        assert not pm.isNull()
    finally:
        canvas.close()


def test_v4_pure_drag_single_and_ab_cursors_no_click_jump(qapp) -> None:
    """单游尺 C 与 A/B 双游标均采用纯拖拽（空白点击不跳位），且实时刷新右侧图例 Y 值列。"""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1100, 680)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 10.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "Sig1", "unit": "V",
                 "t": [0.0, 2.5, 5.0, 7.5, 10.0],
                 "min": [0.0, 25.0, 50.0, 75.0, 100.0],
                 "max": [0.0, 25.0, 50.0, 75.0, 100.0],
                 "mean": [0.0, 25.0, 50.0, 75.0, 100.0]},
            ],
        })
        ws.selected_panel.set_items([
            {"key": "ch1/M/Sig1", "signal": "Sig1", "unit": "V", "channel": 1,
             "message": "M", "color": "#4FC3F7", "visible": True, "pending": False},
        ], session_active=True)
        ws.set_legend_visible(True)
        ws.canvas.set_view_window(0.0, 10.0, coarse=False, push_undo=False)
        ws.show()
        qapp.processEvents()

        # 1) 开启单游尺 C → 自动置于视口中点 5.0
        ws.btn_single_cursor.setChecked(True)
        qapp.processEvents()
        assert ws.canvas._cursor_c is not None
        assert abs(ws.canvas._cursor_c - 5.0) < 0.05
        assert ws.selected_panel._cursor_bar.isVisible() is True
        item = ws.selected_panel._items_by_key["ch1/M/Sig1"]
        assert "50" in str(item.data(plot_view._SEL_VAL_ROLE))

        # 2) 开启 A/B 游标 → 自动置于 25% 与 75%，不强弹底部抽屉
        ws.btn_ab.setChecked(True)
        qapp.processEvents()
        assert ws.canvas._cursor_a is not None and abs(ws.canvas._cursor_a - 2.5) < 0.05
        assert ws.canvas._cursor_b is not None and abs(ws.canvas._cursor_b - 7.5) < 0.05
        assert ws.drawer.is_open() is False

        # 3) 点击画布空白处（t≈1.0，远离 A/B/C）：绝不跳动 A / B / C 坐标！
        rect = ws.canvas._time_rect()
        blank_x = rect.left() + 0.08 * rect.width()
        blank_pt = QPointF(blank_x, rect.center().y())
        ev_down = QMouseEvent(
            QEvent.Type.MouseButtonPress, blank_pt, blank_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        ev_up = QMouseEvent(
            QEvent.Type.MouseButtonRelease, blank_pt, blank_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        )
        ws.canvas.mousePressEvent(ev_down)
        ws.canvas.mouseReleaseEvent(ev_up)
        assert abs(ws.canvas._cursor_a - 2.5) < 0.05
        assert abs(ws.canvas._cursor_b - 7.5) < 0.05
        assert abs(ws.canvas._cursor_c - 5.0) < 0.05

        # 4) 直接拖动游标 C 竖线到 t≈9.0 → C 平滑跟手移动并更新右侧 Y 值列
        c_x = rect.left() + 0.5 * rect.width()
        target_x = rect.left() + 0.9 * rect.width()
        start_pt = QPointF(c_x, rect.center().y())
        end_pt = QPointF(target_x, rect.center().y())
        ws.canvas.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, start_pt, start_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        ws.canvas.mouseMoveEvent(QMouseEvent(
            QEvent.Type.MouseMove, end_pt, end_pt,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        ws.canvas.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, end_pt, end_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        ))
        assert abs(ws.canvas._cursor_c - 9.0) < 0.2
    finally:
        ws.close()


def test_v4_right_legend_square_swatch_and_ondemand_style(qapp) -> None:
    """v0.9.1：右侧图例显示颜色+线型徽标，行内 ⚙ 弹出单曲线气泡浮层，下方平级「坐标轴与视图」可折叠。"""
    from PySide6.QtCore import QRect

    sample_rect = QRect(0, 0, 280, plot_view._SelectedSignalDelegate.ROW_H)
    dot = plot_view._SelectedSignalDelegate.dot_rect(sample_rect)
    assert dot.width() >= 18 and dot.height() >= 12
    gr = plot_view._SelectedSignalDelegate.gear_rect(sample_rect)
    assert gr.width() >= 20 and gr.height() >= 20

    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1100, 680)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 5.0, "t_min_str": "", "t_max_str": "",
            "series": [
                {"channel": 1, "message": "M", "signal": "RPM", "unit": "rpm",
                 "t": [0.0, 5.0], "min": [800.0, 2400.0], "max": [800.0, 2400.0], "mean": [800.0, 2400.0]},
            ],
        })
        ws.set_legend_visible(True)
        ws.show()
        qapp.processEvents()
        assert ws.drawer.is_open() is False
        # 点击某行 ⚙ 弹出单曲线样式气泡浮层并定位到该信号
        ws.selected_panel.style_requested.emit("ch1/M/RPM")
        qapp.processEvents()
        assert ws.curve_popover.isVisible() is True
        ws.curve_popover.hide()
        # 点击图例头部 ⚙ 折叠/展开平级「坐标轴与视图」栏
        assert ws.axis_view_panel.is_collapsed() is False
        ws.selected_panel.style_toggle_requested.emit()
        qapp.processEvents()
        assert ws.axis_view_panel.is_collapsed() is True
        ws.selected_panel.style_toggle_requested.emit()
        qapp.processEvents()
        assert ws.axis_view_panel.is_collapsed() is False
    finally:
        ws.curve_popover.hide()
        ws.close()


def test_v091_right_collapse_top_pin_and_double_click_single_cursor(qapp) -> None:
    """v0.9.1 回归：折叠图例与视图栏严格置顶；单游尺开启时双击画布定位游尺 C。"""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1100, 680)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 10.0, "t_min_str": "2026-01-15 10:00:00.000", "t_max_str": "2026-01-15 10:00:10.000",
            "series": [
                {"channel": 1, "message": "M", "signal": "Temp", "unit": "°C",
                 "t": [0.0, 5.0, 10.0], "min": [20.0, 45.0, 60.0], "max": [20.0, 45.0, 60.0], "mean": [20.0, 45.0, 60.0]},
            ],
        })
        ws.set_legend_visible(True)
        ws.show()
        qapp.processEvents()

        # 1) 折叠右侧两栏 → 底部弹性占位显身、splitter 锁死在顶部两行标题高度内
        ws.selected_panel.set_collapsed(True, emit=True)
        ws.axis_view_panel.set_collapsed(True, emit=True)
        qapp.processEvents()
        assert ws._right_bottom_fill.isVisible() is True
        assert ws._right_splitter.maximumHeight() <= 80
        assert ws.selected_panel.y() <= 4

        # 展开恢复
        ws.selected_panel.set_collapsed(False, emit=True)
        qapp.processEvents()
        assert ws._right_bottom_fill.isVisible() is False

        # 2) 单游尺模式下双击画布 → 单游尺 C 跳到双击处，不复位缩放
        ws.canvas.set_view_window(2.0, 8.0, coarse=False, push_undo=False)
        ws.btn_single_cursor.setChecked(True)
        qapp.processEvents()
        rect = ws.canvas._time_rect()
        target_pt = QPointF(rect.left() + 0.25 * rect.width(), rect.center().y())
        ev_dbl = QMouseEvent(
            QEvent.Type.MouseButtonDblClick, target_pt, target_pt,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        ws.canvas.mouseDoubleClickEvent(ev_dbl)
        assert ws.canvas._cursor_c is not None
        assert abs(ws.canvas._cursor_c - 3.5) < 0.15
        # 视口保持 [2.0, 8.0] 未被 fit_all 复位
        assert abs(ws.canvas._view[0] - 2.0) < 0.05 and abs(ws.canvas._view[1] - 8.0) < 0.05
    finally:
        ws.close()


def test_v091_ref_lines_common_axis_csv_absolute_and_xy_mode(qapp, tmp_path: Path) -> None:
    """v0.9.1 回归：平行参考线 + PNG 出图、Common Axis 共轴组无冲突融合、CSV 绝对时间与 X-Y 绘图。"""
    import csv

    ws = plot_view.PreviewWorkspace(time_format="absolute")
    try:
        ws.resize(1100, 680)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 10.0,
            "t_min_str": "2026-01-15 10:00:00.000", "t_max_str": "2026-01-15 10:00:10.000",
            "series": [
                {"channel": 1, "message": "M", "signal": "Speed", "unit": "km/h",
                 "t": [0.0, 5.0, 10.0], "min": [0.0, 60.0, 120.0], "max": [0.0, 60.0, 120.0], "mean": [0.0, 60.0, 120.0]},
                {"channel": 1, "message": "M", "signal": "Temp", "unit": "°C",
                 "t": [0.0, 5.0, 10.0], "min": [25.0, 50.0, 65.0], "max": [25.0, 50.0, 65.0], "mean": [25.0, 50.0, 65.0]},
                {"channel": 2, "message": "M2", "signal": "Volt", "unit": "V",
                 "t": [0.0, 5.0, 10.0], "min": [380.0, 390.0, 400.0], "max": [380.0, 390.0, 400.0], "mean": [380.0, 390.0, 400.0]},
            ],
        }, time_format="absolute")
        ws.show()
        qapp.processEvents()

        # 1) 平行参考线添加 + 渲染 + PNG 截图导出 + 持久化往返
        ref = plot_view.ReferenceLine(
            id="r1", target_key="ch1/M/Temp", value=55.0, label="过温上限",
            color="#E15759", pen_style="dash", width=2.0,
        )
        ws.add_reference_line(ref)
        qapp.processEvents()
        assert len(ws.canvas.reference_lines()) == 1
        png_path = tmp_path / "shot_with_ref.png"
        ws.export_view_png(str(png_path))
        assert png_path.exists() and png_path.stat().st_size > 100

        # 2) Common Axis 共轴分组（方案 A）：车道/同单位/叠加合并，单轴保留分组配置
        assert len(ws.canvas._lane_groups()) == 3
        ws.create_axis_group("工况对比", ["ch1/M/Speed", "ch1/M/Temp"])
        qapp.processEvents()
        assert len(ws.canvas._lane_groups()) == 2
        ws.apply_mode("unit_lanes")
        assert len(ws.canvas._unit_groups()) == 2
        ws.apply_mode("multi_axis")
        axes, _mapping = ws.canvas._multi_axes()
        assert len(axes) == 2
        ws.apply_mode("single_axis")
        assert "工况对比" in ws.canvas.axis_groups()
        ws.apply_mode("lanes")
        assert len(ws.canvas._lane_groups()) == 2

        # 3) 绝对时间口径绑定 CSV 导出
        csv_path = tmp_path / "abs_export.csv"
        ws.export_window_csv(str(csv_path))
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        assert rows[0][0] == "timestamp_abs"
        assert rows[1][0].startswith("2026-01-15 10:00:")

        # 4) 切换至 X-Y 自定义信号轴视图，点击绘制并导出
        ws.set_x_mode("xy")
        ws.plot_xy_now()
        qapp.processEvents()
        assert ws._stage_stack.currentWidget() is ws.xy_canvas
        assert len(ws.xy_canvas.series_data()) >= 1
        xy_csv = tmp_path / "xy_export.csv"
        ws.export_window_csv(str(xy_csv))
        assert xy_csv.exists() and xy_csv.stat().st_size > 10
        ws.set_x_mode("time")
        assert ws._stage_stack.currentWidget() is ws.scroll
    finally:
        ws.close()


def test_v091_blf_reimport_preserves_dbc_selection(qapp, tmp_path: Path, monkeypatch) -> None:
    """v0.9.1 回归：清空、移除或重新导入/扫描 BLF 文件后，DBC 信号的勾选状态不得被重置。"""
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        dbc = ROOT / "fixtures" / "demo.dbc"
        blf = ROOT / "fixtures" / "multi_channel.blf"
        if not (dbc.exists() and blf.exists()):
            pytest.skip("缺少示例夹具")
        win.dbc_by_channel[1] = str(dbc)
        win._dbc_parse_channels[1] = {
            "dbc": str(dbc),
            "messages": [
                {"name": "Engine", "id": 256, "id_hex": "0x100", "frame_count": 10,
                 "signals": [{"name": "RPM", "unit": "rpm"}, {"name": "Temp", "unit": "°C"}]},
            ],
        }
        win._rebuild_channel_summary()
        win._populate_signal_tree()

        # 只保留 RPM 勾选，取消勾选 Temp
        win._set_visible_checked(False)
        rpm_item = win._find_signal_item("ch1/Engine/RPM")
        assert rpm_item is not None
        rpm_item.setCheckState(Qt.CheckState.Checked)
        qapp.processEvents()
        before_sel = win.build_selection()
        assert before_sel == {"1": {"Engine": ["RPM"]}}

        # 添加 BLF 后清空、移除、再重新添加并模拟扫描完成：勾选必须保持不变
        win.add_blf_paths([str(blf)])
        win.clear_files()
        assert win.build_selection() == before_sel
        win.add_blf_paths([str(blf)])
        assert win.build_selection() == before_sel
        win._on_scan_ok({
            "files": [{"path": str(blf.resolve()), "ok": True}],
            "channels": {
                "1": {
                    "messages": [{"name": "Engine", "id": 256, "id_hex": "0x100", "frame_count": 42}],
                }
            },
        })
        assert win.build_selection() == before_sel
    finally:
        win.close()


def test_v091_rust_version_info_for_keys_and_xy_series(tmp_path: Path) -> None:
    """v0.9.1 回归：验证已安装的 Rust 扩展版本为 0.9.1，且 info_for_keys / xy_series / prefetch_status 字节进度可用。"""
    import fast_blf_core as core

    assert tuple(int(p) for p in core.version().split(".")[:3]) >= (0, 9, 1)
    blf = ROOT / "fixtures" / "multi_channel.blf"
    dbc = ROOT / "fixtures" / "demo.dbc"
    if not (blf.exists() and dbc.exists()):
        pytest.skip("缺少示例夹具")
    cfg = {
        "blf_paths": [str(blf)],
        "dbc_by_channel": {1: str(dbc)},
        "selected": {},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "cache"),
        "cache_budget_mb": 128,
    }
    session = core.open_plot_session(cfg)
    try:
        st = session.prefetch_status()
        assert "bytes_done" in st and "bytes_total" in st
        full_info = session.info()
        sigs = full_info.get("signals") or []
        assert len(sigs) >= 2
        keys = [s["key"] for s in sigs[:2]]
        sub_info = session.info_for_keys(keys)
        assert [s["key"] for s in sub_info["signals"]] == keys
        xy = session.xy_series(
            keys[0],
            [keys[1]],
            float(full_info["t_min"]),
            float(full_info["t_max"]),
            "zoh",
            2000,
            800,
            600,
        )
        assert xy["x_key"] == keys[0]
        assert len(xy["series"]) == 1
        assert xy["series"][0]["key"] == keys[1]
        assert len(xy["series"][0]["x"]) == len(xy["series"][0]["y"])
    finally:
        session.close()


def test_v4_streaming_partial_preview_and_core_hook(qapp, tmp_path: Path) -> None:
    """流式预览：Rust open_plot_session 在建缓存阶段发出 preview_chunk，画布提前显示并平滑更新。"""
    import fast_blf_core as core

    blf = ROOT / "fixtures" / "timefmt.blf"
    dbc = ROOT / "fixtures" / "timefmt.dbc"
    if not (blf.exists() and dbc.exists()):
        pytest.skip("缺少示例夹具")

    # 1) 验证 Rust 侧带 preview_keys 打开会话正常，且发出 preview_chunk 流式预览数据
    events: list[dict] = []
    cfg = {
        "blf_paths": [str(blf)],
        "dbc_by_channel": {1: str(dbc)},
        "selected": {},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "cache"),
        "cache_budget_mb": 128,
        "preview_keys": [],
    }
    # 先快速拿一个有效 key
    s0 = core.open_plot_session(cfg)
    info0 = s0.info()
    first_keys = [str(sig["key"]) for sig in (info0.get("signals") or []) if sig.get("key")][:3]
    s0.close()

    cfg2 = dict(cfg)
    cfg2["cache_dir"] = str(tmp_path / "cache_stream")
    cfg2["preview_keys"] = first_keys
    s1 = core.open_plot_session(cfg2, lambda p: events.append(dict(p)))
    s1.close()
    chunks = [e for e in events if e.get("stage") == "preview_chunk" and isinstance(e.get("partial_preview"), dict)]
    assert chunks, "未收到 Rust 流式 preview_chunk 回调"
    partial = chunks[-1]["partial_preview"]
    assert partial.get("series"), "partial_preview 应包含至少一条降采样曲线"

    # 2) 验证 PreviewWorkspace.update_streaming_preview 能在最终 session 就绪前渲染画布
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1000, 620)
        ws.show()
        ws.update_streaming_preview(partial, notice_text="后台加载中 50% · 曲线已提前显示")
        qapp.processEvents()
        assert ws._stage_stack.currentIndex() == 1
        assert ws.canvas.visible_count() >= 1
        assert ws._inline_notice.isVisible() is True
    finally:
        ws.close()


def _build_synthetic_inca_dat(path: Path, date_str: str = "08:12:2026",
                              time_str: str = "14:30:00", start_ts_ns: int = 0,
                              utc_offset: int = 8) -> None:
    """用标准 ASAM MDF 3.20 字节布局生成最小合规 INCA .dat 测试文件。"""
    import struct

    buf = bytearray()
    # IDBLOCK (64 bytes)
    buf.extend(b"MDF     3.20    INCA    ")
    buf.extend(struct.pack("<HHHH", 0, 0, 320, 65001))
    buf.extend(b"\x00" * (64 - len(buf)))

    # HDBLOCK (208 bytes at offset 64)
    hd_off = len(buf)
    buf.extend(b"HD")
    buf.extend(struct.pack("<H", 208))
    hd_first_dg_pos = len(buf)
    buf.extend(struct.pack("<IIIH", 0, 0, 0, 1))
    buf.extend(date_str.encode("ascii").ljust(10, b"\x00")[:10])
    buf.extend(time_str.encode("ascii").ljust(8, b"\x00")[:8])
    buf.extend(b"\x00" * (hd_off + 164 - len(buf)))
    buf.extend(struct.pack("<Qh", start_ts_ns, utc_offset))
    buf.extend(b"\x00" * (hd_off + 208 - len(buf)))

    def write_tx(text: str) -> int:
        off = len(buf)
        raw = text.encode("utf-8") + b"\x00"
        buf.extend(b"TX")
        buf.extend(struct.pack("<H", 4 + len(raw)))
        buf.extend(raw)
        return off

    def write_cc(unit: str, offset: float = 0.0, factor: float = 1.0, linear: bool = False) -> int:
        off = len(buf)
        extra = struct.pack("<dd", offset, factor) if linear else b""
        conv_type = 0 if linear else 65535
        size_info = 2 if linear else 0
        buf.extend(b"CC")
        buf.extend(struct.pack("<HHdd", 46 + len(extra), 0, 0.0, 0.0))
        buf.extend(unit.encode("utf-8").ljust(20, b"\x00")[:20])
        buf.extend(struct.pack("<HH", conv_type, size_info))
        buf.extend(extra)
        return off

    # DGBLOCK (28 bytes)
    dg_off = len(buf)
    struct.pack_into("<I", buf, hd_first_dg_pos, dg_off)
    buf.extend(b"DG")
    buf.extend(struct.pack("<H", 28))
    buf.extend(struct.pack("<I", 0))  # next_dg
    dg_first_cg_pos = len(buf)
    buf.extend(struct.pack("<I", 0))  # first_cg
    buf.extend(struct.pack("<I", 0))  # trigger
    dg_data_pos = len(buf)
    buf.extend(struct.pack("<I", 0))  # data_block
    buf.extend(struct.pack("<HHI", 1, 0, 0))  # num_cgs=1, num_record_ids=0

    cg_comment_off = write_tx("10ms")
    cg_off = len(buf)
    struct.pack_into("<I", buf, dg_first_cg_pos, cg_off)
    # CGBLOCK (26 bytes): record_size = 8 (t f64) + 2 (u16) + 2 (i16) = 12
    buf.extend(b"CG")
    buf.extend(struct.pack("<H", 26))
    buf.extend(struct.pack("<I", 0))
    cg_first_cn_pos = len(buf)
    buf.extend(struct.pack("<IIHHHHI", 0, cg_comment_off, 1, 3, 12, 4, 0)[:20])
    # fix exact CGBLOCK length = 26 (2+2+4+4+4+2+2+2+4 = 26)
    del buf[cg_off:]
    buf.extend(b"CG")
    buf.extend(struct.pack("<HII", 26, 0, 0))
    cg_first_cn_pos = cg_off + 8
    buf.extend(struct.pack("<IHHHI", cg_comment_off, 1, 3, 12, 4))

    prev_cn_next: list[int | None] = [None]

    def append_cn(ch_type: int, name: str, byte_off: int, nbits: int, dtype: int, cc_off: int) -> None:
        ln_off = write_tx(name)
        cn_off = len(buf)
        if prev_cn_next[0] is None:
            struct.pack_into("<I", buf, cg_first_cn_pos, cn_off)
        else:
            struct.pack_into("<I", buf, prev_cn_next[0], cn_off)
        buf.extend(b"CN")
        buf.extend(struct.pack("<H", 228))
        next_pos = len(buf)
        buf.extend(struct.pack("<IIIIIH", 0, cc_off, 0, 0, 0, ch_type))
        buf.extend(name.encode("utf-8").ljust(32, b"\x00")[:32])
        buf.extend(b"\x00" * 128)
        buf.extend(struct.pack("<HHHHdddIIH", byte_off * 8, nbits, dtype, 0, 0.0, 0.0, 0.01, ln_off, 0, 0))
        assert len(buf) - cn_off == 228
        prev_cn_next[0] = next_pos

    append_cn(1, "time", 0, 64, 3, write_cc("s"))
    append_cn(0, "Eng_RPM", 8, 16, 0, write_cc("rpm", 0.0, 0.5, True))
    append_cn(0, "Coolant_Temp", 10, 16, 1, write_cc("°C", -40.0, 0.1, True))

    data_off = len(buf)
    struct.pack_into("<I", buf, dg_data_pos, data_off)
    samples = [
        (0.00, 2000, 900),   # 1000 rpm, 50 °C
        (0.01, 2400, 950),   # 1200 rpm, 55 °C
        (0.02, 3000, 1000),  # 1500 rpm, 60 °C
        (0.03, 3600, 1050),  # 1800 rpm, 65 °C
    ]
    for t_s, rpm_raw, temp_raw in samples:
        buf.extend(struct.pack("<dHh", t_s, rpm_raw, temp_raw))
    path.write_bytes(bytes(buf))


def test_v010_inca_dat_end_to_end_scan_plot_convert_and_gui(qapp, tmp_path: Path, monkeypatch) -> None:
    """v0.10.0 回归：INCA .dat（MDF 3.x）扫描、启动绝对时间、PlotSession 预览/X-Y、CSV 转换及 GUI 信号树展示。"""
    import fast_blf_core as core

    assert tuple(int(p) for p in core.version().split(".")[:3]) >= (0, 10, 0)
    dat = tmp_path / "inca_test.dat"
    _build_synthetic_inca_dat(dat, "08:12:2026", "14:30:00", 0, 8)

    # 1) Rust scan 无需 DBC 即可识别 INCA/MDF 虚拟通道 100 与启动时间
    report = core.scan([str(dat)], {})
    assert report["files"][0]["ok"] is True
    ch100 = report["channels"].get("100")
    assert ch100 is not None
    assert ch100.get("source_type") == "mdf"
    assert (ch100.get("start_time") or "").startswith("2026-12-08 14:30:00")
    assert ch100["messages"][0]["name"] == "10ms"
    sig_names = [s["name"] for s in ch100["messages"][0]["signals"]]
    assert sig_names == ["Eng_RPM", "Coolant_Temp"]

    # 2) PlotSession 绝对时间预览 + X-Y 轴取数
    session = core.open_plot_session({
        "blf_paths": [str(dat)],
        "dbc_by_channel": {},
        "selected": {"100": {"10ms": ["Eng_RPM", "Coolant_Temp"]}},
        "time_format": "absolute",
        "cache_dir": str(tmp_path / "cache"),
        "cache_budget_mb": 64,
    })
    try:
        info = session.info()
        assert (info.get("t_min_str") or "").startswith("2026-12-08 14:30:00.000")
        assert (info.get("t_max_str") or "").startswith("2026-12-08 14:30:00.030")
        add_res = session.add_signals(["ch100/10ms/Eng_RPM", "ch100/10ms/Coolant_Temp"])
        assert add_res["added"] == 2 and add_res["pending"] == 0
        view = session.view(float(info["t_min"]), float(info["t_max"]), 200)
        assert len(view["series"]) == 2
        xy = session.xy_series(
            "ch100/10ms/Eng_RPM",
            ["ch100/10ms/Coolant_Temp"],
            float(info["t_min"]),
            float(info["t_max"]),
            "zoh",
            2000,
            800,
            600,
        )
        assert len(xy["series"]) == 1
        assert abs(xy["series"][0]["x"][0] - 1000.0) < 1e-6
        assert abs(xy["series"][0]["y"][-1] - 65.0) < 1e-6
    finally:
        session.close()

    # 3) 批量转换导出 CSV（绝对时间）
    out_dir = tmp_path / "csv_out"
    conv = core.convert({
        "blf_paths": [str(dat)],
        "dbc_by_channel": {},
        "selected": {"100": {"10ms": ["Eng_RPM", "Coolant_Temp"]}},
        "split_by_message": True,
        "resample_hz": None,
        "export_format": "csv",
        "out_dir": str(out_dir),
        "temp_dir": str(tmp_path / "tmp"),
        "time_format": "absolute",
    })
    assert len(conv["tables"]) == 1
    csv_text = Path(conv["tables"][0]["path"]).read_text(encoding="utf-8")
    assert "2026-12-08 14:30:00.000000" in csv_text
    assert "2026-12-08 14:30:00.030000" in csv_text
    assert "1800" in csv_text and "65" in csv_text

    # 4) GUI 接受 .dat 导入并渲染 INCA / MDF (.dat) 专属通道（无"未绑定 DBC"提示）
    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        added = win.add_blf_paths([str(dat)])
        assert added == 1
        win._on_scan_ok(report)
        qapp.processEvents()
        ch_texts = [win.signal_model.item(r).text() for r in range(win.signal_model.rowCount())]
        assert any("INCA / MDF (.dat)" in t and "未绑定 DBC" not in t for t in ch_texts)
        assert win.build_selection() == {"100": {"10ms": ["Eng_RPM", "Coolant_Temp"]}}
    finally:
        win.close()


def test_v0101_progress_button_expands_for_long_cache_text(qapp) -> None:
    """Bug 1：预览构建进度按钮根据文本动态扩容，不再截断「缓存 45% (2.3 GB/5.1 GB)」。"""
    from PySide6.QtGui import QFontMetrics
    from gui import ui_kit

    btn = ui_kit.ProgressButton("开始预览")
    btn.setMinimumWidth(92)
    btn.setFixedHeight(28)
    idle_w = btn.sizeHint().width()

    long_text = "缓存 45% (2.3 GB/5.1 GB)"
    btn.set_progress(0.45, long_text)
    run_w = btn.sizeHint().width()
    text_px = QFontMetrics(btn._effective_font()).horizontalAdvance(long_text)
    assert run_w >= text_px + 20, f"进度按钮宽度 {run_w}px 小于文本所需 {text_px + 20}px"
    assert run_w > idle_w
    assert btn.toolTip() == long_text

    # 恢复空闲后宽度收窄回正常按钮尺寸
    btn.set_idle("刷新预览")
    assert btn.sizeHint().width() < run_w

    # 导出对话框进度条高度不小于 22px，避免百分比文字纵向裁切
    dlg = plot_view.ExportProgressDialog("测试导出")
    try:
        assert dlg._bar.height() >= 22 or dlg._bar.minimumHeight() >= 22
    finally:
        dlg.close()


def test_v0101_ab_cursor_delta_formats_hours_and_days(qapp) -> None:
    """Bug 2：AB 游尺 Δt 超过分钟/小时/天时自动换算为 m/h/天，并同步应用到读数抽屉。"""
    assert plot_view._format_delta_time(0.25) == "+250.000 ms"
    assert plot_view._format_delta_time(12.5) == "+12.5000 s"
    assert plot_view._format_delta_time(125.25) == "+2m 5.25s"
    assert plot_view._format_delta_time(3605.25) == "+1h 5.25s"
    assert plot_view._format_delta_time(7325.5) == "+2h 2m 5.50s"
    assert plot_view._format_delta_time(86400.0 + 7205.5) == "+1天 2h 5.50s"
    assert plot_view._format_delta_time(-(86400.0 * 2 + 3661.5)) == "-2天 1h 1m 1.50s"

    drawer = plot_view.CursorReadoutDrawer()
    try:
        drawer.update_data({
            "cursor_a": 0.0,
            "cursor_b": 86400.0 + 7205.5,
            "dt": 86400.0 + 7205.5,
            "freq_hz": None,
            "time_format": "relative_s",
            "rows": [],
        })
        assert "1天 2h 5.50s" in drawer._lbl_dt.text()
    finally:
        drawer.close()


def test_v0101_per_signal_outlier_filter_rust_and_gui(qapp, tmp_path: Path) -> None:
    """新功能：按信号剔除异常值（区间 / 尖峰 / 离群 MAD），支持手动调阈值并实时联动 Y 轴与统计。"""
    import struct
    import fast_blf_core as core

    # 1) 构造含 2 个极端异常值（65535）与 1 个正常阶跃（25 -> 80）的合成 .dat 文件，端到端走 Rust PlotSession
    dat = tmp_path / "outlier_test.dat"
    buf = bytearray()
    buf.extend(b"MDF     ")
    buf.extend(b"3.30    ")
    buf.extend(b"INCA    ")
    buf.extend(struct.pack("<HHHH", 0, 0, 330, 0))
    buf.extend(b"\x00" * 32)
    buf.extend(b"HD")
    buf.extend(struct.pack("<H", 164))
    hd_first_dg_pos = len(buf)
    buf.extend(struct.pack("<IIIH", 0, 0, 0, 1))
    buf.extend(b"11:12:2026")
    buf.extend(b"10:00:00")
    buf.extend(b"\x00" * 128)

    def write_tx(text: str) -> int:
        raw = text.encode("utf-8") + b"\x00"
        off = len(buf)
        buf.extend(b"TX")
        buf.extend(struct.pack("<H", 4 + len(raw)))
        buf.extend(raw)
        return off

    def write_cc(unit: str) -> int:
        off = len(buf)
        buf.extend(b"CC")
        buf.extend(struct.pack("<HHdd", 46, 0, 0.0, 0.0))
        buf.extend(unit.encode("utf-8").ljust(20, b"\x00")[:20])
        buf.extend(struct.pack("<HH", 65535, 0))
        return off

    dg_off = len(buf)
    struct.pack_into("<I", buf, hd_first_dg_pos, dg_off)
    buf.extend(b"DG")
    buf.extend(struct.pack("<H", 28))
    buf.extend(struct.pack("<I", 0))
    dg_first_cg_pos = len(buf)
    buf.extend(struct.pack("<II", 0, 0))
    dg_data_pos = len(buf)
    buf.extend(struct.pack("<I", 0))
    buf.extend(struct.pack("<HHI", 1, 0, 0))

    cg_comment_off = write_tx("10ms")
    cg_off = len(buf)
    struct.pack_into("<I", buf, dg_first_cg_pos, cg_off)
    buf.extend(b"CG")
    buf.extend(struct.pack("<HII", 26, 0, 0))
    cg_first_cn_pos = cg_off + 8
    n_samples = 60
    buf.extend(struct.pack("<IHHHI", cg_comment_off, 1, 2, 16, n_samples))

    prev_cn_next: list[int | None] = [None]

    def append_cn(ch_type: int, name: str, byte_off: int, cc_off: int) -> None:
        ln_off = write_tx(name)
        cn_off = len(buf)
        if prev_cn_next[0] is None:
            struct.pack_into("<I", buf, cg_first_cn_pos, cn_off)
        else:
            struct.pack_into("<I", buf, prev_cn_next[0], cn_off)
        buf.extend(b"CN")
        buf.extend(struct.pack("<H", 228))
        next_pos = len(buf)
        buf.extend(struct.pack("<IIIIIH", 0, cc_off, 0, 0, 0, ch_type))
        buf.extend(name.encode("utf-8").ljust(32, b"\x00")[:32])
        buf.extend(b"\x00" * 128)
        buf.extend(struct.pack("<HHHHdddIIH", byte_off * 8, 64, 3, 0, 0.0, 0.0, 0.01, ln_off, 0, 0))
        prev_cn_next[0] = next_pos

    append_cn(1, "time", 0, write_cc("s"))
    append_cn(0, "Temp_Sensor", 8, write_cc("°C"))

    data_off = len(buf)
    struct.pack_into("<I", buf, dg_data_pos, data_off)
    for i in range(n_samples):
        if i in (10, 45):
            val = 65535.0
        elif i == 20:
            val = -999.0
        elif i < 30:
            val = 25.0
        else:
            val = 80.0
        buf.extend(struct.pack("<dd", i * 0.01, val))
    dat.write_bytes(bytes(buf))

    session = core.open_plot_session({
        "blf_paths": [str(dat)],
        "dbc_by_channel": {},
        "selected": {"100": {"10ms": ["Temp_Sensor"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "cache"),
        "cache_budget_mb": 64,
    })
    ws = plot_view.PreviewWorkspace()
    try:
        info = session.info()
        key = str(info["signals"][0]["key"])
        session.add_signals([key])
        stats = session.stats([key])
        ws.resize(1100, 700)
        ws.set_session(session, info, stats, initial_keys=[key])
        qapp.processEvents()

        # 未过滤时包含 65535 极端值
        assert ws.canvas._stats[key]["vmax"] > 60000.0

        # 通过右侧曲线设置面板（与 ⚙ 浮层共用 ChartStyleDrawer）手动配置区间阈值 [-10, 150]
        sp = ws.curve_popover.style_panel
        sp.select_series(key)
        sp.edit_out_min.setText("-10")
        sp.edit_out_max.setText("150")
        sp._on_outlier_mode_clicked("range")
        qapp.processEvents()
        assert ws.canvas._stats[key]["filtered_count"] == 3
        assert ws.canvas._stats[key]["count"] == 57
        assert ws.canvas._stats[key]["vmin"] == pytest.approx(25.0)
        assert ws.canvas._stats[key]["vmax"] == pytest.approx(80.0)
        assert "已剔除 3 点" in sp._lbl_outlier_status.text()

        # 切到尖峰模式 Δy = 20：剔除 3 个孤立尖峰但完整保留 25 -> 80 真实阶跃
        sp.edit_out_spike.setText("20")
        sp._on_outlier_mode_clicked("spike")
        qapp.processEvents()
        assert ws.canvas._stats[key]["filtered_count"] == 3
        assert ws.canvas._stats[key]["vmin"] == pytest.approx(25.0)
        assert ws.canvas._stats[key]["vmax"] == pytest.approx(80.0)

        # 切到 MAD 离群模式 k = 3.5：手动调阈值后极端离群点自动消失
        sp.edit_out_mad.setText("3.5")
        sp._on_outlier_mode_clicked("mad")
        qapp.processEvents()
        assert ws.canvas._stats[key]["filtered_count"] >= 3
        assert ws.canvas._stats[key]["vmax"] <= 100.0

        # 关闭异常值剔除：完全恢复原始 60 点与 65535 峰值
        sp._on_outlier_mode_clicked("off")
        qapp.processEvents()
        assert ws.canvas._stats[key]["filtered_count"] == 0
        assert ws.canvas._stats[key]["count"] == 60
        assert ws.canvas._stats[key]["vmax"] == pytest.approx(65535.0)
    finally:
        ws.close()
        session.close()


def test_v0102_blf_auto_sort_by_header_time_and_manual_sort(qapp, tmp_path: Path, monkeypatch) -> None:
    """多 BLF 乱序拖入自动按文件头录制时间排序，并支持按文件名自然排序 / 降序 / 大小切换。"""
    import struct

    def make_blf_header_stub(path: Path, year: int, month: int, day: int, hour: int, minute: int, extra_size: int = 0) -> Path:
        hdr = bytearray(72)
        hdr[0:4] = b"LOGG"
        struct.pack_into("<I", hdr, 4, 72)
        struct.pack_into("<8H", hdr, 40, year, month, 0, day, hour, minute, 0, 0)
        hdr.extend(b"\x00" * extra_size)
        path.write_bytes(bytes(hdr))
        return path

    # 故意乱序创建：文件名序号与时间均为 log_2(10:00) < log_10(10:30) < log_1(11:00)
    f_late = make_blf_header_stub(tmp_path / "log_1.blf", 2026, 12, 11, 11, 0, extra_size=10)
    f_early = make_blf_header_stub(tmp_path / "log_2.blf", 2026, 12, 11, 10, 0, extra_size=500)
    f_mid = make_blf_header_stub(tmp_path / "log_10.blf", 2026, 12, 11, 10, 30, extra_size=100)

    theme_tokens.set_reduce_motion(True)
    win = _make_window(tmp_path, monkeypatch)
    try:
        # 模拟 Windows 全选拖入时的乱序列表
        win.add_blf_paths([str(f_late), str(f_mid), str(f_early)])
        # 默认按录制时间升序：log_2 (10:00) -> log_10 (10:30) -> log_1 (11:00)
        assert [e.name for e in win.entries] == ["log_2.blf", "log_10.blf", "log_1.blf"]
        assert [win.file_tree.topLevelItem(i).text(0) for i in range(3)] == ["log_2.blf", "log_10.blf", "log_1.blf"]

        # 手动切换为自然文件名升序：log_1 -> log_2 -> log_10
        win.sort_blf_files("name_asc", notify=False)
        assert [e.name for e in win.entries] == ["log_1.blf", "log_2.blf", "log_10.blf"]

        # 手动切换为文件大小降序：log_2 (572B) -> log_10 (172B) -> log_1 (82B)
        win.sort_blf_files("size_desc", notify=False)
        assert [e.name for e in win.entries] == ["log_2.blf", "log_10.blf", "log_1.blf"]
    finally:
        win.close()


def test_v0102_unit_lanes_clicking_first_signal_pill_selects_it(qapp) -> None:
    """同单位视图多信号子图中，即使第二条曲线更靠近顶部，点击第一个信号图例胶囊也必须精确选中第一个信号。"""
    from PySide6.QtCore import QPointF

    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(900, 500)
        ws.set_static_data({
            "t_min": 0.0,
            "t_max": 10.0,
            "series": [
                # 第 1 条信号（低值，位于子图底部）
                {"channel": 1, "message": "M", "signal": "Temp_Low", "unit": "°C",
                 "t": [0.0, 5.0, 10.0], "min": [10.0, 10.0, 10.0], "max": [10.0, 10.0, 10.0], "mean": [10.0, 10.0, 10.0]},
                # 第 2 条信号（高值，紧贴子图顶部图例胶囊位置）
                {"channel": 1, "message": "M", "signal": "Temp_High", "unit": "°C",
                 "t": [0.0, 5.0, 10.0], "min": [90.0, 90.0, 90.0], "max": [90.0, 90.0, 90.0], "mean": [90.0, 90.0, 90.0]},
            ],
        }, time_format="relative_s")
        ws.apply_mode("unit_lanes")
        qapp.processEvents()

        groups = ws.canvas._unit_lane_rects()
        assert len(groups) == 1
        unit, keys, rect = groups[0]
        assert len(keys) == 2
        _u_rect, pill_items, _more = ws.canvas._unit_lane_pill_layout(unit, keys, rect)
        assert len(pill_items) == 2
        first_rect, first_key = pill_items[0][0], pill_items[0][1]
        second_rect, second_key = pill_items[1][0], pill_items[1][1]

        # 先选中第二个，再点击第一个信号胶囊中心，必须精确命中第一个信号（不被高位的第二条曲线抢占）
        ws.canvas.set_selected_key(second_key)
        hit1 = ws.canvas._hit_lane_key(QPointF(first_rect.center()))
        assert hit1 == first_key, f"点击第一个信号胶囊应命中 {first_key}，实际 {hit1}"
        hit2 = ws.canvas._hit_lane_key(QPointF(second_rect.center()))
        assert hit2 == second_key
    finally:
        ws.close()






