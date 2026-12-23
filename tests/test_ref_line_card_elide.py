"""参考线卡片：超长信号名省略截断，右侧编辑/显隐/删除按钮始终可见可用。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QSizePolicy, QToolButton

import pytest

from gui.plot_axis_panel import AxisViewPanel, _RefElidedLabel, _RefLineRow


LONG_NAME = "Powertrain/VehicleDynamics/VeryLongSignalName_ForReferenceLineCard_" * 6


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _line(**over):
    row = {
        "id": "ref-1",
        "target_key": "ch1/MSG_100/Sig0",
        "target_label": LONG_NAME,
        "value": 12.5,
        "unit": "V",
        "label": LONG_NAME,
        "color": "#ff4d4f",
        "pen_style": "solid",
        "width": 2,
        "visible": True,
        "axis": "primary",
    }
    row.update(over)
    return row


def _settle(app):
    for _ in range(5):
        app.processEvents()


def _assert_buttons_inside(panel, row):
    viewport = panel._scroll.viewport()
    for name in ("axisRefActionBtn", "axisRefDangerBtn"):
        btn = row.findChild(QToolButton, name)
        assert btn is not None, name
        assert btn.isVisible(), name
        right = btn.mapTo(viewport, QPoint(0, 0)).x() + btn.width()
        assert right <= viewport.width(), (name, right, viewport.width())
        assert btn.width() >= btn.sizeHint().width(), name
    chk = row.findChild(QCheckBox)
    assert chk is not None and chk.isVisible()


def test_long_signal_name_is_elided_and_buttons_stay_visible(app):
    panel = AxisViewPanel()
    panel.resize(260, 420)
    panel.set_active_tab("ref_lines")
    panel.set_reference_lines([_line()])
    panel.show()
    try:
        _settle(app)
        rows = panel._ref_list_wrap.findChildren(_RefLineRow)
        assert len(rows) == 1
        row = rows[0]

        labels = {lbl.objectName(): lbl for lbl in row.findChildren(_RefElidedLabel)}
        target = labels["axisRefTarget"]
        info = labels["axisRefText"]

        assert target.full_text() == LONG_NAME
        assert LONG_NAME in target.toolTip()
        assert target.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
        assert target.minimumWidth() > 0
        assert "…" in target.text()
        assert target.width() < target.fontMetrics().horizontalAdvance(LONG_NAME)
        assert info.text() != "" and "…" in info.text()

        _assert_buttons_inside(panel, row)

        # 再压窄面板，信号名继续省略，按钮仍然留在可视区内
        panel.resize(210, 420)
        _settle(app)
        assert "…" in target.text()
        _assert_buttons_inside(panel, row)

        # 右侧按钮真的可点：删除按钮发出对应 id 的删除信号
        del_btn = row.findChild(QToolButton, "axisRefDangerBtn")
        seen: list[str] = []
        panel.ref_line_delete_requested.connect(seen.append)
        QTest.mouseClick(del_btn, Qt.MouseButton.LeftButton)
        _settle(app)
        assert seen == ["ref-1"]
    finally:
        panel.hide()
        panel.deleteLater()
        app.processEvents()


def test_short_signal_name_keeps_full_text(app):
    panel = AxisViewPanel()
    panel.resize(260, 420)
    panel.set_active_tab("ref_lines")
    panel.set_reference_lines([_line(target_label="Speed", label="阈值")])
    panel.show()
    try:
        _settle(app)
        row = panel._ref_list_wrap.findChildren(_RefLineRow)[0]
        target = row.findChild(_RefElidedLabel, "axisRefTarget")
        assert target.full_text() == "Speed"
        assert target.text() == "Speed"
        assert target.toolTip() == "目标曲线：Speed"
    finally:
        panel.hide()
        panel.deleteLater()
        app.processEvents()
