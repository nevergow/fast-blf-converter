#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索工具窗口（非模态面板）回归测试。

覆盖：条件失效提示、后台检索/取消/过期结果丢弃、范围固化与漂移提示、历史与常用条件、
结果排序与完整 CSV、事件导航与波形联动（高亮 / 上下文定位）、停靠 / 浮窗 / 隐藏与几何记忆、
数据源变化失效、主窗口菜单打开后主界面仍可操作、中英文与深浅主题。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QWidget

import fast_blf_core as core
from gui import event_annotations as ea
from gui import event_search_dock as esd
from gui import event_search_logic as logic
from gui import event_search_model as esm
from gui import event_search_panel as esp
from gui import i18n, presets as preset_store, theme_tokens
import gui.main as main_mod
from test_dbc_enum_gui import KEYS, _mount
from test_dbc_enum_native import recording
from test_dbc_enum_session import STANDARD
from test_event_search_annotations import _panel, _search, app, session  # noqa: F401


@pytest.fixture(autouse=True)
def _chinese_ui():
    """文案断言以中文为准；英文用例自己切换（测试机系统语言可能是英文）。"""
    old = i18n.get_language_pref()
    i18n.set_language_pref("zh")
    yield
    i18n.set_language_pref(old)


def _pump(app, predicate, seconds=5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


# ---------------------------------------------------------------- 纯逻辑
def test_scope_resolution_and_context_window():
    bounds, view, ab = (0.0, 100.0), (10.0, 20.0), (30.0, 25.0)
    assert logic.resolve_scope("full", bounds=bounds, view=view, ab=ab) == bounds
    assert logic.resolve_scope("view", bounds=bounds, view=view, ab=ab) == view
    assert logic.resolve_scope("ab", bounds=bounds, view=view, ab=ab) == (25.0, 30.0)
    assert logic.resolve_scope("ab", bounds=bounds, view=view, ab=None) is None
    assert logic.resolve_scope("custom", bounds=bounds, view=view, ab=ab, custom=(5, 1)) == (1.0, 5.0)
    assert logic.context_window(40.0, 42.0, 10.0, bounds) == (30.0, 52.0)
    assert logic.context_window(2.0, 3.0, 10.0, bounds) == (0.0, 13.0)
    assert logic.context_window(99.0, 100.0, 10.0, bounds) == (89.0, 100.0)


def test_query_roundtrip_validation_and_store():
    query = logic.SearchQuery(signal="k", mode="threshold", op="ge", threshold=3.5,
                              min_duration=0.2, scope="view", range=(1.0, 2.0))
    assert logic.SearchQuery.from_dict(query.to_dict()) == query
    spec = query.to_spec(origin=0.5)
    assert spec["window_start_rel"] == pytest.approx(0.5) and spec["window_end_rel"] == pytest.approx(1.5)
    assert spec["op"] == "ge" and spec["min_duration"] == pytest.approx(0.2)
    with pytest.raises(ValueError):
        logic.SearchQuery(signal="k", scope="ab", range=None).validate()
    with pytest.raises(ValueError):
        logic.SearchQuery(signal="k", mode="edge", slope=0.0).validate()
    assert logic.SearchQuery.from_dict({"mode": "bogus", "op": "??", "threshold": "x"}).mode == "threshold"

    store = logic.SearchStore()
    for i in range(30):
        store.add_history(logic.SearchQuery(signal="k", threshold=float(i % 25)))
    assert len(store.history) == logic.MAX_HISTORY
    assert store.history[0]["threshold"] == 29 % 25
    # 视窗范围不进历史，复用时按当前画面重新固化
    store.add_history(query)
    assert "range" not in store.history[0]
    assert store.save_preset("  过压  ", query) and "过压" in store.presets
    restored = logic.SearchStore.from_payload(store.to_payload())
    assert restored.presets.keys() == store.presets.keys() and restored.history == store.history
    assert store.delete_preset("过压") and not store.delete_preset("过压")


# ---------------------------------------------------------------- 后台执行
class _SlowSession:
    def __init__(self):
        self.gates: dict[str, threading.Event] = {}
        self.calls: list[str] = []

    def v2_detect(self, spec_json: str):
        import json
        tag = json.loads(spec_json)["signal"]
        self.calls.append(tag)
        gate = self.gates.get(tag)
        if gate is not None:
            assert gate.wait(5)
        return [{"start": 1.0, "end": 2.0, "duration": 1.0, "peak": 1.0,
                 "detail": {"mode": "threshold", "signal": tag, "samples": 3}}]


def test_runner_discards_stale_and_cancelled_results(app):
    sess = _SlowSession()
    sess.gates["old"] = threading.Event()
    runner = esm.EventSearchRunner()
    done: list[tuple[int, str]] = []
    runner.finished.connect(lambda tok, ev: done.append((tok, ev[0]["signal"])))
    first = runner.start(sess, {"signal": "old"})
    assert runner.busy
    runner.cancel()
    assert not runner.busy
    second = runner.start(sess, {"signal": "new"})
    assert _pump(app, lambda: bool(done))
    sess.gates["old"].set()  # 旧检索此时才完成
    assert _pump(app, lambda: runner.discarded >= 1)
    assert done == [(second, "new")] and first != second


def test_panel_cancel_keeps_previous_results_and_ignores_late_result(app, session):
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8, duration=0.2)
    assert len(panel.events()) == 1
    slow = _SlowSession()
    slow.gates["x"] = threading.Event()
    panel._host.session = lambda: slow
    panel.form.signal_combo.clear()
    panel.form._signals = [{"key": "x", "label": "x", "unit": ""}]
    panel.form.signal_combo.addItem("x", "x")
    assert panel.run_search() and panel.is_running()
    assert panel.form.btn_search.text() == i18n.tr("取消")
    panel.cancel_search()
    assert not panel.is_running()
    assert "已取消" in panel.summary.text()
    assert len(panel.events()) == 1  # 保留上一轮结果
    slow.gates["x"].set()
    for _ in range(20):
        app.processEvents()
        time.sleep(0.01)
    assert len(panel.events()) == 1 and panel.events()[0]["signal"] == STANDARD


