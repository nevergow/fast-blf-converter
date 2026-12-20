#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出页公式按钮/列表端到端回归（真实 MainWindow + Worker + BLF/DBC + CSV）。"""

from __future__ import annotations

import csv
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from gui import computed_expr, i18n, main as gui_main, presets as preset_store, theme_tokens

BLF = ROOT / "fixtures" / "multi_channel.blf"
DBC = ROOT / "fixtures" / "demo.dbc"
SPD = "ch1/VehSpd/Spd"
LEFT = Qt.MouseButton.LeftButton


def _wait(app, predicate, timeout, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError(f"timeout waiting for {what}")


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "isolated"
    home = root / "home"
    tmp = root / "tmp"
    xdg = root / "xdg"
    for d in (home, tmp, xdg, root / "cfg", root / "log"):
        d.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(home),
        "CFFIXED_USER_HOME": str(home),
        "TMPDIR": str(tmp),
        "FBLF_CONFIG_DIR": str(root / "cfg"),
        "FAST_BLF_LOG_DIR": str(root / "log"),
        "XDG_CONFIG_HOME": str(xdg),
        "QT_QPA_PLATFORM": "offscreen",
        "FBLF_NO_RESTORE_WORKSPACE": "1",
        "FBLF_NO_AUTO_UPDATE": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    preset_store._DIR_CACHE.clear()
    prev_lang = i18n.get_language_pref()
    prev_mode = theme_tokens.get_mode()
    prev_motion = theme_tokens.get_reduce_motion()
    qt_app = QApplication.instance() or QApplication(["pytest-export-formula"])
    gui_main.load_theme(qt_app, theme_tokens.LIGHT_MODE)
    theme_tokens.set_reduce_motion(True)
    try:
        yield qt_app
    finally:
        i18n.set_language_pref(prev_lang)
        theme_tokens.set_reduce_motion(prev_motion)
        if isinstance(qt_app, QApplication):
            try:
                gui_main.load_theme(qt_app, prev_mode)
            except Exception:  # noqa: BLE001
                pass
        preset_store._DIR_CACHE.clear()


def _close_window(win, app):
    try:
        dlg = app.activeModalWidget()
        if dlg is not None:
            dlg.reject()
    except Exception:  # noqa: BLE001
        pass
    try:
        for attr in ("convert_worker", "scan_worker", "dbc_worker", "plot_worker"):
            worker = getattr(win, attr, None)
            if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
                worker.cancel()
        app.processEvents()
    except Exception:  # noqa: BLE001
        pass
    try:
        win.close()
        app.processEvents()
        dead = time.monotonic() + 3.0
        while time.monotonic() < dead:
            app.processEvents()
            QTest.qWait(10)
        for attr in ("convert_worker", "scan_worker", "dbc_worker", "plot_worker"):
            worker = getattr(win, attr, None)
            if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
                worker.wait(1000)
    except Exception:  # noqa: BLE001
        pass


@contextmanager
def _window(app, *, with_dbc=True, select_spd=True):
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    win.set_language_mode("zh", persist=False)
    win.resize(1280, 820)
    win.show()
    app.processEvents()
    try:
        if with_dbc:
            assert win.add_blf_paths([str(BLF)]) == 1
            win.apply_dbc_map({1: str(DBC)})
            win.start_parse_signals()

            def _parsed():
                ch = (win.channel_summary or {}).get("1") or {}
                names = {
                    str(sig.get("name"))
                    for msg in (ch.get("messages") or [])
                    for sig in (msg.get("signals") or [])
                }
                return (
                    "Spd" in names
                    and win.scan_worker is None
                    and win.dbc_worker is None
                )

            _wait(app, _parsed, 15, "real BLF/DBC parse")
            if select_spd:
                win._on_signals_dragged_in([SPD], -1)
                app.processEvents()
                assert SPD in win._selected_order
        win.switch_workspace("convert", animate=False, persist=False)
        app.processEvents()
        yield win
    finally:
        _close_window(win, app)


def _drive_modal(app, trigger, handler, timeout=5.0):
    state = {"seen": False, "title": "", "error": None, "done": False}
    deadline = time.monotonic() + timeout
    timer = QTimer()

    def poll():
        if state["done"]:
            timer.stop()
            return
        dlg = app.activeModalWidget()
        if not isinstance(dlg, computed_expr.ComputedSignalDialog):
            dlg = next(
                (
                    w for w in app.topLevelWidgets()
                    if isinstance(w, computed_expr.ComputedSignalDialog) and w.isVisible()
                ),
                None,
            )
        if isinstance(dlg, computed_expr.ComputedSignalDialog):
            state["seen"] = True
            state["title"] = dlg.windowTitle()
            try:
                handler(dlg)
            except BaseException as exc:  # noqa: BLE001
                state["error"] = exc
            finally:
                state["done"] = True
                timer.stop()
                try:
                    if dlg.isVisible():
                        dlg.reject()
                except RuntimeError:
                    pass
            return
        if time.monotonic() > deadline:
            timer.stop()

    timer.timeout.connect(poll)
    timer.start(10)
    try:
        trigger()
        wait_deadline = time.monotonic() + timeout
        while not state["seen"] and not state["done"] and time.monotonic() < wait_deadline:
            app.processEvents()
            QTest.qWait(10)
    finally:
        timer.stop()
    if state["error"] is not None:
        raise state["error"]
    return state


def _cancel_button(dlg):
    for btn in dlg.findChildren(QPushButton):
        if btn.text() == "取消":
            return btn
    raise AssertionError("cancel button not found")


def _csv_tables(out_dir):
    tables = []
    for path in sorted(Path(out_dir).rglob("*.csv")):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = list(reader.fieldnames or [])
            rows = list(reader)
        tables.append((path, headers, rows))
    return tables


def _wait_convert(win, app, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if win.convert_worker is None and win.last_report is not None:
            break
        QTest.qWait(15)
    else:
        raise AssertionError(
            f"convert timeout; error={win.last_error!r} worker={win.convert_worker!r}"
        )
    assert win.last_error is None
    assert win.last_report and win.last_report.get("ok") is True


def test_no_dbc_click_prompts_without_crash_or_dialog(app):
    with _window(app, with_dbc=False, select_spd=False) as win:
        panel = win.export_formula_panel
        assert panel.row_keys() == []
        assert panel.lbl_empty.isVisibleTo(panel)
        before = [
            w for w in app.topLevelWidgets()
            if isinstance(w, computed_expr.ComputedSignalDialog)
        ]
        QTest.mouseClick(win.btn_export_open_formula, LEFT)
        app.processEvents()
        after = [
            w for w in app.topLevelWidgets()
            if isinstance(w, computed_expr.ComputedSignalDialog)
        ]
        assert len(after) == len(before)
        assert not win.preview_workspace.computed_specs()
        assert "请先加载 DBC" in win.lbl_status.text()


def test_export_formula_create_edit_cancel_tabs_theme_and_real_export(app, tmp_path):
    with _window(app) as win:
        panel = win.export_formula_panel
        ws = win.preview_workspace
        assert panel.row_keys() == []
        assert panel.lbl_empty.isVisibleTo(panel)
        assert win.chk_export_computed.isChecked() is True
        global_switch_initial = win.chk_export_computed.isChecked()

        # 1) 真实按钮点击 -> 真实 ComputedSignalDialog（新建） -> 确定保存
        name = "SpdDoubled"
        unit = "km/h"
        expr = "A * 2"
        created: dict[str, str] = {}

        def fill_new(dlg):
            assert dlg.windowTitle() == "新建计算信号 (ƒ)"
            dlg.edit_name.setText(name)
            dlg.edit_unit.setText(unit)
            dlg.edit_expr.setText(expr)
            idx = dlg.combo_var_a.findData(SPD)
            assert idx >= 0
            dlg.combo_var_a.setCurrentIndex(idx)
            QApplication.processEvents()
            assert dlg.combo_var_a.currentData() == SPD
            assert dlg.btn_ok.isEnabled()
            QTest.mouseClick(dlg.btn_ok, LEFT)

        state = _drive_modal(app, lambda: QTest.mouseClick(win.btn_export_open_formula, LEFT), fill_new)
        assert state["seen"] and state["title"] == "新建计算信号 (ƒ)"
        assert app.activeModalWidget() is None
        specs = ws.computed_specs()
        assert len(specs) == 1
        key = specs[0].key
        assert key.startswith("calc/")
        assert (specs[0].name, specs[0].expr, specs[0].unit) == (name, expr, unit)
        assert specs[0].vars.get("A") == SPD

        # 列表实际显示名称/表达式/单位/导出状态且只出现一次
        assert panel.list.isVisibleTo(panel)
        assert not panel.lbl_empty.isVisibleTo(panel)
        assert panel.row_keys() == [key]
        texts = panel.row_texts()
        assert len(texts) == 1
        assert texts[0].count(name) == 1
        assert expr in texts[0] and f"[{unit}]" in texts[0]
        rows = panel.rows()
        assert len([r for r in rows if r.key == key]) == 1
        assert (rows[0].name, rows[0].expr, rows[0].unit) == (name, expr, unit)
        assert rows[0].exported is True
        snap_keys = [r["key"] for r in win.export_formula_snapshot()["rows"]]
        assert snap_keys == [key]
        assert "ƒ 公式 1 个 · 随导出" in win.lbl_export_estimate.text()

        # 2) 取消对话框：不改变状态与列表；面板的“+ 新建”也走真实入口
        before_rows = panel.rows()
        before_specs = [s.to_dict() for s in ws.computed_specs()]

        def cancel_new(dlg):
            assert dlg.windowTitle() == "新建计算信号 (ƒ)"
            dlg.edit_name.setText("ShouldNotSave")
            dlg.edit_expr.setText("A * 99")
            QTest.mouseClick(_cancel_button(dlg), LEFT)

        state = _drive_modal(app, lambda: QTest.mouseClick(win.btn_export_open_formula, LEFT), cancel_new)
        assert state["seen"]
        app.processEvents()
        assert [s.to_dict() for s in ws.computed_specs()] == before_specs
        assert panel.rows() == before_rows
        assert panel.row_keys() == [key]

        state = _drive_modal(app, lambda: QTest.mouseClick(panel.btn_new, LEFT), cancel_new)
        assert state["seen"]
        app.processEvents()
        assert [s.to_dict() for s in ws.computed_specs()] == before_specs
        assert panel.row_keys() == [key]

        # 3) 从列表点选后编辑：回填原 Spec，保存仍复用原 key，表达式刷新不重复
        item = panel.list.item(0)
        panel.list.scrollToItem(item)
        app.processEvents()
        rect = panel.list.visualItemRect(item)
        assert not rect.isEmpty()
        QTest.mouseClick(panel.list.viewport(), LEFT, pos=rect.center())
        app.processEvents()
        assert panel.selected_key() == key
        assert panel.btn_edit.isEnabled()

        new_expr = "A * 3"

        def edit_existing(dlg):
            assert dlg.windowTitle() == "编辑计算信号"
            assert dlg.edit_name.text() == name
            assert dlg.edit_unit.text() == unit
            assert dlg.edit_expr.text() == expr
            assert dlg.combo_var_a.currentData() == SPD
            dlg.edit_expr.setText(new_expr)
            QApplication.processEvents()
            assert dlg.btn_ok.isEnabled()
            QTest.mouseClick(dlg.btn_ok, LEFT)

        state = _drive_modal(app, lambda: QTest.mouseClick(panel.btn_edit, LEFT), edit_existing)
        assert state["seen"] and state["title"] == "编辑计算信号"
        specs = ws.computed_specs()
        assert len(specs) == 1 and specs[0].key == key
        assert specs[0].expr == new_expr
        assert panel.row_keys() == [key]
        assert len([r for r in panel.rows() if r.key == key]) == 1
        assert panel.rows()[0].expr == new_expr
        assert new_expr in panel.row_texts()[0]
        assert win.chk_export_computed.isChecked() == global_switch_initial

        # 关闭编辑对话框也不改变状态
        before_rows = panel.rows()
        before_specs = [s.to_dict() for s in ws.computed_specs()]

        def close_edit(dlg):
            assert dlg.edit_expr.text() == new_expr
            dlg.edit_expr.setText("A * 123")
            dlg.close()

        state = _drive_modal(app, lambda: QTest.mouseClick(panel.btn_edit, LEFT), close_edit)
        assert state["seen"]
        app.processEvents()
        assert [s.to_dict() for s in ws.computed_specs()] == before_specs
        assert panel.rows() == before_rows
        assert panel.row_keys() == [key]

        # 4) 切换标签页 / 工作区：立即同步当前工作区公式且不重复、不串页
        win.create_view_tab("公式第二页")
        app.processEvents()
        assert panel.row_keys() == []
        assert not ws.computed_specs()
        assert panel.lbl_empty.isVisibleTo(panel)
        win.switch_view_tab(0)
        app.processEvents()
        assert panel.row_keys() == [key]
        assert [s.key for s in ws.computed_specs()] == [key]
        assert len(panel.row_texts()) == 1
        win.switch_workspace("preview", animate=False, persist=False)
        app.processEvents()
        assert panel.row_keys() == [key]
        win.switch_workspace("convert", animate=False, persist=False)
        app.processEvents()
        assert panel.row_keys() == [key]
        assert panel.row_keys() == [r["key"] for r in win.export_formula_snapshot()["rows"]]

        # 5) 中英 / 亮暗主题热切换（新模块独立支持）
        win.set_language_mode("en", persist=False)
        app.processEvents()
        assert panel.lbl_title.text() == "Export formulas"
        assert "Included in export" in panel.row_texts()[0]
        win.set_theme_mode(theme_tokens.DARK_MODE, persist=False, animate=False)
        assert "exportFormulaPanel" in panel.styleSheet()
        win.set_theme_mode(theme_tokens.LIGHT_MODE, persist=False, animate=False)
        win.set_language_mode("zh", persist=False)
        app.processEvents()
        assert panel.lbl_title.text() == "导出公式列表"
        assert panel.row_keys() == [key]

        # 6) 全局导出勾选 -> 真实 GUI start_convert -> CSV 含该列且值来自真实 Spd 源
        assert win.chk_export_computed.isChecked() is True
        out_on = tmp_path / "out_formula_on"
        win.start_convert(out_dir=str(out_on))
        _wait_convert(win, app)
        tables_on = _csv_tables(out_on)
        comp_hits = [
            (path, headers, rows)
            for path, headers, rows in tables_on
            if name in headers
        ]
        assert comp_hits, f"computed column {name} missing from CSV tables: {[h for _, h, _ in tables_on]}"
        comp_path, comp_headers, comp_rows = comp_hits[0]
        assert comp_headers.count(name) == 1
        src_rows = next(
            (
                rows for _p, headers, rows in tables_on
                if "Spd" in headers and name not in headers
            ),
            None,
        )
        assert src_rows is not None
        src_map = {
            round(float(r["timestamp"]), 6): float(r["Spd"])
            for r in src_rows
            if r.get("timestamp") not in (None, "") and r.get("Spd") not in (None, "")
        }
        matched = 0
        for row in comp_rows:
            ts_raw, val_raw = row.get("timestamp"), row.get(name)
            if ts_raw in (None, "") or val_raw in (None, ""):
                continue
            ts = round(float(ts_raw), 6)
            if ts in src_map:
                assert float(val_raw) == pytest.approx(src_map[ts] * 3.0, rel=1e-4, abs=1e-4)
                matched += 1
                if matched >= 5:
                    break
        assert matched >= 3, f"no representative values matched in {comp_path}"

        # 7) 取消全局勾选（用户操作）-> 列表状态同步但复选框不被擅改 -> CSV 不产生该列
        before_rows = panel.rows()
        assert all(r.exported for r in before_rows)
        win.chk_export_computed.setChecked(False)
        app.processEvents()
        assert win.chk_export_computed.isChecked() is False
        rows_off = panel.rows()
        assert len(rows_off) == 1 and rows_off[0].key == key
        assert rows_off[0].exported is False
        assert "未导出" in panel.row_texts()[0]
        assert "全局导出关闭" in win.lbl_export_estimate.text()
        out_off = tmp_path / "out_formula_off"
        win.start_convert(out_dir=str(out_off))
        _wait_convert(win, app)
        tables_off = _csv_tables(out_off)
        assert tables_off
        assert all(name not in headers for _p, headers, _rows in tables_off)
        # 列表刷新/重绘不擅改用户关闭状态
        win.refresh_export_formula_panel()
        app.processEvents()
        assert win.chk_export_computed.isChecked() is False
