#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：事件检索 GUI 与事件标注（时间轴 / .fbc / HTML 报告）。

覆盖：
* AnnotationStore 归一化、排序、序列化与去重；
* AnnotationEditDialog 校验与回填；
* AnnotationOverlay 徽章命中、点击激活与高亮；
* EventSearchPanel 阈值/状态变化/限定时间窗（真实 Rust PlotSession，后台线程）；
* 阈值事件导出 CSV、状态变化事件一键转标注；
* 主窗口保存 .fbc、重新打开后标注恢复、最近工程入口与 HTML 元数据；
* report_html 渲染事件标注表。
"""

from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDialog, QMenu

import fast_blf_core as core
from gui import event_annotations as ea
from gui import event_search_logic as logic, event_search_panel as esp
from gui import i18n, presets as preset_store, report_html, theme_tokens
import gui.main as main_mod
from test_dbc_enum_gui import KEYS, _mount, _workspace
from test_dbc_enum_native import recording
from test_dbc_enum_session import STANDARD


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def session(tmp_path: Path):
    rec = recording.__wrapped__(tmp_path)
    cfg = dict(rec, cache_dir=str(tmp_path / "cache"))
    sess = core.open_plot_session(cfg)
    assert sess.add_signals(KEYS)["pending"] == 0
    yield sess, cfg
    sess.close()


# ---------------------------------------------------------------- 数据层

def test_annotation_store_normalizes_and_roundtrips() -> None:
    store = ea.AnnotationStore()
    calls: list[int] = []
    store.subscribe(lambda: calls.append(1))

    first = ea.Annotation(
        start=2.0, end=1.0, label="  欠压触发  ", note=" 复查 BMS ",
        peak=11.25, color="not-a-color",
    )
    assert (first.start, first.end) == (1.0, 2.0)
    assert first.duration == pytest.approx(1.0)
    assert first.label == "欠压触发" and first.note == "复查 BMS"
    assert first.peak == pytest.approx(11.25)
    assert first.color == ea.DEFAULT_ANNOTATION_COLOR

    second = ea.Annotation(start=0.25, end=0.5, label="", note="")
    store.add(first)
    store.add(second)
    assert len(store) == 2 and calls == [1, 1]
    assert [item.id for item in store.sorted_annotations()] == [second.id, first.id]
    assert store.get(first.id) is first

    payload = store.to_payload()
    assert set(payload[0]) == {"id", "start", "end", "label", "note", "peak", "color"}
    assert set(store.to_report()[0]) == {"start", "end", "label", "note", "peak", "color"}
    loaded = ea.AnnotationStore()
    loaded.load_payload(payload)
    assert [(a.id, a.start, a.end, a.label) for a in loaded.sorted_annotations()] == [
        (second.id, 0.25, 0.5, ""), (first.id, 1.0, 2.0, "欠压触发"),
    ]

    with pytest.raises(ValueError):
        store.add(ea.Annotation(start=0.0, end=1.0, id=first.id))
    updated = ea.Annotation(start=1.0, end=2.0, label="已复查", id=first.id)
    assert store.replace(updated) is True
    assert store.get(first.id).label == "已复查"
    assert store.remove(first.id) is True and store.get(first.id) is None
    assert store.clear() is True and len(store) == 0
    assert calls[-1] == 1


def test_annotation_edit_dialog_accept_and_validation(app, monkeypatch) -> None:
    warnings: list[tuple] = []
    monkeypatch.setattr(ea.QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    dlg = ea.AnnotationEditDialog(start=1.0, end=2.0, peak=11.25)
    dlg.label_edit.setText("  欠压  ")
    dlg.note_edit.setPlainText("检查 BMS 策略")
    dlg.color_combo.setCurrentIndex(1)
    expected_color = dlg.color_combo.currentData()
    dlg.accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    ann = dlg.annotation()
    assert ann is not None
    assert (ann.start, ann.end) == (1.0, 2.0)
    assert ann.label == "欠压" and ann.note == "检查 BMS 策略"
    assert ann.peak == pytest.approx(11.25) and ann.color == expected_color

    edited = ea.AnnotationEditDialog(annotation=ann)
    assert edited.label_edit.text() == "欠压"
    edited.label_edit.setText("欠压（已复查）")
    edited.accept()
    again = edited.annotation()
    assert again is not None and again.id == ann.id and again.label == "欠压（已复查）"

    bad = ea.AnnotationEditDialog(start=1.0, end=2.0)
    bad.end_spin.setValue(0.5)
    bad.accept()
    assert warnings, "结束时间早于开始时间应弹出提示"
    assert bad.annotation() is None
    assert bad.result() != QDialog.DialogCode.Accepted


# ---------------------------------------------------------------- 时间轴覆盖层

def test_annotation_overlay_marker_click_and_highlight(app):
    from test_commercial_menu_ui import _sample_static_data

    with _workspace(app) as ws:
        _mount(ws, app, static=_sample_static_data())
        ws.canvas.set_view_window(0.0, 4.0, coarse=False)
        app.processEvents()
        store = ea.AnnotationStore()
        overlay = ea.AnnotationOverlay(ws.canvas, store)
        annotation = ea.Annotation(start=1.0, end=2.0, label="充电后半段", note="检查温升")
        store.add(annotation)
        ws.canvas.set_view_window(0.0, 4.0, coarse=False)
        app.processEvents()

        rects = overlay.marker_rects()
        assert len(rects) == 1
        rect, rendered = rects[0]
        assert rendered.id == annotation.id
        assert overlay.annotation_at(rect.center()) is annotation

        activated: list[ea.Annotation] = []
        overlay.annotation_activated.connect(activated.append)
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            rect.center(), rect.center(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        handled = overlay.eventFilter(ws.canvas, press)
        assert handled is True
        assert len(activated) == 1 and activated[0].id == annotation.id

        overlay.set_highlight(1.0, 2.0)
        assert overlay.highlight() == (1.0, 2.0)
        store.remove(annotation.id)
        app.processEvents()
        assert overlay.marker_rects() == []
        overlay.clear_highlight()
        assert overlay.highlight() is None


# ---------------------------------------------------------------- 事件检索

def _search(panel, *, signal=STANDARD, **fields):
    """驱动面板控件并同步等待后台检索完成，返回事件列表。"""
    form = panel.form
    form.signal_combo.setCurrentIndex(form.signal_combo.findData(signal))
    if "mode" in fields:
        form.mode_combo.setCurrentIndex(form.mode_combo.findData(fields["mode"]))
    if "op" in fields:
        form.op_combo.setCurrentIndex(form.op_combo.findData(fields["op"]))
    if "threshold" in fields:
        form.threshold_spin.setValue(fields["threshold"])
    if "duration" in fields:
        form.duration_spin.setValue(fields["duration"])
    if "scope" in fields:
        form.scope_combo.setCurrentIndex(form.scope_combo.findData(fields["scope"]))
    assert panel.run_search() is True
    app = QApplication.instance()
    deadline = time.monotonic() + 5
    while panel.is_running() and time.monotonic() < deadline:
        app.processEvents()
    assert not panel.is_running()
    return panel.events()


def _panel(sess, store=None):
    host = esp.EventSearchHost(
        session=lambda: sess,
        signals=lambda: list(sess.info()["signals"]),
        time_bounds=lambda: (lambda b: (b["t_min"], b["t_max"]))(sess.time_bounds()),
        view_window=lambda: None,
        ab_range=lambda: None,
        selected_signal=lambda: STANDARD,
        annotation_store=lambda: store,
        quiet_dialogs=lambda: True,
    )
    return esp.EventSearchPanel(host)


def test_event_search_threshold_and_csv_export(app, session, tmp_path: Path):
    sess, _cfg = session
    panel = _panel(sess, ea.AnnotationStore())
    events = _search(panel, op="gt", threshold=10.8, duration=0.2)
    assert len(events) == 1
    event = events[0]
    assert event["start"] == pytest.approx(0.25)
    assert event["end"] == pytest.approx(0.5)
    assert event["duration"] == pytest.approx(0.25)
    assert event["peak"] == pytest.approx(11.0)
    assert event["mode"] == "threshold"
    assert event["samples"] == 2
    assert panel.model.rowCount() == 1
    assert "1" in panel.summary.text()
    assert panel.btn_export.isEnabled()

    out = panel.export_csv(str(tmp_path / "events"))
    assert out is not None and out.suffix == ".csv" and out.is_file()
    with out.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert float(rows[0]["start_s"]) == pytest.approx(0.25)
    assert float(rows[0]["end_s"]) == pytest.approx(0.5)
    assert rows[0]["mode"] == "threshold"
    assert rows[0]["samples"] == "2"
    assert tuple(rows[0]) == logic.EVENT_CSV_HEADER


def test_event_search_state_change_adds_annotation(app, session, monkeypatch):
    sess, _cfg = session
    store = ea.AnnotationStore()
    panel = _panel(sess, store)
    events = _search(panel, mode="state_change", duration=0.0)
    assert [round(e["start"], 3) for e in events] == [0.25, 0.75, 1.0, 1.25]
    assert all(e["mode"] == "state_change" for e in events)
    index = panel.model.index(0, panel.model._columns.index("change"))
    assert index.data() == "Zero → Two"
    assert logic.event_detail_text(events[0]) == "Zero → Two"

    seen: dict = {}

    class _FakeEdit:
        DialogCode = QDialog.DialogCode

        def __init__(self, parent=None, *, start=0.0, end=0.0, label="", peak=None):
            seen.update(start=start, end=end, label=label, peak=peak)
            self._annotation = ea.Annotation(start=start, end=end, label=label, peak=peak)

        def exec(self):
            return QDialog.DialogCode.Accepted

        def annotation(self):
            return self._annotation

    monkeypatch.setattr(esp, "AnnotationEditDialog", _FakeEdit)
    panel._host.quiet_dialogs = lambda: False
    panel.select_source_row(0)
    assert panel.annotate_selected() is True
    assert seen["start"] == pytest.approx(0.25) and seen["end"] == pytest.approx(0.25)
    assert seen["label"] == "Zero → Two"
    assert seen["peak"] == pytest.approx(11.0)
    saved = store.annotations()[0]
    assert saved.label == "Zero → Two" and saved.peak == pytest.approx(11.0)
    assert panel.is_annotated(events[0]) and not panel.is_annotated(events[1])


def test_event_search_scope_window_and_edge_spec(app, session):
    sess, _cfg = session
    panel = _panel(sess)
    form = panel.form
    form.scope_combo.setCurrentIndex(form.scope_combo.findData(logic.SCOPE_CUSTOM))
    form.start_spin.setValue(0.6)
    form.end_spin.setValue(1.1)
    events = _search(panel, op="gt", threshold=10.8, duration=0.0)
    assert len(events) == 1
    assert events[0]["start"] == pytest.approx(1.0)
    assert panel.current_result().range == (pytest.approx(0.6), pytest.approx(1.1))

    form.mode_combo.setCurrentIndex(form.mode_combo.findData("edge"))
    form.direction_combo.setCurrentIndex(form.direction_combo.findData("fall"))
    form.slope_spin.setValue(2.5)
    spec = form.query().to_spec(origin=0.0)
    assert spec["mode"] == "edge"
    assert spec["direction"] == "fall"
    assert spec["slope_threshold"] == pytest.approx(2.5)
    assert spec["window_start_rel"] == pytest.approx(0.6)
    assert spec["window_end_rel"] == pytest.approx(1.1)


# ---------------------------------------------------------------- 主窗口 / .fbc / 报告

def test_main_window_annotation_roundtrip_and_report_meta(
    app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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
    assert sess.add_signals(KEYS)["pending"] == 0

    win = main_mod.MainWindow()
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    win.show()
    app.processEvents()
    try:
        _mount(win.preview_workspace, app, session=sess, cfg=cfg, keys=KEYS)
        annotation = ea.Annotation(start=0.25, end=0.5, label="欠压", note="复查 BMS")
        win.annotation_store.add(annotation)
        app.processEvents()
        assert len(win.annotation_overlay.marker_rects()) == 1

        assert win._focus_time_range(0.25, 0.5) is True
        assert win.annotation_overlay.highlight() == (0.25, 0.5)
        lo, hi = win.preview_workspace.current_view_window()
        assert lo <= 0.25 and hi >= 0.5 and hi > lo

        meta = win._collect_plot_meta("relative_s")
        assert meta["annotations"] == [
            {"start": 0.25, "end": 0.5, "label": "欠压", "note": "复查 BMS",
             "peak": None, "color": ea.DEFAULT_ANNOTATION_COLOR}
        ]

        fbc_path = tmp_path / "annotated.fbc"
        saved = win.save_fbc_project(str(fbc_path))
        assert saved is not None and saved.is_file()
        data = json.loads(fbc_path.read_text(encoding="utf-8"))
        assert data["annotations"][0]["label"] == "欠压"
        assert data["annotations"][0]["start"] == pytest.approx(0.25)
        assert win._recent_fbc_paths()[0] == str(fbc_path.resolve())
        assert any(
            action.text() == "annotated.fbc"
            for action in win._menu_recent_fbc.actions()
            if not action.isSeparator()
        )

        win.annotation_store.clear()
        assert len(win.annotation_store) == 0
        assert win.open_fbc_project(str(fbc_path)) is not None
        app.processEvents()
        assert len(win.annotation_store) == 1
        assert win.annotation_store.annotations()[0].label == "欠压"

        assert win.event_search.panel() is None
        panel = win.event_search.show_panel()
        assert panel is not None and win.event_search.mode() == "dock"
        win.event_search.hide_panel()
    finally:
        try:
            sess.close()
        except Exception:
            pass
        win.close()
        app.processEvents()


def test_report_html_renders_annotations(tmp_path: Path):
    from test_report_html import _make_meta, _make_sample_report

    series = {
        "channel": 1, "message": "Batt", "signal": "PackVolt", "unit": "V",
        "t": [0.0, 1.0], "min": [10.0, 11.0], "max": [10.0, 11.0],
        "mean": [10.0, 11.0], "count": 2, "vmin": 10.0, "vmax": 11.0,
        "mean_all": 10.5, "first": 10.0, "last": 11.0,
    }
    report = _make_sample_report([series])
    meta = _make_meta()
    meta["annotations"] = [
        {"start": 0.25, "end": 0.5, "label": "<b>欠压</b>", "note": "复查 & 记录", "peak": 11.0},
    ]
    out = tmp_path / "annotated.html"
    result = report_html.generate_report(report, meta, out)
    assert result.get("ok") is True, result
    html_text = out.read_text(encoding="utf-8")
    assert "事件标注" in html_text
    assert "&lt;b&gt;欠压&lt;/b&gt;" in html_text
    assert "复查 &amp; 记录" in html_text


def test_annotation_manager_lists_type_note_and_clears(app) -> None:
    store = ea.AnnotationStore()
    store.add(ea.Annotation(start=0.2, end=0.2, label="点事件", note="备注文本"))
    store.add(ea.Annotation(start=0.0, end=1.0, label="区间事件"))
    dlg = ea.AnnotationManagerDialog(store, quiet_dialogs=True)
    texts = [dlg.list_widget.item(i).text() for i in range(dlg.list_widget.count())]
    assert any("点事件" in t and ("点" in t) for t in texts)
    assert any("区间事件" in t and ("区间" in t) for t in texts)
    assert any("备注文本" in t for t in texts)
    assert dlg.clear_btn.isEnabled()
    dlg.clear_all()
    assert store.count() == 0
    assert dlg.list_widget.count() == 0
    assert not dlg.clear_btn.isEnabled()
    dlg.deleteLater()


def test_canvas_context_menu_annotation_entries_and_delete(
    app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "fixture").mkdir()
    rec = recording.__wrapped__(tmp_path / "fixture")
    cfg = dict(rec, cache_dir=str(tmp_path / "cache"))
    sess = core.open_plot_session(cfg)
    assert sess.add_signals(KEYS)["pending"] == 0
    win = main_mod.MainWindow()
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    win.show()
    app.processEvents()
    try:
        _mount(win.preview_workspace, app, session=sess, cfg=cfg, keys=KEYS)
        annotation = ea.Annotation(start=0.25, end=0.5, label="欠压", note="复查 BMS")
        win.annotation_store.add(annotation)
        ws = win.preview_workspace
        ws.canvas.set_view_window(0.0, 1.0, coarse=False)
        app.processEvents()
        rects = [pair for pair in win.annotation_overlay.marker_rects() if pair[1].id == annotation.id]
        assert rects, "标注徽章应已绘制"
        center = rects[0][0].center().toPoint()

        from gui import plot_view

        captured: dict = {}
        state = {"pick": "none"}

        class FakeMenu(QMenu):
            def exec(self, *args, **kwargs):  # noqa: A003
                actions = [a for a in self.actions() if not a.isSeparator()]
                captured["texts"] = [a.text() for a in actions]
                if state["pick"] == "delete":
                    return next((a for a in actions if "删除此标注" in a.text()), None)
                return None

        monkeypatch.setattr(plot_view, "QMenu", FakeMenu)
        ws.canvas._last_context_pos = center  # noqa: SLF001
        ws._on_canvas_context_menu(QPoint(0, 0))
        assert any("管理标注" in t for t in captured["texts"])
        assert any("编辑此标注" in t for t in captured["texts"])
        assert any("删除此标注" in t for t in captured["texts"])

        state["pick"] = "delete"
        ws.canvas._last_context_pos = center  # noqa: SLF001
        ws._on_canvas_context_menu(QPoint(0, 0))
        assert win.annotation_store.get(annotation.id) is None
        assert win.annotation_store.count() == 0
    finally:
        try:
            sess.close()
        except Exception:
            pass
        win.close()
        app.processEvents()