def test_failed_search_reports_error_and_keeps_results(app, session):
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8, duration=0.2)

    class _Broken:
        def v2_detect(self, _spec):
            raise RuntimeError("boom")

    panel._host.session = lambda: _Broken()
    assert panel.run_search()
    assert _pump(app, lambda: not panel.is_running())
    assert "boom" in panel.summary.text() and panel.summary.property("kind") == "error"
    assert len(panel.events()) == 1


# ---------------------------------------------------------------- 条件失效 / 范围
def test_condition_change_marks_results_stale_without_clearing(app, session):
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8, duration=0.2)
    assert not panel.is_stale() and panel.summary.property("kind") == "info"
    panel.form.threshold_spin.setValue(11.5)
    assert panel.is_stale()
    assert panel.summary.text() == "条件已修改，结果待更新"
    assert panel.summary.property("kind") == "warn"
    assert panel.form.btn_search.property("stale") is True
    assert len(panel.events()) == 1  # 上一轮结果保留，不自动重算
    panel.form.threshold_spin.setValue(10.8)
    assert not panel.is_stale()
    panel.form.threshold_spin.setValue(11.5)
    events = _search(panel, op="gt", threshold=11.5, duration=0.2)
    assert events == [] and not panel.is_stale()
    assert "没有符合条件" in panel.summary.text()


