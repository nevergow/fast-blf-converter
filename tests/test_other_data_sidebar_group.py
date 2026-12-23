"""回归：左侧栏「其他数据」分组与 BLF / DBC 同级，且三组折叠均向上收起。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFrame

from gui import external_data_panel
from tests.test_export_formula import _window
from tests.test_export_formula import app as app  # noqa: F401


def _csv(tmp_path):
    p = tmp_path / "bench.csv"
    lines = ["Time(s),Voltage (V),Current (A)"]
    for i in range(20):
        lines.append(f"{i * 0.001:.3f},{4.0 + i * 0.01:.3f},{1.0 + i * 0.1:.3f}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_other_data_group_is_first_class_sidebar_section(app, tmp_path):  # noqa: F811
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False)
        app.processEvents()
        assert win.preview_sidebar_splitter.count() == 3
        assert win.preview_sidebar_splitter.widget(1) is win.external_side_panel
        assert win.external_side_panel.objectName() == "previewExternalPanel"
        assert win.btn_external_collapse.text() == "其他数据"
        assert win.btn_external_collapse.objectName() == win.btn_blf_collapse.objectName() == "sectionCollapseBtn"
        headers = [
            panel.findChild(QFrame, "sidebarSectionHeader")
            for panel in (win.blf_panel, win.external_side_panel, win.dbc_side_panel)
        ]
        assert all(h is not None for h in headers)
        assert all(h.height() == 34 and h.maximumHeight() == 34 for h in headers)
        assert win.lbl_external_side_badge.text() == "0"
        assert win.lbl_external_side_badge.objectName() == "panelSubtleBadge"
        assert win.btn_external_add.text() == "+ 添加"
        assert win.btn_external_add.objectName() == "blfPrimaryAddBtn"
        assert win.btn_external_more.objectName() == "panelActionBtn"
        assert win.lbl_external_side_badge.height() == win.lbl_blf_side_badge.height()


def test_other_data_collapses_upward_and_all_three_pin_to_top(app, tmp_path):  # noqa: F811
    with _window(app, with_dbc=False) as win:
        win.switch_workspace("preview", animate=False)
        app.processEvents()

        # 折叠「其他数据」：内容区隐藏、标题栏缩到 34px，下面的 DBC 顶上来吃掉空间
        dbc_before = win.dbc_side_panel.height()
        win.set_sidebar_section_collapsed("other", True)
        app.processEvents()
        assert win.external_side_panel.height() <= 36
        assert win.external_scroll.isVisible() is False
        assert win.dbc_side_panel.height() > dbc_before

        # 三组全折叠：统一靠顶，剩出的垂直空间留在底部
        win.set_sidebar_section_collapsed("blf", True)
        win.set_sidebar_section_collapsed("dbc", True)
        app.processEvents()
        assert win.preview_sidebar_splitter.y() <= 4
        assert win.preview_sidebar_splitter.height() <= 120
        assert win._preview_sidebar_bottom_fill.isVisible() is True
        ys = [
            panel.mapTo(win.preview_sidebar_splitter, QPoint(0, 0)).y()
            for panel in (win.blf_panel, win.external_side_panel, win.dbc_side_panel)
        ]
        assert ys == sorted(ys) and ys[0] <= 4
        assert all(panel.height() <= 36 for panel in (win.blf_panel, win.external_side_panel, win.dbc_side_panel))

        # 重新展开 DBC：底部占位隐藏，DBC 撑满
        win.set_sidebar_section_collapsed("dbc", False)
        app.processEvents()
        assert win._preview_sidebar_bottom_fill.isVisible() is False
        assert win.dbc_side_panel.height() >= 160
        assert win.preview_sidebar_splitter.height() >= 400


def test_other_data_badge_add_clear_and_context_menu(app, tmp_path, monkeypatch):  # noqa: F811
    csv = _csv(tmp_path)
    with _window(app, with_dbc=False) as win:
        assert win.lbl_external_side_badge.text() == "0"
        ids = win.import_external_data_paths([str(csv)])
        app.processEvents()
        assert ids
        assert win.lbl_external_side_badge.text() == "1"
        assert win.lbl_external_side_badge.objectName() == "panelBadge"

        # 添加按钮与 BLF 分组一样触发文件选择入口
        picked: list[bool] = []
        monkeypatch.setattr(win, "add_external_data_dialog", lambda: picked.append(True))
        win.btn_external_add.click()
        assert picked == [True]

        # 导入数据后自动展开已折叠的「其他数据」栏
        win.set_sidebar_section_collapsed("other", True)
        app.processEvents()
        win.import_external_data_paths([str(csv)])
        app.processEvents()
        assert win.is_sidebar_section_collapsed("other") is False

        # 卡片右键菜单：改配方 / 调偏移 / 移除
        card = win.external_data_panel.findChild(QFrame, "externalSourceCard")
        assert card is not None
        assert card.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        sources_before = win.external_sources.list_sources()
        assert len(sources_before) == 2
        rec = sources_before[0]

        class _FakeAction:
            def __init__(self, text):
                self._text = text

            def text(self):
                return self._text

        class _FakeMenu:
            def __init__(self, parent=None):
                self._actions = []

            def addAction(self, text):
                act = _FakeAction(text)
                self._actions.append(act)
                return act

            def addSeparator(self):
                return None

            def exec(self, *args):
                return next(a for a in self._actions if a.text() in ("移除", "Remove"))

        seen: list[list[str]] = []

        def _fake_exec(self, *args):
            seen.append([a.text() for a in self._actions if a.text() != ""])
            return next(a for a in self._actions if a.text() in ("移除", "Remove"))

        monkeypatch.setattr(external_data_panel, "QMenu", _FakeMenu)
        monkeypatch.setattr(_FakeMenu, "exec", _fake_exec)
        win.external_data_panel._show_context_menu(card, rec, QPoint(1, 1))
        app.processEvents()
        assert seen and seen[0][0] == "改配方…" and seen[0][-1] == "移除"
        assert win.external_sources.get(ids[0]) is None
        app.processEvents()
        assert win.lbl_external_side_badge.text() == "1"

        # 「···」菜单清空全部其他数据
        assert win.external_sources.list_sources()
        win._act_external_clear.trigger()
        app.processEvents()
        assert win.external_sources.list_sources() == []
        assert win.lbl_external_side_badge.text() == "0"
