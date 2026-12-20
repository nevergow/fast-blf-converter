"""Offscreen integration regressions for the shared DBC filter."""
from pathlib import Path
from time import monotonic

import pytest
from PySide6.QtCore import QModelIndex, QPoint, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from gui import i18n, theme_tokens
from gui.check_delegate import BOX_LEFT_PAD, BOX_SIZE
from gui.main import MainWindow
from gui.plot_selected_list import _SelectedSignalDelegate
from gui.signal_tree import CH_ROLE, MSG_FRAMES_ROLE, MSG_ROLE, SIG_ROLE


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SPD = "ch1/VehSpd/Spd"
VALID = "ch1/VehSpd/SpdValid"
TEMP = "ch1/BattTemp/Temp1"
NO_FRAMES = "ch9/VehSpd/Spd"
DATA = {SPD, VALID, TEMP, "ch1/BattTemp/Temp2"}
ALL = DATA | {"ch1/Insulation/Res"} | {
    f"ch9/{key.split('/', 1)[1]}" for key in DATA | {"ch1/Insulation/Res"}
}
LEFT = Qt.MouseButton.LeftButton


def _wait_for(predicate, message, timeout=5):
    deadline = monotonic() + timeout
    while not predicate() and monotonic() < deadline:
        QTest.qWait(15)
    assert predicate(), message


def _click(button):
    assert button.isVisible() and button.isEnabled(), button.objectName()
    QTest.mouseClick(button, LEFT)
    QApplication.processEvents()


def _click_menu_action(open_menu, find_action):
    """Drive the visible menu even when its popup runs a nested Qt event loop."""
    clicked = False
    deadline = monotonic() + 2
    timer = QTimer()

    def select_action():
        nonlocal clicked
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu) or not menu.isVisible():
            return
        action = find_action(menu)
        if action is not None and action.isVisible() and action.isEnabled():
            rect = menu.actionGeometry(action)
            if not rect.isEmpty():
                timer.stop()
                clicked = True
                QTest.mouseClick(menu, LEFT, pos=rect.center())
                if menu.isVisible():
                    menu.close()
                return
        if monotonic() >= deadline:
            menu.close()

    timer.timeout.connect(select_action)
    timer.start(20)
    try:
        open_menu()
        while not clicked and monotonic() < deadline:
            QTest.qWait(20)
    finally:
        timer.stop()
    assert clicked, "The expected menu action did not become visible and enabled"
    QApplication.processEvents()


def _legend_hit(panel, key, hit_rect):
    assert panel.isVisible() and panel.list.isVisible()
    item = panel.list.item(panel.keys().index(key))
    panel.list.scrollToItem(item)
    QApplication.processEvents()
    pos = hit_rect(panel.list.visualItemRect(item)).center()
    assert panel.list.itemAt(pos) is item
    return pos


def _key(index):
    return f"ch{index.data(CH_ROLE)}/{index.data(MSG_ROLE)}/{index.data(SIG_ROLE)}"


def _signals(model, parent=QModelIndex()):
    for row in range(model.rowCount(parent)):
        index = model.index(row, 0, parent)
        if index.data(SIG_ROLE) is not None:
            yield index
        yield from _signals(model, index)


def _groups(win):
    return ((win.btn_preview_flt_all, win.preview_btn_hide_zero, win.preview_btn_only_checked),
            (win.btn_convert_flt_all, win.btn_hide_zero, win.btn_only_checked))


def _assert_filter(win, mode, keys, count):
    assert win.signal_view.model() is win.signal_proxy
    active_workspace = 0 if win.mode_switch.current_key() == "preview" else 1
    for index, group in enumerate(_groups(win)):
        assert [btn.isVisible() for btn in group] == [index == active_workspace] * 3
        assert [btn.isChecked() for btn in group] == [i == mode for i in range(3)]
        assert group[2].text() == f"已选 · {count}"
    assert win.lbl_export_estimate.text().splitlines()[0] == (
        f"{len(win.entries)} 个 BLF 文件 · 已选 {count} 个信号"
    )
    assert {_key(i) for i in _signals(win.signal_proxy)} == keys
    if mode == 2 and not keys:
        assert win.signal_proxy.rowCount() == 0


def _toggle_signal(win, key):
    view = win.signal_view
    assert view.isVisible() and view.isEnabled()
    index = next(i for i in _signals(win.signal_proxy) if _key(i) == key)
    parent = index.parent()
    while parent.isValid():
        view.expand(parent)
        parent = parent.parent()
    view.scrollTo(index)
    QApplication.processEvents()
    rect = view.visualRect(index)
    hit = QPoint(rect.left() + BOX_LEFT_PAD + BOX_SIZE // 2, rect.center().y())
    assert view.viewport().rect().contains(hit) and view.indexAt(hit) == index
    view.setCurrentIndex(index)
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Space)
    QApplication.processEvents()