def test_scope_range_is_frozen_and_drift_is_flagged(app, session):
    sess, _ = session
    view = {"v": (0.5, 1.0)}
    ab = {"v": None}
    panel = _panel(sess)
    panel._host.view_window = lambda: view["v"]
    panel._host.ab_range = lambda: ab["v"]
    form = panel.form

    form.scope_combo.setCurrentIndex(form.scope_combo.findData(logic.SCOPE_VIEW))
    assert (form.start_spin.value(), form.end_spin.value()) == (0.5, 1.0)
    assert not form.start_spin.isEnabled() or form.start_spin.isReadOnly()
    _search(panel, op="gt", threshold=10.8)
    assert panel.current_result().range == (0.5, 1.0)
    assert not panel.is_stale()

    view["v"] = (0.0, 2.0)  # 用户拖动波形：已执行范围与显示范围都不得悄悄变化
    panel.check_range_drift()
    assert (form.start_spin.value(), form.end_spin.value()) == (0.5, 1.0)
    assert form.range_hint.property("warn") is True and "↻" in form.range_hint.text()
    assert panel.current_result().range == (0.5, 1.0) and not panel.is_stale()

    form.btn_refresh_range.click()
    assert (form.start_spin.value(), form.end_spin.value()) == (0.0, 2.0)
    assert panel.is_stale()  # 范围更新是条件修改，需要用户再次检索

    form.scope_combo.setCurrentIndex(form.scope_combo.findData(logic.SCOPE_AB))
    assert form.range_hint.property("warn") is True  # 尚未放置 A/B
    assert panel.run_search() is False and panel.summary.property("kind") == "error"
    ab["v"] = (0.2, 0.6)
    form.btn_refresh_range.click()
    events = _search(panel, op="gt", threshold=10.8)
    assert panel.current_result().range == (0.2, 0.6)
    assert [round(e["start"], 3) for e in events] == [0.25]

    form.scope_combo.setCurrentIndex(form.scope_combo.findData(logic.SCOPE_FULL))
    bounds = sess.time_bounds()
    assert form.start_spin.value() == pytest.approx(bounds["t_min"])
    assert form.end_spin.value() == pytest.approx(bounds["t_max"])


def test_history_and_presets_reuse_and_persist(app, session):
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8, duration=0.2)
    _search(panel, op="lt", threshold=10.1, duration=0.0)
    assert len(panel._store.history) == 2 and panel._store.history[0]["op"] == "lt"
    panel.form._fill_history_menu()
    assert len(panel.form.btn_history.menu().actions()) == 2

    panel.apply_query(logic.SearchQuery.from_dict(panel._store.history[1]))
    assert panel.form.op_combo.currentData() == "gt"
    assert panel.form.threshold_spin.value() == pytest.approx(10.8)
    assert panel.form.duration_spin.value() == pytest.approx(0.2)

    panel._save_preset("过压 10.8")
    saved = panel.state()
    assert "过压 10.8" in saved["presets"]

    other = _panel(sess)
    other.restore_state(saved)
    assert "过压 10.8" in other._store.presets and len(other._store.history) == 2
    assert other.form.threshold_spin.value() == pytest.approx(10.8)
    other._delete_preset("过压 10.8")
    assert not other._store.presets


# ---------------------------------------------------------------- 结果表
def test_table_sorts_numerically_and_csv_exports_full_unsorted(app, session, tmp_path: Path):
    sess, _ = session
    panel = _panel(sess)
    events = _search(panel, op="gt", threshold=10.1, duration=0.0)
    assert len(events) >= 2
    model = panel.model
    peak_col = model._columns.index("peak")
    panel.table.sortByColumn(peak_col, Qt.SortOrder.DescendingOrder)
    peaks = [panel.proxy.index(r, peak_col).data(esm.EventResultModel.SORT_ROLE)[1]
             for r in range(panel.proxy.rowCount())]
    assert peaks == sorted(peaks, reverse=True)
    out = panel.export_csv(str(tmp_path / "all.csv"))
    import csv
    with out.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(events) == panel.model.rowCount()  # 完整结果，且按时间序
    starts = [float(r["start_s"]) for r in rows]
    assert starts == sorted(starts)
    assert [int(r["index"]) for r in rows] == list(range(1, len(rows) + 1))


def test_large_result_is_not_truncated(app):
    model = esm.EventResultModel()
    events = [{"start": float(i), "end": i + 0.5, "duration": 0.5, "peak": float(i), "mode": "threshold"}
              for i in range(5000)]
    model.set_events(events, "threshold")
    assert model.rowCount() == 5000


