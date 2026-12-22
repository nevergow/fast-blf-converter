#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：事件检索 GUI 与事件标注（时间轴 / .fbc / HTML 报告）。

覆盖：
* AnnotationStore 归一化、排序、序列化与去重；
* AnnotationEditDialog 校验与回填；
* AnnotationOverlay 徽章命中、点击激活与高亮；
* EventSearchDialog 阈值/状态变化/限定时间窗（真实 Rust PlotSession）；
* 阈值事件导出 CSV、状态变化事件一键转标注；
* 主窗口保存 .fbc、重新打开后标注恢复、最近工程入口与 HTML 元数据；
* report_html 渲染事件标注表。
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDialog

import fast_blf_core as core
from gui import event_annotations as ea
from gui import event_detect_dialog as esd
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

def test_event_search_threshold_jump_and_csv_export(app, session, tmp_path: Path):
    sess, _cfg = session
    store = ea.AnnotationStore()
    dlg = esd.EventSearchDialog(sess, annotation_store=store)
    dlg.signal_combo.setCurrentIndex(dlg.signal_combo.findData(STANDARD))
    dlg.op_combo.setCurrentIndex(dlg.op_combo.findData("gt"))
    dlg.threshold_spin.setValue(10.8)
    dlg.duration_spin.setValue(0.2)

    events = dlg.run_search()
    assert len(events) == 1
    event = events[0]
    assert event["start"] == pytest.approx(0.25)
    assert event["end"] == pytest.approx(0.5)
    assert event["duration"] == pytest.approx(0.25)
    assert event["peak"] == pytest.approx(11.0)
    assert event["mode"] == "threshold"
    assert event["samples"] == 2
    assert dlg.result_table.rowCount() == 1
    assert "1" in dlg.status_label.text()
    assert dlg.export_btn.isEnabled()
    assert dlg.selected_event() == event
    assert dlg.result_table.item(0, 5).text() != ""

    dlg.result_table.selectRow(0)
    dlg._accept_selected()
    assert dlg.chosen_action == "jump"
    assert dlg.chosen_event == event

    out = esd.write_events_csv(tmp_path / "events", events)
    assert out.suffix == ".csv" and out.is_file()
    with out.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert float(rows[0]["start_s"]) == pytest.approx(0.25)
    assert float(rows[0]["end_s"]) == pytest.approx(0.5)
    assert rows[0]["mode"] == "threshold"
    assert rows[0]["samples"] == "2"


def test_event_search_state_change_adds_annotation(app, session, monkeypatch):
    sess, _cfg = session
    store = ea.AnnotationStore()
    dlg = esd.EventSearchDialog(sess, annotation_store=store)
    dlg.signal_combo.setCurrentIndex(dlg.signal_combo.findData(STANDARD))
    dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("state_change"))
    dlg.duration_spin.setValue(0.0)

    events = dlg.run_search()
    assert [round(e["start"], 3) for e in events] == [0.25, 0.75, 1.0, 1.25]
    assert all(e["mode"] == "state_change" for e in events)
    assert dlg.result_table.item(0, 5).text() == "Zero → Two"
    assert esd.event_detail_text(events[0]) == "Zero → Two"

    seen: dict = {}

    class _FakeEdit:
        def __init__(self, parent=None, *, start=0.0, end=0.0, label="", peak=None):
            seen.update(start=start, end=end, label=label, peak=peak)
            self._annotation = ea.Annotation(start=start, end=end, label=label, peak=peak)

        def exec(self):
            return QDialog.DialogCode.Accepted

        def annotation(self):
            return self._annotation

    monkeypatch.setattr(esd, "AnnotationEditDialog", _FakeEdit)
    dlg.result_table.selectRow(0)
    dlg._annotate_selected()
    assert seen["start"] == pytest.approx(0.25) and seen["end"] == pytest.approx(0.25)
    assert seen["label"] == "Zero → Two"
    assert seen["peak"] == pytest.approx(11.0)
    assert len(store) == 1
    saved = store.annotations()[0]
    assert saved.label == "Zero → Two" and saved.peak == pytest.approx(11.0)


def test_event_search_window_and_edge_spec(app, session):
    sess, _cfg = session
    dlg = esd.EventSearchDialog(sess)
    dlg.signal_combo.setCurrentIndex(dlg.signal_combo.findData(STANDARD))
    dlg.op_combo.setCurrentIndex(dlg.op_combo.findData("gt"))
    dlg.threshold_spin.setValue(10.8)
    dlg.duration_spin.setValue(0.0)
    dlg.window_check.setChecked(True)
    dlg.window_start_spin.setValue(0.6)
    dlg.window_end_spin.setValue(1.1)
    events = dlg.run_search()
    assert len(events) == 1
    assert events[0]["start"] == pytest.approx(1.0)

    dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("edge"))
    dlg.direction_combo.setCurrentIndex(dlg.direction_combo.findData("fall"))
    dlg.slope_spin.setValue(2.5)
    spec = dlg.build_spec()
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

        search_dialog = win.build_event_search_dialog()
        assert search_dialog is not None
        search_dialog.deleteLater()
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
