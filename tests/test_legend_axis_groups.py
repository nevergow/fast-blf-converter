#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图例共轴分组（父节点 + 子项）交互与工程恢复回归测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gui import theme_tokens
from gui.plot_selected_list import (
    _SEL_GROUP_COLLAPSED_ROLE,
    _SEL_GROUP_COUNT_ROLE,
    _SEL_GROUP_HEADER_ROLE,
    _SEL_GROUP_ROLE,
    _SEL_KEY_ROLE,
    _SEL_VIS_ROLE,
)
from gui.plot_selected_panel import SelectedSignalsPanel


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture
def qapp():
    return _app()


def _item(key: str, group: str = "", color: str = "#4C78A8", visible: bool = True) -> dict:
    return {
        "key": key,
        "signal": key.rsplit("/", 1)[-1],
        "unit": "V",
        "color": color,
        "visible": visible,
        "line_style": "line",
        "group_name": group,
        "group_color": "#E15759" if group else "",
    }


def _panel(monkeypatch, tmp_path) -> SelectedSignalsPanel:
    _app()
    monkeypatch.setattr(theme_tokens, "_prefs_path", lambda: tmp_path / "ui_prefs.v1")
    panel = SelectedSignalsPanel()
    panel.resize(340, 420)
    panel.show()
    _app().processEvents()
    return panel


def _rows(panel: SelectedSignalsPanel) -> list[tuple[str, str, str]]:
    """返回 [(kind, key_or_header, group), ...] 的视觉顺序。"""
    out: list[tuple[str, str, str]] = []
    lst = panel.list
    for i in range(lst.count()):
        it = lst.item(i)
        header = str(it.data(_SEL_GROUP_HEADER_ROLE) or "")
        if header:
            out.append(("header", header, ""))
        else:
            out.append(("signal", str(it.data(_SEL_KEY_ROLE) or ""), str(it.data(_SEL_GROUP_ROLE) or "")))
    return out


def test_legend_groups_render_as_parent_child_hierarchy(monkeypatch, tmp_path):
    panel = _panel(monkeypatch, tmp_path)
    items = [
        _item("k/v1", "电压共轴组"),
        _item("k/v2", "电压共轴组"),
        _item("k/v3", "电压共轴组"),
        _item("k/t1"),
        _item("k/t2"),
        _item("k/solo", "孤组"),
        _item("k/pack"),
    ]
    # 共轴组外的信号（即使是组里唯一成员）不应生成分组栏；t1/t2 也仅 1 成员，同样不生成
    panel.set_items(items, session_active=True)
    rows = _rows(panel)

    assert rows[0] == ("header", "电压共轴组", "")
    assert rows[1:4] == [
        ("signal", "k/v1", "电压共轴组"),
        ("signal", "k/v2", "电压共轴组"),
        ("signal", "k/v3", "电压共轴组"),
    ]
    # 仅 1 个成员的“孤组”不算真实共轴组：不生成分组栏、成员不保留组标记
    assert ("header", "孤组", "") not in rows
    solo_row = next(r for r in rows if r[1] == "k/solo")
    assert solo_row == ("signal", "k/solo", "")
    # 未分组信号保持独立平铺
    assert ("signal", "k/pack", "") in rows
    assert ("signal", "k/t1", "") in rows
    assert panel._order == [it["key"] for it in items]

    header = panel.list.item(0)
    assert int(header.data(_SEL_GROUP_COUNT_ROLE)) == 3
    assert header.data(_SEL_GROUP_HEADER_ROLE) == "电压共轴组"
    # 成员行只保留信号名，不再重复 [组名] 前缀
    from gui.plot_selected_list import _SEL_NAME_ROLE
    assert header.data(_SEL_NAME_ROLE) in (None, "")
    assert str(panel._items_by_key["k/v1"].data(_SEL_NAME_ROLE)) == "v1"


def test_legend_group_collapse_only_hides_rows_and_keeps_signal_state(monkeypatch, tmp_path):
    panel = _panel(monkeypatch, tmp_path)
    panel.set_items(
        [
            _item("k/v1", "电压共轴组", visible=True),
            _item("k/v2", "电压共轴组", visible=False),
            _item("k/pack", visible=True),
        ],
        session_active=True,
    )
    vis_events: list[tuple[str, bool]] = []
    panel.visibility_toggled.connect(lambda k, v: vis_events.append((k, v)))
    order_events: list[list[str]] = []
    panel.order_changed.connect(order_events.append)
    header = panel.list.item(0)

    panel.list.toggle_group(header)
    _app().processEvents()
    assert bool(header.data(_SEL_GROUP_COLLAPSED_ROLE)) is True
    assert panel._items_by_key["k/v1"].isHidden() is True
    assert panel._items_by_key["k/v2"].isHidden() is True
    assert panel._items_by_key["k/pack"].isHidden() is False
    # 折叠只影响图例展示：显隐数据、可见性信号、顺序都不得变化
    assert bool(panel._items_by_key["k/v1"].data(_SEL_VIS_ROLE)) is True
    assert bool(panel._items_by_key["k/v2"].data(_SEL_VIS_ROLE)) is False
    assert vis_events == []
    assert order_events == []
    assert panel._order == ["k/v1", "k/v2", "k/pack"]
    assert "电压共轴组" in panel.collapsed_groups()

    # 重建（例如另一处刷新图例）后折叠态保留
    panel.set_items(
        [_item("k/v1", "电压共轴组"), _item("k/v2", "电压共轴组"), _item("k/pack")],
        session_active=True,
    )
    _app().processEvents()
    header2 = panel.list.item(0)
    assert bool(header2.data(_SEL_GROUP_COLLAPSED_ROLE)) is True
    assert panel._items_by_key["k/v1"].isHidden() is True

    panel.list.toggle_group(header2)
    _app().processEvents()
    assert panel._items_by_key["k/v1"].isHidden() is False
    assert "电压共轴组" not in panel.collapsed_groups()