# ---------------------------------------------------------------- 导航 / 联动
def test_navigation_highlight_and_activation(app, session):
    sess, _ = session
    panel = _panel(sess)
    highlighted, activated = [], []
    panel.event_highlighted.connect(highlighted.append)
    panel.event_activated.connect(activated.append)
    events = _search(panel, mode="state_change", duration=0.0)
    assert len(events) == 4
    assert panel.nav_label.text() == "– / 4" and not highlighted

    assert panel.navigate(+1) and panel.nav_label.text() == "1 / 4"
    assert activated[-1] is events[0] or activated[-1] == events[0]
    assert panel.navigate(+1) and panel.nav_label.text() == "2 / 4"
    assert panel.navigate(-1) and panel.nav_label.text() == "1 / 4"
    assert not panel.navigate(-1)  # 已在第一个
    assert not panel.btn_prev.isEnabled()
    for _ in range(3):
        panel.navigate(+1)
    assert panel.nav_label.text() == "4 / 4" and not panel.btn_next.isEnabled()

    # 单击只高亮：选中行时发 highlighted，不发 activated
    n_act = len(activated)
    panel.select_source_row(1)
    assert highlighted[-1] == events[1] and len(activated) == n_act
    index = panel.proxy.index(2, 0)
    panel._on_double_clicked(index)
    assert activated[-1] == events[2]


def test_navigation_without_selection_starts_from_view(app, session):
    sess, _ = session
    panel = _panel(sess)
    panel._host.view_window = lambda: (0.8, 1.2)
    events = _search(panel, mode="state_change", duration=0.0)
    assert panel.navigate(+1)
    assert panel.selected_event() == next(e for e in events if e["start"] > 0.8)
    panel.table.clearSelection()
    panel.table.setCurrentIndex(panel.proxy.index(-1, -1))
    assert panel.navigate(-1)
    assert panel.selected_event() == [e for e in events if e["start"] < 1.2][-1]


# ---------------------------------------------------------------- 控制器：停靠 / 浮窗
class _FakeDockHost(QWidget):
    def __init__(self):
        super().__init__()
        self.resize(1200, 800)
        self.dock = None
        self.changed = 0

    def attach_bottom_dock(self, widget):
        self.dock = widget
        widget.setParent(self)

    def bottom_dock_changed(self):
        self.changed += 1