def _switch_workspace(win, mode):
    switch = win.mode_switch
    if switch.current_key() != mode:
        _click(switch)
    assert switch.current_key() == mode


@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["dbc-filter-test"])
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FBLF_NO_AUTO_UPDATE", "1")
    last_motion = theme_tokens.get_reduce_motion()
    last_language = i18n.get_language_pref()
    window = MainWindow()
    try:
        window.quiet_dialogs = True
        theme_tokens.set_reduce_motion(True)
        window.preview_cache_dir = str(tmp_path / "plot-cache")
        window.set_language_mode("zh", persist=False)
        window.switch_workspace("preview", animate=False, persist=False)
        window.resize(1400, 850)
        window.show()
        app.processEvents()
        window.preview_workspace.set_legend_visible(True)
        app.processEvents()
        assert window.selected_panel.isVisible()
        window.add_blf_paths([str(FIXTURES / "multi_channel.blf")])
        for channel in (1, 9):
            window.bind_dbc_to_channel(channel, str(FIXTURES / "demo.dbc"))
        _click(window.preview_btn_rescan)
        _wait_for(lambda: window.dbc_worker is None, "DBC worker did not finish")
        _assert_filter(window, 0, ALL, 10)
        preview, _ = _groups(window)
        _click(preview[1])
        _assert_filter(window, 1, set(), 10)
        assert window.signal_proxy.rowCount() == 0  # DBC loaded but BLF not yet scanned.
        _click(preview[0])
        _assert_filter(window, 0, ALL, 10)
        _click(window.btn_blf_parse_toggle)
        _wait_for(lambda: window.scan_worker is None, "BLF worker did not finish")
        frames = {_key(i): i.parent().data(MSG_FRAMES_ROLE) for i in _signals(window.signal_proxy)}
        assert frames[SPD] > 0 and frames[NO_FRAMES] == 0  # Same CAN ID, different channel.
        assert frames["ch1/Insulation/Res"] == 0  # Same channel, different CAN ID.
        yield window
    finally:
        window.close()
        app.processEvents()
        theme_tokens.set_reduce_motion(last_motion)
        i18n.set_language_pref(last_language)


def test_filter_buttons_proxy_search_and_visible_select_all(win):
    preview, convert = _groups(win)
    _click(win.selected_panel.btn_clear)
    _assert_filter(win, 0, ALL, 0)
    _toggle_signal(win, SPD)
    _toggle_signal(win, NO_FRAMES)
    selected = {SPD, NO_FRAMES}
    _assert_filter(win, 0, ALL, 2)

    for mode, buttons in (("preview", preview), ("convert", convert)):
        _switch_workspace(win, mode)
        for position, expected in ((1, DATA), (1, DATA), (2, selected), (2, selected), (0, ALL)):
            _click(buttons[position])
            _assert_filter(win, position, expected, 2)

    for buttons in (preview, convert):
        assert buttons[1].toolTip() == "仅显示当前日志中有实际帧数据的信号"
    win.set_language_mode("en", persist=False)
    for buttons in (preview, convert):
        assert buttons[1].toolTip() == "Show only signals with actual frames in the current log"
        assert buttons[2].text() == "Selected · 2"
    assert win.lbl_export_estimate.text().splitlines()[0] == "1 log file(s) · 2 signal(s)"
    win.set_language_mode("zh", persist=False)

    preview[1].setChecked(True)
    _assert_filter(win, 1, DATA, 2)
    preview[1].setChecked(False)
    _assert_filter(win, 0, ALL, 2)
    win.signal_proxy.set_hide_zero_frame(True)
    _assert_filter(win, 1, DATA, 2)
    win.signal_proxy.set_only_checked(True)
    _assert_filter(win, 2, selected, 2)
    win.signal_proxy.set_hide_zero_frame(False)
    _assert_filter(win, 2, selected, 2)
    win.signal_proxy.set_only_checked(False)
    _assert_filter(win, 0, ALL, 2)

    win.search_edit.setFocus()
    QTest.keyClicks(win.search_edit, "VehSpd")
    _wait_for(lambda: win.signal_proxy.keyword() == "vehspd", "search timer did not apply")
    _assert_filter(win, 0, {SPD, VALID, NO_FRAMES, "ch9/VehSpd/SpdValid"}, 2)
    _click(convert[1])
    _assert_filter(win, 1, {SPD, VALID}, 2)
    assert win.chk_select_all.checkState() == Qt.CheckState.PartiallyChecked
    assert win.chk_select_all.text() == "全选（1/2）"
    _click(win.chk_select_all)
    _assert_filter(win, 1, {SPD, VALID}, 3)
    assert win.chk_select_all.checkState() == Qt.CheckState.Checked
    assert win.chk_select_all.text() == "全选（2/2）"
    _click(win.chk_select_all)
    _assert_filter(win, 1, {SPD, VALID}, 1)
    assert win.chk_select_all.checkState() == Qt.CheckState.Unchecked
    assert win.chk_select_all.text() == "全选（0/2）"
    assert win.search_edit.text() == win.preview_search_edit.text() == "VehSpd"

    # A selected-list locate request for a filtered-out signal restores All and clears search.
    _switch_workspace(win, "preview")
    _assert_filter(win, 1, {SPD, VALID}, 1)
    assert win.search_edit.text() == win.preview_search_edit.text() == "VehSpd"
    viewport = win.selected_panel.list.viewport()
    pos = _legend_hit(win.selected_panel, NO_FRAMES, lambda rect: rect)
    _click_menu_action(
        lambda: QApplication.sendEvent(viewport, QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, pos, viewport.mapToGlobal(pos))),
        lambda menu: next((action for action in menu.actions() if action.text() == "在 DBC 树中定位"), None),
    )
    _assert_filter(win, 0, ALL, 1)
    assert win.search_edit.text() == win.preview_search_edit.text() == ""
    assert _key(win.signal_view.currentIndex()) == NO_FRAMES

    _click(preview[1])
    _assert_filter(win, 1, DATA, 1)
    _click_menu_action(
        lambda: _click(win.btn_blf_more),
        lambda menu: win._act_blf_more_clear if menu is win.btn_blf_more.menu() else None,
    )
    assert not win.entries
    _assert_filter(win, 1, set(), 1)
    assert win.signal_proxy.rowCount() == 0
    _click(preview[2])
    _assert_filter(win, 2, {NO_FRAMES}, 1)


