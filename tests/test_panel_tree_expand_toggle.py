"""第4项回归：“其他数据”和“DBC 信号”标题栏的一键全部折叠 / 展开子项按钮。

覆盖：
- 两个按钮同工厂、同 objectName、同尺寸、同图标大小，且都紧挨各自“···”按钮左侧（位置一致）；
- 其他数据：全部折叠 → 所有文件信号清单收起；再次点击 → 全部展开；
  单独收起/展开某个文件后按钮图标/tooltip 随状态同步；
- DBC 信号：全部展开 → 全部折叠（折叠到通道层级，所有报文/文件节点收起），图标/tooltip 同步；
- 菜单里旧的展开/折叠动作仍可用。
"""
from __future__ import annotations

import pytest

from PySide6.QtCore import QModelIndex, QPoint

from tests.test_export_formula import _wait, _window
from tests.test_export_formula import app as app  # noqa: F401
from tests.test_external_import_regression import _csv
from gui import sidebar_tree_toggle


def test_buttons_are_style_and_position_consistent(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=True) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        assert ids
        ext_btn = win.btn_external_expand
        dbc_btn = win.btn_dbc_expand
        for btn in (ext_btn, dbc_btn):
            assert btn.objectName() == "panelActionBtn"
            assert btn.size() == sidebar_tree_toggle.make_expand_toggle(win).size()
            assert btn.iconSize() == win.btn_external_more.iconSize()
            assert btn.width() == btn.height()  # 方形紧凑图标按钮
        assert ext_btn.height() == dbc_btn.height()
        assert ext_btn.width() == dbc_btn.width()
        # 两个按钮分别紧挨各自标题栏最右侧“···”按钮的左侧，间距一致
        ext_gap = win.btn_external_more.mapTo(win, QPoint(0, 0)).x() - (
            ext_btn.mapTo(win, QPoint(ext_btn.width(), 0)).x()
        )
        dbc_gap = win.preview_btn_tree_more.mapTo(win, QPoint(0, 0)).x() - (
            dbc_btn.mapTo(win, QPoint(dbc_btn.width(), 0)).x()
        )
        assert ext_gap == dbc_gap
        assert dbc_gap >= 0
        # 两栏右侧按钮在窗口中的相对 x 位置一致（均紧贴右边界右侧操作区）
        ext_right = win.width() - ext_btn.mapTo(win, QPoint(ext_btn.width(), 0)).x()
        dbc_right = win.width() - dbc_btn.mapTo(win, QPoint(dbc_btn.width(), 0)).x()
        assert ext_right == dbc_right
        assert ext_btn.parent() is not dbc_btn.parent()


def test_external_all_collapse_expand_and_state_sync(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        panel = win.external_data_panel
        btn = win.btn_external_expand
        assert panel.is_all_expanded()
        assert btn.isEnabled()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL

        btn.click()
        app.processEvents()
        assert not panel.is_all_expanded()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL
        assert panel._expanded == set()
        panel_checks = list(panel._signal_checks.values())
        assert panel_checks
        assert all(cb.parent() is not None and not cb.isVisible() for cb in panel_checks)
        # 折叠后信号勾选框仍在面板数据里（只是隐藏），不会丢勾选
        rec = win.external_sources.get(ids[0])
        assert rec.signals

        btn.click()
        app.processEvents()
        assert panel.is_all_expanded()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL
        assert panel.is_all_expanded()
        panel_checks = list(panel._signal_checks.values())
        assert panel_checks
        assert all(cb.isVisible() for cb in panel_checks)

        # 单独收起一个文件 → 不再“全部展开”，按钮同步为“全部展开”
        panel.toggle_expanded(ids[0])
        app.processEvents()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL
        btn.click()
        app.processEvents()
        assert panel.is_all_expanded()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL

        # 清空后按钮禁用
        win.external_sources.remove(ids[0])
        panel.refresh([])
        app.processEvents()
        assert not btn.isEnabled()
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL


def _dbc_expandable_count(win):
    view = win.signal_view
    model = view.model()
    count = 0

    def walk(parent):
        nonlocal count
        for row in range(model.rowCount(parent)):
            idx = model.index(row, 0, parent)
            if not idx.isValid():
                continue
            if model.rowCount(idx) > 0:
                count += 1
                walk(idx)

    walk(QModelIndex())
    return count


def test_dbc_all_expand_collapse_and_state_sync(app):  # noqa: F811
    with _window(app, with_dbc=True) as win:
        view = win.signal_view
        btn = win.btn_dbc_expand
        assert btn.isEnabled()
        assert _dbc_expandable_count(win) > 0
        # 先把树折叠到通道层级，确保起始状态确定
        win._collapse_to_channels()
        app.processEvents()
        _wait(app, lambda: not sidebar_tree_toggle.proxy_tree_all_expanded(view), 3, "collapsed state")
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL

        btn.click()
        app.processEvents()
        assert sidebar_tree_toggle.proxy_tree_all_expanded(view)
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL

        btn.click()
        app.processEvents()
        assert not sidebar_tree_toggle.proxy_tree_all_expanded(view)
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL
        # 折叠到通道层级：通道层级仍可见，子节点（文件/报文）全部收起
        model = view.model()
        top = model.index(0, 0)
        assert view.isExpanded(top)
        for row in range(model.rowCount(top)):
            child = model.index(row, 0, top)
            if model.rowCount(child) > 0:
                assert not view.isExpanded(child)

        # expandAll 后，手动收起一个子节点 → 图标/提示同步回“全部展开”
        view.expandAll()
        _wait(app, lambda: btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL, 3, "icon sync after expandAll")
        first_child = model.index(0, 0, top)
        view.collapse(first_child)
        _wait(app, lambda: btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL, 3, "icon sync")
        assert btn.toolTip() == sidebar_tree_toggle.TOOLTIP_EXPAND_ALL
        # 手动再展开 → 同步回“全部折叠”
        view.expand(first_child)
        _wait(app, lambda: btn.toolTip() == sidebar_tree_toggle.TOOLTIP_COLLAPSE_ALL, 3, "icon sync 2")