@pytest.fixture
def memprefs(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(theme_tokens, "load_ui_prefs", lambda: dict(store))
    monkeypatch.setattr(theme_tokens, "save_ui_prefs", lambda patch: store.update(patch))
    return store


def _controller(sess, host):
    ctrl_host = esp.EventSearchHost(
        session=lambda: sess, signals=lambda: list(sess.info()["signals"]),
        time_bounds=lambda: (lambda b: (b["t_min"], b["t_max"]))(sess.time_bounds()),
        view_window=lambda: None, ab_range=lambda: None, selected_signal=lambda: STANDARD,
        annotation_store=lambda: None, quiet_dialogs=lambda: True,
    )
    calls = {"locate": [], "highlight": []}
    ctrl = esd.EventSearchController(
        ctrl_host, host, host,
        locate=lambda a, b, c: calls["locate"].append((a, b, c)) or True,
        highlight=lambda a, b: calls["highlight"].append((a, b)),
    )
    return ctrl, calls


def test_controller_dock_float_hide_keeps_state(app, session, memprefs):
    sess, _ = session
    host = _FakeDockHost()
    host.show()
    ctrl, calls = _controller(sess, host)
    assert ctrl.mode() == "hidden" and ctrl.panel() is None
    panel = ctrl.show_panel()
    assert ctrl.mode() == "dock" and host.dock.isVisible() and panel.isVisible()
    _search(panel, op="gt", threshold=10.8)
    panel.form.threshold_spin.setValue(12.0)  # 留下一个「待更新」条件

    ctrl.toggle_dock_float()
    assert ctrl.mode() == "float"
    win = ctrl.window()
    assert win.isVisible() and panel.parentWidget() is win and not host.dock.isVisible()
    assert not win.is_stay_on_top()  # 默认不置顶
    assert win.testAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
    assert panel.events() and panel.is_stale()

    win.set_stay_on_top(True)
    win.apply_saved_geometry(QRect(80, 90, 700, 400))
    win.hide()  # 模拟其它路径隐藏不应丢状态
    ctrl.show_panel(esd.MODE_FLOAT)
    ctrl.hide_panel()  # 用户关闭
    assert ctrl.mode() == "hidden" and not win.isVisible()
    assert panel.events() and panel.is_stale() and panel.form.threshold_spin.value() == 12.0

    ctrl.show_panel()  # 重新打开沿用上次形态
    assert ctrl.mode() == "float" and win.isVisible()
    saved = memprefs["event_search"]
    assert saved["mode"] == "float" and saved["stay_on_top"] is True
    assert saved["float"]["w"] >= 460 and saved["float"]["h"] >= 220

    ctrl.toggle_dock_float()  # 重新停靠
    assert ctrl.mode() == "dock" and panel.parentWidget() is ctrl._container
    assert not win.isVisible() and panel.events()
    ctrl.shutdown()
    host.close()


def test_controller_restores_geometry_and_clamps_offscreen(app, session, memprefs):
    sess, _ = session
    memprefs["event_search"] = {
        "mode": "float", "stay_on_top": False, "dock_height": 222,
        "float": {"x": 90000, "y": 90000, "w": 640, "h": 380, "screen": "gone-monitor"},
    }
    host = _FakeDockHost()
    host.show()
    ctrl, _calls = _controller(sess, host)
    ctrl.show_panel()
    assert ctrl.mode() == "float"
    geo = ctrl.window().geometry()
    avail = QApplication.primaryScreen().availableGeometry()
    assert avail.contains(geo.topLeft()) and geo.width() == 640
    ctrl.toggle_dock_float()
    # 222 是旧版布局能接受的高度；当前条件区更高，恢复时抬到可用下限，
    # 否则底部操作条会被裁掉（真实 GUI 截图验收发现）。
    assert ctrl._container.dock_height() >= 222
    assert ctrl._container.height() == ctrl._container.dock_height()
    assert ctrl._container.height() >= ctrl._container.minimum_usable_height()
    ctrl.shutdown()
    host.close()


def test_fit_rect_to_screens_keeps_window_on_a_screen(app):
    avail = QApplication.primaryScreen().availableGeometry()
    fit = esd.EventSearchController.fit_rect_to_screens(QRect(-5000, -5000, 10000, 10000), "x")
    assert avail.contains(fit.topLeft()) and fit.width() <= avail.width() and fit.height() <= avail.height()
    inside = QRect(avail.left() + 20, avail.top() + 20, 300, 200)
    assert esd.EventSearchController.fit_rect_to_screens(inside) == inside


def test_compact_mode_shows_current_event_and_navigates(app, session, memprefs):
    sess, _ = session
    host = _FakeDockHost()
    host.show()
    ctrl, calls = _controller(sess, host)
    panel = ctrl.show_panel()
    _search(panel, mode="state_change", duration=0.0)
    panel.context_spin.setValue(0.3)
    panel.set_collapsed(True)
    assert panel.is_collapsed() and not panel.body.isVisible()
    assert host.dock.height() == esd.COMPACT_H
    assert panel.btn_next.isVisible() and panel.nav_label.isVisible()
    assert ctrl.navigate(+1)
    assert "当前" in panel.summary.text() and "共 4 个事件" in panel.summary.text()
    a, b, ctx = calls["locate"][-1]
    assert (a, ctx) == (pytest.approx(0.25), pytest.approx(0.3))
    panel.set_collapsed(False)
    assert panel.body.isVisible() and host.dock.height() > esd.COMPACT_H
    panel.set_conditions_collapsed(True)
    assert not panel.form.isVisible() and panel.table.isVisible()
    ctrl.shutdown()
    host.close()


def test_session_change_invalidates_results(app, session, memprefs):
    sess, _ = session
    host = _FakeDockHost()
    host.show()
    holder = {"s": sess}
    ctrl_host = esp.EventSearchHost(
        session=lambda: holder["s"], signals=lambda: list(sess.info()["signals"]),
        time_bounds=lambda: (0.0, 1.5), view_window=lambda: None, ab_range=lambda: None,
        selected_signal=lambda: None,
    )
    cleared = []
    ctrl = esd.EventSearchController(
        ctrl_host, host, host, locate=lambda *a: True, highlight=lambda a, b: cleared.append((a, b)))
    panel = ctrl.show_panel()
    _search(panel, op="gt", threshold=10.8)
    assert panel.events()
    ctrl.on_session_changed()  # 同一会话：无变化
    assert panel.events()
    holder["s"] = object()
    ctrl.on_session_changed()
    assert panel.events() == [] and "已失效" in panel.summary.text()
    assert cleared[-1] == (None, None)
    assert panel.form.threshold_spin.value() == pytest.approx(10.8)  # 条件保留
    ctrl.shutdown()
    host.close()


# ---------------------------------------------------------------- 国际化 / 主题
def test_english_and_both_themes_render(app, session, memprefs):
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8)
    for mode in (theme_tokens.LIGHT_MODE, theme_tokens.DARK_MODE):
        theme_tokens.set_mode(mode)
        panel.apply_theme()
        assert theme_tokens.current().accent in panel.styleSheet()
    theme_tokens.set_mode(theme_tokens.LIGHT_MODE)
    old = i18n.get_language_pref()
    try:
        i18n.set_language_pref("en")
        panel.retranslate()
        panel.form.threshold_spin.setValue(99.0)
        panel._refresh_summary()
        assert panel.summary.text() == "Conditions changed — results need refresh"
        assert panel.btn_prev.toolTip() == "Previous event (Shift+F3)"
        assert panel.model.headerData(1, Qt.Orientation.Horizontal) == "Start (s)"
    finally:
        i18n.set_language_pref(old)