def test_legend_group_hierarchy_updates_without_empty_or_duplicate_groups(monkeypatch, tmp_path):
    panel = _panel(monkeypatch, tmp_path)
    panel.set_items(
        [
            _item("k/v1", "电压共轴组"),
            _item("k/v2", "电压共轴组"),
            _item("k/v3", "电压共轴组"),
            _item("k/pack"),
        ],
        session_active=True,
    )
    assert [r for r in _rows(panel) if r[0] == "header"] == [("header", "电压共轴组", "")]

    # 移出一个成员：组仍在（2 成员），计数更新
    panel.set_items(
        [
            _item("k/v1", "电压共轴组"),
            _item("k/v3", "电压共轴组"),
            _item("k/pack"),
        ],
        session_active=True,
    )
    rows = _rows(panel)
    assert rows[0] == ("header", "电压共轴组", "")
    assert int(panel.list.item(0).data(_SEL_GROUP_COUNT_ROLE)) == 2
    assert rows.count(("signal", "k/v2", "电压共轴组")) == 0
    assert [r for r in rows if r[1] == "k/v3"] == [("signal", "k/v3", "电压共轴组")]

    # 再移出一个：只剩 1 成员 → 组自动消失，不留下空组
    panel.set_items([_item("k/v3", "电压共轴组"), _item("k/pack")], session_active=True)
    rows = _rows(panel)
    assert all(r[0] != "header" for r in rows)
    assert ("signal", "k/v3", "") in rows
    assert panel.collapsed_groups() == set()

    # 解除共轴：所有成员回到未分组平铺
    panel.set_items(
        [_item("k/v1", "电压共轴组"), _item("k/v2", "电压共轴组"), _item("k/pack")],
        session_active=True,
    )
    panel.set_items([_item("k/v1"), _item("k/v2"), _item("k/pack")], session_active=True)
    rows = _rows(panel)
    assert all(r[0] != "header" for r in rows)
    assert [r[1] for r in rows] == ["k/v1", "k/v2", "k/pack"]


def test_legend_group_header_context_menu_emits_group_actions(monkeypatch, tmp_path):
    panel = _panel(monkeypatch, tmp_path)
    panel.set_items(
        [
            _item("k/v1", "电压共轴组"),
            _item("k/v2", "电压共轴组"),
            _item("k/pack"),
        ],
        session_active=True,
    )
    renamed: list[str] = []
    ungrouped: list[list[str]] = []
    panel.group_rename_requested.connect(renamed.append)
    panel.group_ungroup_requested.connect(ungrouped.append)
    header = panel.list.item(0)
    pos = panel.list.visualItemRect(header).center()

    def _choose(menu, *_args, **_kwargs):
        for act in menu.actions():
            if "重命名" in act.text():
                return act
        return None

    import gui.plot_selected_panel as panel_mod

    class _FakeMenu:
        """最小 QMenu 替身：记录 actions()，exec() 返回预置动作。"""

        pick_text: str = ""
        created: list["_FakeMenu"] = []

        def __init__(self, *_args, **_kwargs):
            self._actions: list = []
            _FakeMenu.created.append(self)

        def addAction(self, *args):
            from PySide6.QtGui import QAction
            act = QAction(args[1] if len(args) > 1 else "", None)
            self._actions.append(act)
            return act

        def addSeparator(self):
            return None

        def actions(self):
            return list(self._actions)

        def setParent(self, *_args):
            return None

        def deleteLater(self):
            return None

        def exec(self, *_args, **_kwargs):
            for act in self._actions:
                if _FakeMenu.pick_text in act.text():
                    return act
            return None

    monkeypatch.setattr(panel_mod, "QMenu", _FakeMenu)

    _FakeMenu.pick_text = "重命名"
    panel._on_context_menu(pos)
    assert renamed == ["电压共轴组"]

    _FakeMenu.pick_text = "解除共轴"
    panel._on_context_menu(pos)
    assert ungrouped == [["k/v1", "k/v2"]]

    _FakeMenu.pick_text = "折叠"
    panel._on_context_menu(pos)
    assert panel._items_by_key["k/v1"].isHidden() is True
    assert bool(header.data(_SEL_GROUP_COLLAPSED_ROLE)) is True


