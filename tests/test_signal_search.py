"""Automated unit & Qt regressions for enhanced fuzzy/wildcard signal search (Roadmap 3.5)."""
from __future__ import annotations

from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication
import pytest

from gui.plot_pickers import LoadedSignalsQuickPicker
from gui.plot_signal_panel import SignalPanel
from gui.signal_search import SignalQuery, matches_signal_query
from gui.signal_tree import (
    MSG_FRAMES_ROLE,
    NODE_CHANNEL,
    NODE_DBC,
    NODE_MESSAGE,
    NODE_ROLE,
    NODE_SIGNAL,
    SIG_ROLE,
    SignalFilterProxy,
    TEXT_ROLE,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_signal_query_case_insensitive_unordered_fuzzy_and_wildcards():
    # Case-insensitive & substring
    assert matches_signal_query("cell_01", "Cell_01_V")
    assert matches_signal_query("TEMP", "BMS_Pack_Temp_Max")

    # Wildcards: * and ?
    assert matches_signal_query("Cell_*_V", "Cell_01_V")
    assert matches_signal_query("Cell_*_V", "ch1/BMS/Cell_12_V")
    assert not matches_signal_query("Cell_*_V", "Cell_01_A")
    assert matches_signal_query("*Temp*", "BattTempMax")
    assert matches_signal_query("Cell_?_V", "Cell_5_V")
    assert not matches_signal_query("Cell_?_V", "Cell_15_V")

    # Unordered multi-token AND
    assert matches_signal_query("v cell 01", "Cell_01_V")
    assert matches_signal_query("max bms temp", "BMS_Pack_Temp_Max")
    assert not matches_signal_query("max bms curr", "BMS_Pack_Temp_Max")

    # Fuzzy subsequence
    assert matches_signal_query("c01v", "Cell_01_V")
    assert matches_signal_query("bptm", "BMS_Pack_Temp_Max")
    assert not matches_signal_query("zzz", "BMS_Pack_Temp_Max")

    # Empty query matches all
    q = SignalQuery("   ")
    assert not q
    assert q.matches("Anything")


def _build_demo_proxy():
    model = QStandardItemModel()
    ch = QStandardItem("Ch1")
    ch.setData(NODE_CHANNEL, NODE_ROLE)
    ch.setData("Ch1", TEXT_ROLE)
    dbc = QStandardItem("pack.dbc")
    dbc.setData(NODE_DBC, NODE_ROLE)
    dbc.setData("pack.dbc", TEXT_ROLE)
    ch.appendRow(dbc)

    for msg_name, frame_id, sigs in (
        ("BMS_Cells", "0x201", ["Cell_1_V", "Cell_12_V", "Cell_1_Temp"]),
        ("BMS_Pack", "0x202", ["Pack_Temp_Max", "Pack_Current"]),
    ):
        m_item = QStandardItem(f"{msg_name} ({frame_id})")
        m_item.setData(NODE_MESSAGE, NODE_ROLE)
        m_item.setData(f"{msg_name} {frame_id}", TEXT_ROLE)
        m_item.setData(10, MSG_FRAMES_ROLE)
        for s in sigs:
            s_item = QStandardItem(s)
            s_item.setData(NODE_SIGNAL, NODE_ROLE)
            s_item.setData(s, SIG_ROLE)
            s_item.setData(s, TEXT_ROLE)
            m_item.appendRow(s_item)
        dbc.appendRow(m_item)
    model.appendRow(ch)

    proxy = SignalFilterProxy()
    proxy.setSourceModel(model)
    return model, proxy


def _visible_signals(proxy: SignalFilterProxy) -> list[str]:
    out: list[str] = []

    def walk(parent):
        for r in range(proxy.rowCount(parent)):
            idx = proxy.index(r, 0, parent)
            if idx.data(NODE_ROLE) == NODE_SIGNAL:
                out.append(str(idx.data(SIG_ROLE)))
            walk(idx)

    walk(proxy.index(-1, -1))
    return out


def test_signal_filter_proxy_wildcard_fuzzy_and_cross_message_unordered(app):
    _model, proxy = _build_demo_proxy()

    proxy.set_keyword("Cell_*_V")
    assert _visible_signals(proxy) == ["Cell_1_V", "Cell_12_V"]

    proxy.set_keyword("Cell_?_V")
    assert _visible_signals(proxy) == ["Cell_1_V"]

    proxy.set_keyword("*Temp*")
    assert _visible_signals(proxy) == ["Cell_1_Temp", "Pack_Temp_Max"]

    # Unordered spanning message ID + signal name
    proxy.set_keyword("temp 0x202")
    assert _visible_signals(proxy) == ["Pack_Temp_Max"]

    # Fuzzy subsequence
    proxy.set_keyword("ptm")
    assert _visible_signals(proxy) == ["Pack_Temp_Max"]


def test_signal_panel_and_quick_add_picker_use_enhanced_search(app):
    panel = SignalPanel()
    panel.set_signals(
        [
            {"key": "ch1/BMS/Cell_1_V", "signal": "Cell_1_V", "message": "BMS", "unit": "V", "channel": 1},
            {"key": "ch1/BMS/Cell_12_V", "signal": "Cell_12_V", "message": "BMS", "unit": "V", "channel": 1},
            {"key": "ch1/BMS/Pack_Temp", "signal": "Pack_Temp", "message": "BMS", "unit": "degC", "channel": 1},
        ],
        visible={"ch1/BMS/Cell_1_V": True, "ch1/BMS/Cell_12_V": True, "ch1/BMS/Pack_Temp": True},
        styles={},
    )
    panel._apply_filter("Cell_?_V")
    visible_keys = [k for k, it in panel._items.items() if not it.isHidden()]
    assert visible_keys == ["ch1/BMS/Cell_1_V"]

    panel._apply_filter("*Temp*")
    visible_keys = [k for k, it in panel._items.items() if not it.isHidden()]
    assert visible_keys == ["ch1/BMS/Pack_Temp"]

    picker = LoadedSignalsQuickPicker()
    picker.set_candidates([
        {"key": "ch1/BMS/Cell_1_V", "signal": "Cell_1_V", "message": "BMS", "unit": "V"},
        {"key": "ch1/BMS/Pack_Temp", "signal": "Pack_Temp", "message": "BMS", "unit": "degC"},
    ])
    picker.edit_search.setText("c1v")
    assert picker.list_widget.count() == 1
    assert picker.list_widget.item(0).data(256) == "ch1/BMS/Cell_1_V"
    panel.close()
    picker.close()