def test_form_retranslates_from_english_start_without_touching_range(app, session):
    """EN 启动后再切回中文，组合框 / 按钮 / 提示也必须是中文。"""
    sess, _ = session
    old = i18n.get_language_pref()
    try:
        i18n.set_language_pref("en")
        panel = _panel(sess)
        form = panel.form
        form.set_range_hint("数据全程")
        assert form.mode_combo.itemText(0) == "Threshold / Compare"
        frozen = form.current_range()

        i18n.set_language_pref("zh")
        panel.retranslate()
        assert form.mode_combo.itemText(0) == "阈值 / 比较"
        assert form.scope_combo.itemText(1) == "当前波形视窗"
        assert form.btn_pick.text() == "取自波形"
        assert form.btn_search.text() == "检索"
        assert form._state_hint.text() == "信号的值或枚举状态发生变化即记为事件"
        assert "持续时间" in form.duration_spin.toolTip()
        assert form.range_hint.text() == "数据全程"
        assert form.current_range() == frozen
        assert panel.summary.text() == "设置条件后点击「检索」"

        # 提示语（非控件文本）也随语言重新渲染
        panel._set_notice("info", "已保存常用条件：{name}", name="过压")
        i18n.set_language_pref("en")
        panel.retranslate()
        assert panel.summary.text() == "Saved conditions: 过压"
        assert form.mode_combo.itemText(0) == "Threshold / Compare"
        i18n.set_language_pref("zh")
        panel.retranslate()
        assert panel.summary.text() == "已保存常用条件：过压"
        assert form.btn_history.text() == "历史 ▾"
    finally:
        i18n.set_language_pref(old)


