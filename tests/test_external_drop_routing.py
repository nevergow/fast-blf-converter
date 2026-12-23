"""拖拽目标分流：按后缀高亮对应分组，.fbc 全窗口提示，其他数据折叠时自动展开。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent

from gui import external_drop_routing
from gui.external_drop_routing import DropTargets, classify_drop_paths
from tests.test_export_formula import _window, app  # noqa: F401


def _event(cls, paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    ev = cls(
        QPoint(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    # QDragEnterEvent 只保存 QMimeData 的裸指针；必须保证它比事件活得久。
    ev._keep_mime = mime
    return ev


def test_classify_drop_paths_by_suffix(tmp_path):
    def p(name):
        return str(tmp_path / name)

    assert classify_drop_paths([p("a.BLF")]) == DropTargets(blf=True)
    assert classify_drop_paths([p("a.dat"), p("b.mf4")]) == DropTargets(blf=True)
    assert classify_drop_paths([p("a.dbc")]) == DropTargets(dbc=True)
    for ext in ("csv", "tsv", "xlsx", "xls", "CSV"):
        t = classify_drop_paths([p(f"data.{ext}")])
        assert t == DropTargets(external=True), ext
        assert t.blf is False
    assert classify_drop_paths([p("proj.fbc")]) == DropTargets(fbc=True)
    assert classify_drop_paths([p("preset.json")]) == DropTargets(preset=True)
    mixed = classify_drop_paths([p("a.csv"), p("b.blf"), p("c.dbc")])
    assert (mixed.blf, mixed.dbc, mixed.external, mixed.fbc) == (True, True, True, False)
    assert not classify_drop_paths([]).any


def test_drag_highlight_csv_xlsx_targets_external_group(app, tmp_path):  # noqa: F811
    csv = tmp_path / "a.csv"
    csv.write_text("time,value\n0,1\n", encoding="utf-8")
    xlsx = tmp_path / "b.xlsx"
    xlsx.write_bytes(b"placeholder")
    xls = tmp_path / "c.xls"
    xls.write_bytes(b"placeholder")
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False, persist=False)
        app.processEvents()
        for path in (csv, xlsx, xls):
            win.set_sidebar_section_collapsed("other", True)
            assert win._sidebar_collapsed["other"] is True
            win.dragEnterEvent(_event(QDragEnterEvent, [path]))
            app.processEvents()
            # 高亮落在“其他数据”而不是 BLF；折叠的“其他数据”在悬停时自动展开。
            assert win.external_side_panel.property("dropActive") is True
            assert win.external_scroll.property("dropActive") is True
            assert not bool(win.blf_panel.property("dropActive"))
            assert not bool(win.dbc_side_panel.property("dropActive"))
            assert win._sidebar_collapsed["other"] is False
            # 再移动到窗口其它位置(dragMove)仍保持“其他数据”高亮
            win.dragMoveEvent(_event(QDragMoveEvent, [path]))
            assert win.external_side_panel.property("dropActive") is True
            assert not bool(win.blf_panel.property("dropActive"))
            win.dragLeaveEvent(QDragLeaveEvent())
            app.processEvents()
            assert not bool(win.external_side_panel.property("dropActive"))
            assert not bool(win.external_scroll.property("dropActive"))


def test_drag_highlight_blf_and_dbc_stay_in_their_groups(app, tmp_path):  # noqa: F811
    blf = tmp_path / "log.blf"
    blf.write_bytes(b"placeholder")
    dbc = tmp_path / "signals.dbc"
    dbc.write_text("VERSION \"\"\n", encoding="utf-8")
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False, persist=False)
        win.dragEnterEvent(_event(QDragEnterEvent, [blf]))
        assert win.blf_panel.property("dropActive") is True
        assert "松开" in win.btn_blf_empty_add.text()
        assert not bool(win.external_side_panel.property("dropActive"))
        win.dragLeaveEvent(QDragLeaveEvent())
        assert not bool(win.blf_panel.property("dropActive"))
        win.dragEnterEvent(_event(QDragEnterEvent, [dbc]))
        assert win.dbc_side_panel.property("dropActive") is True
        assert not bool(win.external_side_panel.property("dropActive"))
        assert not bool(win.blf_panel.property("dropActive"))
        win.dragLeaveEvent(QDragLeaveEvent())


def test_drag_fbc_shows_whole_window_open_project_overlay(app, tmp_path):  # noqa: F811
    fbc = tmp_path / "proj.fbc"
    fbc.write_bytes(b"{}")
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False, persist=False)
        win.dragEnterEvent(_event(QDragEnterEvent, [fbc]))
        overlay = win._project_drop_overlay
        assert overlay is not None
        assert overlay.isVisible()
        assert ".fbc" in overlay.text()
        assert overlay.geometry() == win.rect()
        assert not bool(win.external_side_panel.property("dropActive"))
        assert not bool(win.blf_panel.property("dropActive"))
        win.dragLeaveEvent(QDragLeaveEvent())
        assert not overlay.isVisible()


def test_drop_routes_xls_to_external_importer(app, tmp_path, monkeypatch):  # noqa: F811
    xls = tmp_path / "legacy.xls"
    xls.write_bytes(b"placeholder")
    seen: list[str] = []
    with _window(app, with_dbc=False) as win:
        monkeypatch.setattr(win, "import_external_data_paths", lambda paths, **kw: seen.extend(paths) or [])
        handled = win._handle_external_files_drop([str(xls)])
        assert handled is True
        assert seen == [str(xls)]
        assert external_drop_routing.classify_drop_paths([str(xls)]).external is True
