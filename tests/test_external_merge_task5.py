"""第5项回归：其他数据手动多文件按时间拼接、断档、拆分、持久化。

合成 3 段 CSV：seg1 0..10s，seg2 9..19s（与 seg1 重叠 9.0/9.5/10.0 三点），
seg3 25..35s（与 seg2 之间存在 6.0s 的明显断档）；seg3 多一列 Pressure 用于验证并集/NaN。
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QFrame

from gui import external_data_panel, external_merge, external_signal_tree
from tests.test_export_formula import _window
from tests.test_export_formula import app as app  # noqa: F401


def _write_seg(path, start, end, idx, *, extra=False):
    header = ["Time(s)", "Speed (km/h)", "Temp (C)"]
    if extra:
        header.append("Pressure (kPa)")
    lines = [",".join(header)]
    steps = int(round((end - start) / 0.5))
    for i in range(steps + 1):
        t = round(start + i * 0.5, 3)
        row = [f"{t:.3f}", f"{t + 1000.0 * idx:.3f}", f"{20.0 + t + 100.0 * idx:.3f}"]
        if extra:
            row.append(f"{100.0 + t:.3f}")
        lines.append(",".join(row))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_files(tmp_path):
    return [
        _write_seg(tmp_path / "seg1.csv", 0.0, 10.0, 0),
        _write_seg(tmp_path / "seg2.csv", 9.0, 19.0, 1),
        _write_seg(tmp_path / "seg3.csv", 25.0, 35.0, 2, extra=True),
    ]


class _FakeAction:
    def __init__(self, text: str) -> None:
        self._text = text

    def text(self) -> str:
        return self._text


class _FakeMenu:
    """最小 QMenu 替身：exec 时选择「按时间合并」项（右键多选入口）。"""

    def __init__(self, parent=None) -> None:
        self._actions: list[_FakeAction] = []

    def addAction(self, text: str) -> _FakeAction:
        act = _FakeAction(text)
        self._actions.append(act)
        return act

    def addSeparator(self):
        return None

    def addMenu(self, text: str):
        sub = _FakeMenu()
        self._actions.append(sub)
        return sub

    def exec(self, *args, **kwargs):
        for act in self._actions:
            if act.text().startswith("按时间合并"):
                return act
        return None


def _view_by_key(sess, key: str):
    info = sess.info()
    view = sess.view(float(info["t_min"]), float(info["t_max"]), 200000)
    for item in view.get("series") or []:
        if item.get("key") == key:
            return view, item
    return view, None


def test_merge_split_policy_gap_and_persist(app, tmp_path):  # noqa: F811
    files = _make_files(tmp_path)
    with _window(app, with_dbc=False) as win:
        # 拖入 3 个 CSV：保持 3 条独立，不自动合并
        assert win._handle_external_files_drop([str(p) for p in files]) is True
        app.processEvents()
        recs = win.external_sources.list_sources()
        assert len(recs) == 3
        assert all(not r.is_merged and r.status == "ready" for r in recs), [r.error_message for r in recs]
        by_name = {r.path.rsplit("/", 1)[-1]: r for r in recs}
        id1, id2, id3 = (by_name[f"seg{i}.csv"].source_id for i in (1, 2, 3))
        ids = [id1, id2, id3]
        for i in range(3):
            assert by_name[f"seg{i + 1}.csv"].merged_from == []

        # 确认框：默认按各段时间起点排序；可调整顺序；显示重叠/断档预估
        dlg = external_merge.ExternalMergeDialog(None, [recs[2], recs[0], recs[1]], en=False)
        try:
            assert dlg.ordered_ids() == ids
            assert "重叠" in dlg.summary_label.text() and "断档" in dlg.summary_label.text()
            dlg.move_source(id3, -1)
            assert dlg.ordered_ids() == [id1, id3, id2]
            assert dlg.policy() == "prefer_later"  # 默认保留后一段
        finally:
            dlg.deleteLater()

        # 多选三张卡片后右键 → 按时间合并
        panel = win.external_data_panel
        for sid in ids:
            panel.select_source(sid, additive=True)
        assert panel.selected_source_ids() == ids
        card = None
        for c in panel.findChildren(QFrame, "externalSourceCard"):
            if c.property("extCardSid") == id1:
                card = c
                break
        assert card is not None
        orig_menu = external_data_panel.QMenu
        orig_dialog = external_merge.run_merge_dialog
        external_data_panel.QMenu = _FakeMenu  # type: ignore[assignment]
        external_merge.run_merge_dialog = lambda parent, records, **kw: {  # type: ignore[assignment]
            "source_ids": list(ids),
            "policy": "prefer_later",
            "gap_threshold_s": 1.0,
        }
        try:
            panel._show_context_menu(card, win.external_sources.get(id1), QPoint(1, 1))
            app.processEvents()
        finally:
            external_data_panel.QMenu = orig_menu
            external_merge.run_merge_dialog = orig_dialog

        recs = win.external_sources.list_sources()
        assert len(recs) == 1, "合并后应只剩 1 个主条目"
        rec = recs[0]
        assert rec.is_merged and rec.status == "ready", rec.error_message
        assert str(rec.display_name).endswith("(+2段)")
        assert [m["source_id"] for m in rec.merged_from] == ids
        assert rec.merge_policy == "prefer_later"
        assert rec.gaps
        sig_keys = [s["key"] for s in rec.signals]
        assert len(sig_keys) == 3, sig_keys  # 列名并集：Speed / Temp / Pressure（Time 是时间轴）
        speed_key = next(s["key"] for s in rec.signals if "speed" in str(s["name"]).lower())
        assert any("pressure" in str(s["name"]).lower() for s in rec.signals)

        sess = win._active_plot_session()
        assert sess is not None
        info = sess.info()
        info_keys = {s["key"] for s in (info.get("signals") or [])}
        assert set(sig_keys) <= info_keys
        view, item = _view_by_key(sess, speed_key)
        times = [float(t) for t in view["t"]]
        assert len(times) == 60, len(times)
        assert all(a < b for a, b in zip(times, times[1:])), "时间轴必须严格单调、无重复"
        assert item is not None, "合并后信号应仍可出图"
        if item is None:
            # 若合并后新键未自动勾选，则通过树勾选让它可见
            it = win._find_signal_item(speed_key)
            assert it is not None
            from PySide6.QtCore import Qt
            it.setCheckState(Qt.CheckState.Checked)
            app.processEvents()
            view, item = _view_by_key(sess, speed_key)
            times = [float(t) for t in view["t"]]
        assert item is not None
        assert len(item.get("gaps") or []) == 1
        g0, g1 = item["gaps"][0]
        assert g0 == pytest.approx(19.0, abs=0.05) and g1 == pytest.approx(25.0, abs=0.05)
        # 重叠时间点采用“保留后一段”策略：t=9.0 的值来自 seg2（+1000）
        # view 是分桶抽样（时间点为桶中心），这里用 9.0 附近的窄窗口单独取精确值
        narrow = sess.view_keys(8.99, 9.01, 2000, [speed_key])
        near = min(range(len(narrow["t"])), key=lambda i: abs(narrow["t"][i] - 9.0))
        assert abs(narrow["t"][near] - 9.0) < 1e-3, narrow["t"][near]
        assert narrow["series"][0]["mean"][near] == pytest.approx(1009.0, abs=1e-2), narrow["series"][0]["mean"][near]
        # 画布几何在断档处断开（不跨缺口拉直线）
        canvas = win.preview_workspace.canvas
        assert win.preview_workspace.visible_keys()
        win.preview_workspace.set_signal_visible(speed_key, True)
        app.processEvents()
        canvas.resize(900, 420)
        canvas.reset_view()  # 初始窗口只显示最前 2 秒；断档在 19–25s，需看全段
        app.processEvents()
        entry = canvas._ensure_geometry(speed_key)
        if entry is not None and entry.get("style") == "line":
            subpaths = entry["path"].toSubpathPolygons()
            assert len(subpaths) >= 2, "断档两侧应分成多个子路径，不跨缺口拉直线"

        # 拆分回 3 个独立文件
        new_ids = win.split_external_source(rec.source_id)
        app.processEvents()
        recs = win.external_sources.list_sources()
        assert len(recs) == 3
        assert all(not r.is_merged and r.status == "ready" for r in recs), [r.error_message for r in recs]
        assert len(new_ids) == 3
        assert {r.source_id for r in recs} == set(ids)
        app.processEvents()

        # 再次合并（改用 prefer_earlier 验证策略可选）→ 拆分 → 再合并（默认）后持久化
        assert win.merge_external_sources(ids, policy="prefer_earlier", gap_threshold_s=1.0) is True
        rec = win.external_sources.get(id1)
        sess = win._active_plot_session()
        view, item = _view_by_key(sess, speed_key)
        if item is None:
            from PySide6.QtCore import Qt
            it = win._find_signal_item(speed_key)
            assert it is not None
            it.setCheckState(Qt.CheckState.Checked)
            app.processEvents()
            view, item = _view_by_key(sess, speed_key)
        assert item is not None
        narrow = sess.view_keys(8.99, 9.01, 2000, [speed_key])
        near = min(range(len(narrow["t"])), key=lambda i: abs(narrow["t"][i] - 9.0))
        assert narrow["series"][0]["mean"][near] == pytest.approx(9.0, abs=1e-2), "prefer_earlier 应保留前一段"
        assert win.split_external_source(rec.source_id)
        app.processEvents()
        assert len(win.external_sources.list_sources()) == 3
        assert win.merge_external_sources(ids, policy="prefer_later", gap_threshold_s=1.0) is True
        app.processEvents()
        rec = win.external_sources.get(id1)
        assert rec is not None and rec.is_merged

        fbc_path = tmp_path / "merged_session.fbc"
        saved = win.save_fbc_project(str(fbc_path))
        assert saved is not None and fbc_path.is_file()

        # 清空后重开 .fbc：合并组、分段顺序与断档完整还原
        win.external_sources.clear()
        win._refresh_external_view()
        app.processEvents()
        assert len(win.external_sources.list_sources()) == 0
        opened = win.open_fbc_project(str(fbc_path))
        app.processEvents()
        assert opened is not None
        recs = win.external_sources.list_sources()
        assert len(recs) == 1
        rec = recs[0]
        assert rec.is_merged and rec.status == "ready", rec.error_message
        assert [m["source_id"] for m in rec.merged_from] == ids
        assert str(rec.display_name).endswith("(+2段)")
        assert rec.gaps and rec.segments_info
        assert rec.merge_policy == "prefer_later"
        # 信号树与卡片仍可见
        from gui.signal_tree import CH_ROLE
        group = None
        model = win.signal_model
        for row in range(model.rowCount()):
            it = model.item(row)
            if it is not None and it.data(CH_ROLE) == external_signal_tree.EXTERNAL_GROUP_CHANNEL:
                group = it
                break
        assert group is not None
        # 重开后的 session 仍含合并信号；断档仍在
        sess = win._active_plot_session()
        assert sess is not None
        view, item = _view_by_key(sess, speed_key)
        if item is None:
            from PySide6.QtCore import Qt
            it = win._find_signal_item(speed_key)
            if it is not None:
                it.setCheckState(Qt.CheckState.Checked)
                app.processEvents()
                view, item = _view_by_key(sess, speed_key)
        assert item is not None
        assert len(item.get("gaps") or []) == 1
        times = [float(t) for t in view["t"]]
        assert len(times) == 60 and all(a < b for a, b in zip(times, times[1:]))

        # 移除单段：3 段 → 2 段
        assert win.remove_merged_segment(rec.source_id, id3) is True
        app.processEvents()
        rec = win.external_sources.get(id1)
        assert rec is not None and rec.is_merged
        assert len(rec.merged_from) == 2
        assert str(rec.display_name).endswith("(+1段)")
        assert rec.status == "ready", rec.error_message
