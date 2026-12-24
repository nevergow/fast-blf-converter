"""第3项回归：其他数据（CSV/Excel）信号可见、可勾选，并与画布/已选栏联动。

覆盖：
- 导入后 “其他数据”顶层组出现在下方信号树（文件 → 信号级叶子）；
- 卡片内可展开信号勾选清单，勾选/取消与树、画布、已选信号实时同步；
- 再导入 BLF 并预览后，外部数据源仍为“已加载”、信号仍在画布可见；
- 零数值列配方给出明确提示，而不是静默留空。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

import fast_blf_core as core
from gui import external_data_panel, external_recipes, external_signal_tree
from gui.signal_tree import CH_ROLE, KEY_ROLE, NODE_MESSAGE, NODE_ROLE, NODE_SIGNAL
from tests.test_export_formula import _wait, _window
from tests.test_export_formula import app as app  # noqa: F401
from tests.test_external_import_regression import _csv, _make_blf_session


def _external_group(win):
    model = win.signal_model
    for row in range(model.rowCount()):
        item = model.item(row)
        if item is not None and item.data(CH_ROLE) == external_signal_tree.EXTERNAL_GROUP_CHANNEL:
            return item
    return None


def test_csv_signals_registered_in_tree_and_panel(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        rec = win.external_sources.get(ids[0])
        assert rec.status == "ready", rec.error_message
        keys = [s["key"] for s in rec.signals]
        assert len(keys) == 2

        group = _external_group(win)
        assert group is not None, "其他数据顶层组应出现在信号树"
        assert group.rowCount() == 1
        file_item = group.child(0)
        assert file_item.data(NODE_ROLE) == NODE_MESSAGE
        leaves = [file_item.child(i) for i in range(file_item.rowCount())]
        assert [leaf.data(NODE_ROLE) for leaf in leaves] == [NODE_SIGNAL, NODE_SIGNAL]
        assert [leaf.data(KEY_ROLE) for leaf in leaves] == keys
        # 新默认：首次导入不全选任何数值列，也不自动绘制波形。
        assert all(leaf.checkState() == Qt.CheckState.Unchecked for leaf in leaves)
        assert not (set(keys) & set(win._checked_keys_cache or set()))
        assert not (set(keys) & set(win._selected_order))

        panel = win.external_data_panel
        assert set(panel._signal_checks) == set(keys)
        assert all(not cb.isChecked() for cb in panel._signal_checks.values())
        assert panel.is_all_expanded()
        assert win.preview_workspace.has_data()
        assert not (set(keys) & set(win.preview_workspace.canvas.keys()))
        assert not (set(keys) & set(win.preview_workspace.visible_keys()))

        # 用户主动勾选后才进入画布 / 图例 / 实时读数
        leaves[0].setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert keys[0] in win.preview_workspace.canvas.keys()
        assert keys[0] in win.preview_workspace.visible_keys()
        assert panel._signal_checks[keys[0]].isChecked()
        assert keys[0] in (win._checked_keys_cache or set())
        assert keys[0] in win._selected_order

        # 再勾选其余列 → 全部已选；后续搜索 / 公式目录断言与旧版一致
        leaves[1].setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert all(cb.isChecked() for cb in panel._signal_checks.values())
        assert set(keys) <= set(win._checked_keys_cache or set())
        assert set(keys) <= set(win._selected_order)

        # 参与公式计算的可选信号目录包含外部信号
        avail = {e["key"] for e in win._available_signals_for_computed()}
        assert set(keys) <= avail

        # 搜索过滤：按信号名可命中外部叶子
        win.search_edit.setText("Voltage")
        win._apply_search_filter()
        app.processEvents()
        proxy = win.signal_proxy
        text_hits = []
        stack = [proxy.index(0, 0)]
        while stack:
            idx = stack.pop()
            if not idx.isValid():
                continue
            src = proxy.mapToSource(idx)
            it = win.signal_model.itemFromIndex(src)
            if it is not None and it.text() == "Voltage [V]":
                text_hits.append(it)
            for r in range(proxy.rowCount(idx)):
                stack.append(proxy.index(r, 0, idx))
        assert text_hits, "搜索应能命中其他数据信号"
        win.search_edit.setText("")


def test_panel_checkbox_and_tree_checkbox_stay_in_sync(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        rec = win.external_sources.get(ids[0])
        k0, k1 = [s["key"] for s in rec.signals]
        panel = win.external_data_panel

        # 新默认不自动勾选：先由用户显式勾选两列再加入面板/树联动断言
        for key in (k0, k1):
            leaf = win._find_signal_item(key)
            assert leaf is not None
            leaf.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert set((k0, k1)) <= set(win.preview_workspace.visible_keys())
        assert all(cb.isChecked() for cb in panel._signal_checks.values())

        # 卡片内取消勾选 → 画布隐藏该曲线，信号树同步为未勾选
        panel._signal_checks[k0].setChecked(False)
        app.processEvents()
        assert k0 not in win.preview_workspace.visible_keys()
        assert k1 in win.preview_workspace.visible_keys()
        leaf = win._find_signal_item(k0)
        assert leaf is not None and leaf.checkState() == Qt.CheckState.Unchecked

        # 信号树重新勾选 → 画布重新显示，卡片复选框同步
        leaf.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert k0 in win.preview_workspace.visible_keys()
        assert panel._signal_checks[k0].isChecked()

        # 单个文件可折叠/展开自己的信号清单（仅显式隐藏，不影响其它）
        sid = rec.source_id
        panel.collapse_all()
        app.processEvents()
        assert all(not cb.isVisibleTo(panel) for cb in panel._signal_checks.values())
        assert not panel.is_all_expanded()
        panel.expand_all()
        app.processEvents()
        assert all(cb.isVisibleTo(panel) for cb in panel._signal_checks.values())
        assert panel.is_all_expanded()
        panel.toggle_expanded(sid)
        app.processEvents()
        assert all(not cb.isVisibleTo(panel) for cb in panel._signal_checks.values())


def test_external_signals_stay_visible_after_blf_preview(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    sess = _make_blf_session(tmp_path)
    sess.close()
    blf = tmp_path / "run.blf"
    dbc = tmp_path / "bms.dbc"
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        rec = win.external_sources.get(ids[0])
        keys = [s["key"] for s in rec.signals]

        # 新默认：导入后不自动勾选/绘制；显式勾选后才进入预览，再验证 BLF 重建会话后不丢失。
        for key in keys:
            leaf = win._find_signal_item(key)
            assert leaf is not None
            assert leaf.checkState() == Qt.CheckState.Unchecked
            leaf.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert set(keys) <= set(win.preview_workspace.visible_keys())

        assert win.add_blf_paths([str(blf)]) == 1
        win.apply_dbc_map({1: str(dbc)})
        win.start_parse_signals()

        def _parsed():
            ch = (win.channel_summary or {}).get("1") or {}
            names = {
                str(sig.get("name"))
                for msg in (ch.get("messages") or [])
                for sig in (msg.get("signals") or [])
            }
            return "BlfCurr" in names and win.scan_worker is None and win.dbc_worker is None

        _wait(app, _parsed, 15, "BLF/DBC parse")
        win.start_plot_preview()
        _wait(
            app,
            lambda: win.plot_worker is None
            and win._active_plot_session() is not None
            and any(str(k).startswith("ch1/") for k in win.preview_workspace.canvas.keys()),
            30,
            "preview session with BLF + external",
        )
        app.processEvents()
        assert rec.status == "ready", rec.error_message
        assert rec.signals
        canvas_keys = set(win.preview_workspace.canvas.keys())
        assert any(str(k).startswith("ch1/") for k in canvas_keys)
        assert set(keys) <= canvas_keys
        assert set(keys) <= set(win.preview_workspace.visible_keys())
        for key in keys:
            leaf = win._find_signal_item(key)
            assert leaf is not None and leaf.checkState() == Qt.CheckState.Checked
        assert all(panel_cb.isChecked() for panel_cb in win.external_data_panel._signal_checks.values())
        assert set(keys) <= set(win._selected_order)


def test_zero_selected_columns_shows_explicit_hint(app, tmp_path):  # noqa: F811
    csv = _csv(tmp_path)
    insp = core.inspect_external_table(str(csv), None, 5)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["columns"] = []
    with _window(app, with_dbc=False) as win:
        win._ensure_external_plot_session()
        rec = external_data_panel.ExternalSourceRecord(
            source_id="bench_zero", path=str(csv), recipe=recipe,
        )
        with pytest.raises(Exception):  # noqa: B017
            win.external_sources.add_or_update(rec, session=win._active_plot_session())
        assert rec.status == "error"
        assert not rec.signals
        win._refresh_external_view()
        app.processEvents()
        labels = [lb.text() for lb in win.external_data_panel.findChildren(QLabel)]
        assert any("当前配方未勾选任何数据列，右键改配方添加" in t for t in labels), labels
        group = _external_group(win)
        assert group is not None
        file_item = group.child(0)
        hint_rows = [
            file_item.child(i).text() for i in range(file_item.rowCount())
            if file_item.child(i).data(NODE_ROLE) == NODE_MESSAGE
        ]
        assert any("当前配方未勾选任何数据列" in t for t in hint_rows), hint_rows


def test_external_default_unchecked_group_batch_and_time_mapping(app, tmp_path):  # noqa: F811
    """问题4：外部表格默认不勾选/不绘制；组级全选/全不选仅动信号列，不动时间列映射。"""
    from gui.plot_selected_list import _SEL_KEY_ROLE

    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        rec = win.external_sources.get(ids[0])
        keys = [s["key"] for s in rec.signals]
        assert rec.recipe["time_config"]["col_index"] == 0
        assert [c["index"] for c in rec.recipe["columns"]] == [1, 2]
        assert not (set(keys) & set(win.preview_workspace.canvas.keys()))
        assert not (set(keys) & set(win.preview_workspace.visible_keys()))

        group = _external_group(win)
        assert group is not None
        assert group.checkState() == Qt.CheckState.Unchecked
        # 组级「全选」：只勾选数值列并绘制
        group.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        leaves = [win._find_signal_item(k) for k in keys]
        assert all(leaf.checkState() == Qt.CheckState.Checked for leaf in leaves)
        assert set(keys) <= set(win.preview_workspace.canvas.keys())
        assert set(keys) <= set(win.preview_workspace.visible_keys())
        assert set(keys) <= set(win._selected_order)
        lst = win.selected_panel.list
        legend_keys = {str(lst.item(i).data(_SEL_KEY_ROLE) or "") for i in range(lst.count())}
        assert set(keys) <= legend_keys
        # 时间列映射不受全选影响
        assert rec.recipe["time_config"]["col_index"] == 0
        assert [c["index"] for c in rec.recipe["columns"]] == [1, 2]

        # 取消其中一列 → 组变为部分勾选；只移除该列
        leaves[0].setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()
        assert group.checkState() == Qt.CheckState.PartiallyChecked
        assert keys[0] not in win.preview_workspace.canvas.keys()
        assert keys[1] in win.preview_workspace.canvas.keys()

        # 组级「全不选」：清空当前视图但保留会话缓存
        group.setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()
        assert all(leaf.checkState() == Qt.CheckState.Unchecked for leaf in leaves)
        assert set(keys).isdisjoint(set(win.preview_workspace.canvas.keys()))
        assert set(keys).isdisjoint(set(win.preview_workspace.visible_keys()))
        assert set(keys).isdisjoint(set(win._selected_order))
        assert set(keys).isdisjoint(set(win._checked_keys_cache or set()))
        lst = win.selected_panel.list
        legend_keys = {str(lst.item(i).data(_SEL_KEY_ROLE) or "") for i in range(lst.count())}
        assert set(keys).isdisjoint(legend_keys)


def test_external_selection_survives_fbc_save_and_reopen(app, tmp_path):  # noqa: F811
    """问题4：纯外部数据工程保存/重开后按已保存 key 精确恢复勾选与画布，而非默认全选。"""
    from gui.plot_selected_list import _SEL_KEY_ROLE

    csv = _csv(tmp_path)
    fbc = tmp_path / "external_only.fbc"
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv)], auto_recipe=True)
        app.processEvents()
        rec = win.external_sources.get(ids[0])
        keys = [s["key"] for s in rec.signals]
        # 仅主动勾选第一列（Voltage）
        leaf = win._find_signal_item(keys[0])
        leaf.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert win.preview_workspace.canvas.keys() == [keys[0]]
        assert set(win.preview_workspace.visible_keys()) == {keys[0]}
        saved = win.save_fbc_project(str(fbc))
        assert saved is not None and Path(saved).is_file()
        saved_order = list(win._selected_order)

    with _window(app, with_dbc=False) as win:
        loaded = win.open_fbc_project(str(fbc))
        assert loaded is not None
        app.processEvents()
        # 恢复完成：只恢复已保存的勾选，不把未保存勾选的第二列自动画出来
        assert win._selected_order == saved_order == [keys[0]]
        assert win.preview_workspace.canvas.keys() == [keys[0]]
        assert set(win.preview_workspace.visible_keys()) == {keys[0]}
        assert win._find_signal_item(keys[0]).checkState() == Qt.CheckState.Checked
        assert win._find_signal_item(keys[1]) is not None
        assert win._find_signal_item(keys[1]).checkState() == Qt.CheckState.Unchecked
        lst = win.selected_panel.list
        legend_keys = {str(lst.item(i).data(_SEL_KEY_ROLE) or "") for i in range(lst.count())}
        assert keys[0] in legend_keys and keys[1] not in legend_keys
        # 时间列映射仍保留
        rec2 = win.external_sources.list_sources()[0]
        assert rec2.recipe["time_config"]["col_index"] == 0


def test_external_same_name_signals_from_different_files_stay_distinct(app, tmp_path):  # noqa: F811
    """问题4：来源相同但文件不同的信号用不同 key 区分，且不挂在任何未绑定 DBC 的 CAN 通道下。"""
    d1 = tmp_path / "run_a"
    d2 = tmp_path / "run_b"
    d1.mkdir()
    d2.mkdir()
    csv1 = _csv(d1)
    csv2 = _csv(d2)
    with _window(app, with_dbc=False) as win:
        ids = win.import_external_data_paths([str(csv1), str(csv2)], auto_recipe=True)
        app.processEvents()
        assert len(ids) == 2
        all_keys = []
        for sid in ids:
            rec = win.external_sources.get(sid)
            all_keys.extend(s["key"] for s in rec.signals)
        assert len(all_keys) == len(set(all_keys)) == 4
        group = _external_group(win)
        assert group is not None
        assert group.rowCount() == 2  # 每个文件一个子节点，而非按同名信号合并
        file_items = [group.child(i) for i in range(2)]
        file_names = {ft.text() for ft in file_items}
        assert any("run_a" in name or "bench" in name for name in file_names)
        assert len(file_names) == 2
        for ft in file_items:
            assert ft.rowCount() == 2
            for i in range(2):
                leaf = ft.child(i)
                assert leaf.data(NODE_ROLE) == NODE_SIGNAL
                assert str(leaf.data(KEY_ROLE)).startswith("ext/")
        # 未绑定 DBC 的 CAN 通道不应出现，外部信号不挂在 ch 通道下
        assert _external_group(win) is group
        for k in all_keys:
            item = win._find_signal_item(k)
            parent = item.parent() if item is not None else None
            assert parent is not None and parent.parent() is group
        # 仅勾选其中一个文件的 Voltage，另一个同名信号不随之出现
        leaf = win._find_signal_item(all_keys[0])
        leaf.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert win.preview_workspace.canvas.keys() == [all_keys[0]]