def test_scope_spin_values_stay_visible_and_english_text_is_not_clipped(app, session):
    """真实 GUI 截图验收发现：NoButtons 会抹掉数字，英文表头/组合框会被裁。"""
    sess, _ = session
    panel = _panel(sess)
    _search(panel, op="gt", threshold=10.8)
    form = panel.form
    for scope in (logic.SCOPE_FULL, logic.SCOPE_VIEW, logic.SCOPE_AB, logic.SCOPE_CUSTOM):
        form.scope_combo.setCurrentIndex(form.scope_combo.findData(scope))
        for spin in (form.start_spin, form.end_spin):
            assert spin.buttonSymbols() == QDoubleSpinBox.ButtonSymbols.UpDownArrows
            assert spin.text().strip()
        assert form.start_spin.isEnabled() is (scope == logic.SCOPE_CUSTOM)

    old = i18n.get_language_pref()
    old_theme = theme_tokens.get_mode()
    try:
        i18n.set_language_pref("en")
        panel.retranslate()
        for combo in (form.scope_combo, form.mode_combo):
            texts = [combo.itemText(i) for i in range(combo.count())]
            widest = max(combo.fontMetrics().horizontalAdvance(t) for t in texts)
            # 主题样式实际把约 64px 留给 padding + 下拉箭头 + 边框
            assert combo.minimumWidth() >= widest + 64
        for col in range(panel.model.columnCount()):
            header = str(panel.model.headerData(col, Qt.Orientation.Horizontal))
            assert panel.table.columnWidth(col) >= (
                panel.table.horizontalHeader().fontMetrics().horizontalAdvance(header) + 10
            )
        # apply_theme 会重新 polish 全局 QSS 的 min-width；英文宽度必须仍然生效。
        for mode in (theme_tokens.LIGHT_MODE, theme_tokens.DARK_MODE):
            theme_tokens.set_mode(mode)
            panel.apply_theme()
            for combo in (form.scope_combo, form.mode_combo):
                texts = [combo.itemText(i) for i in range(combo.count())]
                widest = max(combo.fontMetrics().horizontalAdvance(t) for t in texts)
                assert combo.minimumWidth() >= widest + 64
    finally:
        i18n.set_language_pref(old)
        theme_tokens.set_mode(old_theme)


def test_detached_float_window_retranslates_and_menu_refocuses(app, tmp_path, monkeypatch):
    """浮窗脱离主窗口子树仍能热切语言；菜单在浮窗被遮挡时置前而非隐藏。"""
    win, sess = _make_window(app, tmp_path, monkeypatch)
    try:
        win._menu_event_search.trigger()
        app.processEvents()
        assert win._menu_event_search.isCheckable()
        assert win._menu_event_search.isChecked()

        ctrl = win.event_search
        panel = ctrl.show_panel("float")
        app.processEvents()
        window = ctrl.window()
        assert ctrl.mode() == "float" and window is not None and window.isVisible()

        # 被其它窗口盖住（非活动窗）：菜单只置前，不隐藏
        calls: list[bool] = []
        monkeypatch.setattr(window, "isActiveWindow", lambda: False)
        monkeypatch.setattr(window, "present", lambda: calls.append(True))
        win._menu_event_search.trigger()
        assert calls == [True]
        assert ctrl.mode() == "float" and win._menu_event_search.isChecked()

        # 已在前台：再次触发菜单才是收起
        monkeypatch.setattr(window, "isActiveWindow", lambda: True)
        win._menu_event_search.trigger()
        assert ctrl.mode() == "hidden" and not win._menu_event_search.isChecked()

        old = i18n.get_language_pref()
        try:
            i18n.set_language_pref("en")
            win.apply_language()
            assert window._lbl_title.text() == "Event Search"
            assert panel.form.mode_combo.itemText(0) == "Threshold / Compare"
            # 脱离 MainWindow 的 QObject 子树后，显式刷新路径仍生效
            window.setParent(None)
            i18n.set_language_pref("zh")
            win.apply_language()
            assert window._lbl_title.text() == "事件检索"
            assert panel.form.mode_combo.itemText(0) == "阈值 / 比较"
            assert panel.form.btn_search.text() == "检索"
        finally:
            i18n.set_language_pref(old)
    finally:
        win.close()
        app.processEvents()
        try:
            sess.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 主窗口集成
def _make_window(app, tmp_path, monkeypatch):
    root_iso = tmp_path / "iso"
    for sub in ("home", "cfg", "log", "tmp"):
        (root_iso / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(root_iso / "home"))
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(root_iso / "cfg"))
    monkeypatch.setenv("FAST_BLF_LOG_DIR", str(root_iso / "log"))
    monkeypatch.setenv("TMPDIR", str(root_iso / "tmp"))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    monkeypatch.setenv("FBLF_NO_AUTO_UPDATE", "1")
    preset_store._DIR_CACHE.clear()
    (tmp_path / "fixture").mkdir()
    rec = recording.__wrapped__(tmp_path / "fixture")
    cfg = dict(rec, cache_dir=str(tmp_path / "cache"))
    sess = core.open_plot_session(cfg)
    win = main_mod.MainWindow()
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    win.resize(1500, 900)
    win.show()
    app.processEvents()
    _mount(win.preview_workspace, app, session=sess, cfg=cfg, keys=KEYS)
    return win, sess