def test_plot_settings_roundtrip_keeps_axis_groups_and_legend(monkeypatch, qapp):
    """工程保存/恢复用的 plot_settings 往返不得丢失共轴组与图例层级。"""
    from gui import plot_view

    ws = plot_view.PreviewWorkspace(time_format="relative_s")
    try:
        ws.resize(900, 600)
        ws.set_static_data({
            "t_min": 0.0, "t_max": 5.0, "t_min_str": "0.000", "t_max_str": "5.000",
            "series": [
                {"channel": 1, "message": "M", "signal": "A", "unit": "V",
                 "t": [0.0, 5.0], "min": [1.0, 2.0], "max": [1.0, 2.0], "mean": [1.0, 2.0]},
                {"channel": 1, "message": "M", "signal": "B", "unit": "V",
                 "t": [0.0, 5.0], "min": [2.0, 3.0], "max": [2.0, 3.0], "mean": [2.0, 3.0]},
                {"channel": 1, "message": "M", "signal": "C", "unit": "A",
                 "t": [0.0, 5.0], "min": [3.0, 4.0], "max": [3.0, 4.0], "mean": [3.0, 4.0]},
            ],
        }, time_format="relative_s")
        ws.show()
        qapp.processEvents()
        keys = list(ws.canvas.keys())
        assert len(keys) == 3
        ws.create_axis_group("电压组", keys[:2])
        qapp.processEvents()
        settings = ws.plot_settings()
        assert settings.get("axis_groups")
        ws.remove_from_axis_groups(keys[:2])
        assert not ws.canvas.axis_groups()
        ws.apply_plot_settings(settings)
        qapp.processEvents()
        assert [list(v) for v in ws.canvas.axis_groups().values()] == [keys[:2]]
    finally:
        ws.close()


from tests.test_export_formula import app as app  # noqa: E402,F401


def test_axis_group_legend_end_to_end_save_restore(app, tmp_path):  # noqa: F811
    """真实 MainWindow：导入 CSV → 勾选 2 路 → 建共轴组 → 图例层级 → 折叠 → 保存/重开恢复。"""
    from tests.test_export_formula import _window

    csv_path = tmp_path / "legend_group.csv"
    rows = ["Time(s),VoltageMax,VoltageMin,PackCurrent"]
    for i in range(40):
        t = i * 0.25
        rows.append(f"{t:.2f},{10 + i * 0.1:.2f},{9 + i * 0.1:.2f},{50 + i * 0.2:.2f}")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    with _window(app, with_dbc=False) as win:
        assert win._handle_external_files_drop([str(csv_path)]) is True
        app.processEvents()
        keys = {}
        for k in list(win._sig_item_by_key or {}):
            for name in ("VoltageMax", "VoltageMin", "PackCurrent"):
                if k.endswith("/" + name):
                    keys[name] = k
        assert len(keys) == 3, list(win._sig_item_by_key or {})[:10]
        for name in ("VoltageMax", "VoltageMin"):
            item = win._find_signal_item(keys[name])
            assert item is not None
            item.setCheckState(Qt.CheckState.Checked)
            app.processEvents()
        app.processEvents()
        ws = win.preview_workspace
        if not ws.has_data():
            win._sync_preview_after_batch_check()
            app.processEvents()
        assert ws.has_data(), "勾选后应有预览会话"
        assert keys["VoltageMax"] in ws.canvas.keys()
        gname = ws.create_axis_group("电压共轴组", [keys["VoltageMax"], keys["VoltageMin"]])
        assert gname == "电压共轴组"
        app.processEvents()
        rows_now = _rows(win.selected_panel)
        assert ("header", "电压共轴组", "") in rows_now, rows_now
        idx = rows_now.index(("header", "电压共轴组", ""))
        assert rows_now[idx + 1:idx + 3] == [
            ("signal", keys["VoltageMax"], "电压共轴组"),
            ("signal", keys["VoltageMin"], "电压共轴组"),
        ], rows_now
        # 折叠只影响图例
        header = win.selected_panel.list.item(idx)
        win.selected_panel.list.toggle_group(header)
        app.processEvents()
        assert win.selected_panel._items_by_key[keys["VoltageMax"]].isHidden() is True
        assert set(ws.visible_keys()) >= {keys["VoltageMax"], keys["VoltageMin"]}

        fbc = tmp_path / "legend_group.fbc"
        assert win.save_fbc_project(str(fbc)) is not None
        # 清空后重开，共轴关系与图例层级应恢复
        win.external_sources.clear(session=win._active_plot_session())
        win._refresh_external_view()
        app.processEvents()
        opened = win.open_fbc_project(str(fbc))
        assert opened is not None
        app.processEvents()
        ws2 = win.preview_workspace
        for _ in range(50):
            if ws2.has_data() and keys["VoltageMax"] in ws2.canvas.keys():
                break
            app.processEvents()
        gmap = ws2.group_map_for_legend()
        assert gmap.get(keys["VoltageMax"], ("", ""))[0] == "电压共轴组", gmap
        rows_after = _rows(win.selected_panel)
        assert ("header", "电压共轴组", "") in rows_after, rows_after