def test_selected_filter_updates_with_loaded_canvas_legend_and_tabs(win):
    preview, _ = _groups(win)
    panel = win.selected_panel
    workspace = win.preview_workspace
    _click(panel.btn_clear)
    _toggle_signal(win, SPD)
    _toggle_signal(win, TEMP)
    _click(preview[2])
    _assert_filter(win, 2, {SPD, TEMP}, 2)
    _click(workspace.btn_start_preview)
    _wait_for(lambda: win.plot_worker is None and workspace.has_data(), "preview did not load", timeout=15)
    assert workspace.visible_keys() == {SPD, TEMP}
    assert set(panel.keys()) == {SPD, TEMP}

    pos = _legend_hit(panel, SPD, _SelectedSignalDelegate.check_rect)
    QTest.mouseClick(panel.list.viewport(), LEFT, pos=pos)
    QApplication.processEvents()
    assert workspace.visible_keys() == {TEMP}
    assert set(panel.keys()) == {SPD, TEMP}
    _assert_filter(win, 2, {SPD, TEMP}, 2)

    _toggle_signal(win, TEMP)
    assert TEMP not in workspace.visible_keys() and panel.keys() == [SPD]
    _assert_filter(win, 2, {SPD}, 1)
    _click(preview[0])
    _assert_filter(win, 0, ALL, 1)
    _toggle_signal(win, TEMP)
    assert workspace.visible_keys() == {TEMP}
    _click(preview[2])
    _assert_filter(win, 2, {SPD, TEMP}, 2)

    tabs = workspace.tab_strip
    _click(tabs.btn_new_tab)
    assert tabs.tab_bar.currentIndex() == 1
    _assert_filter(win, 2, set(), 0)
    QTest.mouseClick(tabs.tab_bar, LEFT, pos=tabs.tab_bar.tabRect(0).center())
    QApplication.processEvents()
    assert tabs.tab_bar.currentIndex() == 0
    _assert_filter(win, 2, {SPD, TEMP}, 2)

    pos = _legend_hit(panel, TEMP, _SelectedSignalDelegate.remove_rect)
    QTest.mouseClick(panel.list.viewport(), LEFT, pos=pos)
    QApplication.processEvents()
    assert TEMP not in workspace.visible_keys() and panel.keys() == [SPD]
    _assert_filter(win, 2, {SPD}, 1)
    _click(panel.btn_clear)
    _assert_filter(win, 2, set(), 0)
    assert not workspace.visible_keys() and not panel.keys()
    _click(preview[0])
    _assert_filter(win, 0, ALL, 0)