def test_main_window_event_search_is_non_modal_and_linked(app, tmp_path, monkeypatch):
    win, sess = _make_window(app, tmp_path, monkeypatch)
    try:
        ws = win.preview_workspace
        win._menu_event_search.trigger()
        app.processEvents()
        ctrl = win.event_search
        panel = ctrl.panel()
        assert ctrl.mode() == "dock" and panel.isVisible()
        assert QApplication.activeModalWidget() is None
        assert panel.parentWidget() is ctrl._container and ctrl._container.parentWidget() is ws._main_col
        # 停靠在实时读数之上、波形之下
        layout = ws._main_v
        assert layout.indexOf(ctrl._container) < layout.indexOf(ws.live_readouts)
        assert layout.indexOf(ctrl._container) > layout.indexOf(ws._stage_stack)

        events = _search(panel, op="gt", threshold=10.8, duration=0.0)
        assert events

        # 面板打开期间主界面保持可用：缩放、A/B 游标、信号选择
        ws.canvas.set_view_window(0.0, 1.0, coarse=False)
        app.processEvents()
        assert ws.current_view_window() == (0.0, 1.0)
        ws.canvas._cursor_a, ws.canvas._cursor_b = 0.2, 0.6  # noqa: SLF001
        assert ws.ab_range() == (0.2, 0.6)
        assert win.isEnabled() and ws.isEnabled()

        # 单击高亮：不动视窗
        panel.select_source_row(0)
        first = events[0]
        assert win.annotation_overlay.highlight() == (first["start"], first["end"])
        assert ws.current_view_window() == (0.0, 1.0)

        # 双击定位：事件前后保留上下文，且不会关闭窗口
        panel.context_spin.setValue(0.1)
        ws.canvas.set_view_window(0.0, 0.05, coarse=False)
        panel._on_double_clicked(panel.proxy.index(0, 0))
        lo, hi = ws.current_view_window()
        assert lo == pytest.approx(max(0.0, first["start"] - 0.1), abs=1e-6)
        assert hi == pytest.approx(first["end"] + 0.1, abs=1e-6)
        assert ctrl.is_visible()

        # 菜单导航（F3）：面板可见时走同一套逻辑
        win._menu_event_next.trigger()
        assert panel.nav_label.text().startswith("2 /") or panel.nav_label.text().startswith("1 /")
        assert ctrl.is_visible()

        # 再次触发菜单收起，结果仍在
        win._menu_event_search.trigger()
        assert ctrl.mode() == "hidden" and panel.events()
        win._menu_event_search.trigger()
        assert ctrl.mode() == "dock" and panel.events()

        # 切换主题 / 语言不破坏面板
        win.apply_language()
        panel.form.threshold_spin.setValue(50.0)
        assert panel.is_stale()
    finally:
        win.close()
        app.processEvents()
        try:
            sess.close()
        except Exception:
            pass


def test_main_window_project_annotation_from_search_roundtrip(app, tmp_path, monkeypatch):
    win, sess = _make_window(app, tmp_path, monkeypatch)
    try:
        panel = win.event_search.show_panel()
        events = _search(panel, mode="state_change", duration=0.0)
        win.annotation_store.add(ea.Annotation(
            start=logic.event_start(events[0]), end=logic.event_end(events[0]),
            label=logic.annotation_default_label(events[0]), peak=logic.event_peak(events[0])))
        panel.model.refresh_annotations()
        assert panel.is_annotated(events[0]) and not panel.is_annotated(events[1])
        index = panel.model.index(0, panel.model._columns.index("note"))
        assert index.data() == "✓"
        # 检索面板打开不影响 .fbc 保存与报告元数据
        path = tmp_path / "with_search.fbc"
        assert win.save_fbc_project(str(path)) is not None and path.is_file()
        meta = win._collect_plot_meta("relative_s")
        assert meta["annotations"][0]["label"] == "Zero → Two"
        assert "event_search" not in path.read_text(encoding="utf-8")
    finally:
        win.close()
        app.processEvents()
        try:
            sess.close()
        except Exception:
            pass
