"""End-to-end tests for computed signal auto-prefetch, ASAM MDF 4.x support, and SignalChipStrip caching."""
from __future__ import annotations

import os
import struct
import time
import zlib
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

import fast_blf_core as core
from gui import blf_widgets, computed_expr, plot_minimap, plot_view, theme_tokens

ROOT = Path(__file__).resolve().parent.parent
MULTI_BLF = ROOT / "fixtures" / "multi_channel.blf"
DEMO_DBC = ROOT / "fixtures" / "demo.dbc"


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["pytest-prefetch-mdf4"])
    assert isinstance(app, QApplication)
    return app


def _wait_until(app: QApplication, pred, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for condition")


def _build_synthetic_mf4(path: Path) -> None:
    """Build a valid ASAM MDF 4.10 file with HL->DL->DZ(transposed+zlib) and virtual master time."""
    buf = bytearray(64)
    buf[0:8] = b"MDF     "
    buf[8:16] = b"4.10    "
    buf[16:24] = b"FBLFTEST"
    struct.pack_into("<H", buf, 28, 410)

    def align8() -> None:
        while len(buf) % 8 != 0:
            buf.append(0)

    def add_block(tag: bytes, links: list[int], data: bytes) -> int:
        align8()
        off = len(buf)
        length = 24 + len(links) * 8 + len(data)
        buf.extend(tag)
        buf.extend(struct.pack("<IQQ", 0, length, len(links)))
        for lk in links:
            buf.extend(struct.pack("<Q", lk))
        buf.extend(data)
        align8()
        return off

    def patch_link(blk_off: int, link_idx: int, target: int) -> None:
        struct.pack_into("<Q", buf, blk_off + 24 + link_idx * 8, target)

    def add_tx(text: str) -> int:
        return add_block(b"##TX", [], text.encode("utf-8") + b"\x00")

    def add_cc_linear(offset: float, factor: float) -> int:
        data = bytearray(24 + 16)
        data[0] = 1
        struct.pack_into("<H", data, 6, 2)
        struct.pack_into("<dd", data, 24, offset, factor)
        return add_block(b"##CC", [0, 0, 0, 0], bytes(data))

    def make_cn(
        cn_type: int,
        sync_type: int,
        data_type: int,
        bit_off: int,
        byte_off: int,
        bit_cnt: int,
        flags: int = 0,
        inval_pos: int = 0,
    ) -> bytes:
        d = bytearray(40)
        d[0] = cn_type
        d[1] = sync_type
        d[2] = data_type
        d[3] = bit_off
        struct.pack_into("<IIII", d, 4, byte_off, bit_cnt, flags, inval_pos)
        return bytes(d)

    # ##HD at offset 64
    hd_data = bytearray(32)
    start_ns = 1_781_524_800 * 1_000_000_000  # 2026-06-15 12:00:00 UTC
    struct.pack_into("<QhhB", hd_data, 0, start_ns, 480, 0, 0x02)
    hd_off = add_block(b"##HD", [0, 0, 0, 0, 0, 0], bytes(hd_data))
    assert hd_off == 64

    tx_grp = add_tx("Inverter_10ms")
    tx_t = add_tx("time")
    tx_v = add_tx("DcBusVoltage")
    tx_i = add_tx("DcBusCurrent")
    tx_uv = add_tx("V")
    tx_ui = add_tx("A")
    cc_t = add_cc_linear(0.0, 0.01)  # 10 ms virtual master
    cc_v = add_cc_linear(0.0, 0.1)   # V = raw * 0.1
    cc_i = add_cc_linear(-100.0, 0.5)

    # Record: u16 DcBusVoltage (off 0) + u16 DcBusCurrent (off 2) = 4 bytes
    cn_i = add_block(b"##CN", [0, 0, tx_i, 0, cc_i, 0, tx_ui, 0], make_cn(0, 0, 0, 0, 2, 16))
    cn_v = add_block(b"##CN", [cn_i, 0, tx_v, 0, cc_v, 0, tx_uv, 0], make_cn(0, 0, 0, 0, 0, 16))
    cn_t = add_block(b"##CN", [cn_v, 0, tx_t, 0, cc_t, 0, 0, 0], make_cn(3, 1, 0, 0, 0, 0))

    # 8 records -> transpose(cols=4) + zlib in ##DZ inside ##HL -> ##DL
    raw = bytearray()
    for k in range(8):
        raw.extend(struct.pack("<HH", 4000 + k * 10, 200 + k * 2))  # V: 400.0..407.0, I: 0.0..7.0
    cols = 4
    rows = len(raw) // cols
    transposed = bytearray(len(raw))
    for c in range(cols):
        for r in range(rows):
            transposed[c * rows + r] = raw[r * cols + c]
    comp = zlib.compress(bytes(transposed))
    dz_data = b"DT" + bytes([1, 0]) + struct.pack("<IQQ", cols, len(raw), len(comp)) + comp
    dz_off = add_block(b"##DZ", [], dz_data)
    dl_off = add_block(b"##DL", [0, dz_off], bytes(8))
    hl_off = add_block(b"##HL", [dl_off], bytes(8))

    cg_data = bytearray(32)
    struct.pack_into("<Q", cg_data, 8, 8)   # cycle_count = 8
    struct.pack_into("<I", cg_data, 24, 4)  # data_bytes = 4
    cg_off = add_block(b"##CG", [0, cn_t, tx_grp, 0, 0, 0], bytes(cg_data))
    dg_off = add_block(b"##DG", [0, cg_off, hl_off, 0], bytes(8))
    patch_link(hd_off, 0, dg_off)

    path.write_bytes(bytes(buf))


def test_computed_signal_auto_prefetches_uncached_dependencies(qapp: QApplication, tmp_path: Path) -> None:
    """Creating a computed signal referencing uncached CAN messages auto-prefetches and plots it."""
    # Open PlotSession caching ONLY VehSpd; BattTemp/Temp1 and BattTemp/Temp2 are NOT selected or cached!
    session = core.open_plot_session({
        "blf_paths": [str(MULTI_BLF)],
        "dbc_by_channel": {1: str(DEMO_DBC)},
        "selected": {"1": {"VehSpd": ["Spd"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "prefetch_cache"),
    })
    ws = plot_view.PreviewWorkspace()
    try:
        info = session.info()
        ws.set_session(
            session,
            info,
            config={
                "time_format": "relative_s",
                "selected": {"1": {"VehSpd": ["Spd"]}},
            },
        )

        # Verify Temp1 and Temp2 are NOT cached yet
        sig_by_key = {s["key"]: s for s in info["signals"]}
        assert sig_by_key["ch1/BattTemp/Temp1"]["cached"] is False
        assert sig_by_key["ch1/BattTemp/Temp2"]["cached"] is False

        spec = computed_expr.ComputedSignalSpec(
            name="AvgBattTemp",
            unit="degC",
            expr="([Temp1] + [Temp2]) / 2.0",
            vars={},
        )
        cat_keys = list(sig_by_key.keys())
        ok, err = ws.register_computed_signal(spec, catalog_keys=cat_keys)
        assert ok, err
        assert spec.key in ws._pending_computed_keys

        # Wait for background incremental prefetch + auto-materialization to complete
        _wait_until(
            qapp,
            lambda: (
                not session.prefetch_status().get("busy")
                and not session.stats([spec.key])[0].get("pending", True)
            ),
            timeout_s=10.0,
        )
        # Let PreviewWorkspace poll timer finish its refresh cycle
        _wait_until(qapp, lambda: spec.key not in ws._pending_computed_keys, timeout_s=5.0)

        st = session.stats([spec.key])[0]
        assert st["pending"] is False
        assert st["count"] > 0
        assert st["vmin"] is not None and st["vmax"] is not None

        # Verify raw unchecked inputs were NOT plotted onto the canvas
        assert "ch1/BattTemp/Temp1" not in ws.canvas.keys()
        assert "ch1/BattTemp/Temp2" not in ws.canvas.keys()
        assert spec.key in ws.canvas.keys()
        assert ws.canvas._signal_meta[spec.key]["cached"] is True

        # Verify view() returns real computed series points
        view_res = session.view(info["t_min"], info["t_max"], 200)
        series_keys = [s["key"] for s in view_res["series"]]
        assert spec.key in series_keys
        assert "ch1/BattTemp/Temp1" not in series_keys
    finally:
        ws.shutdown()
        ws.close()
        session.close()


def test_mdf4_end_to_end_scan_plot_session_and_csv_export(tmp_path: Path) -> None:
    """MDF 4.10 (.mf4) with transposed DZ blocks works across scan, PlotSession, and CSV convert."""
    assert ".mf4" in blf_widgets.LOG_FILE_EXTS

    mf4_path = tmp_path / "inverter.mf4"
    _build_synthetic_mf4(mf4_path)

    # 1) scan
    scan_res = core.scan([str(mf4_path)], {})
    channels = scan_res["channels"]
    assert "100" in channels
    msgs = channels["100"]["messages"]
    assert len(msgs) == 1 and msgs[0]["name"] == "Inverter_10ms"
    sig_names = [s["name"] for s in msgs[0]["signals"]]
    assert sig_names == ["DcBusVoltage", "DcBusCurrent"]

    # 2) open_plot_session + stats + computed signal on MDF4!
    sess = core.open_plot_session({
        "blf_paths": [str(mf4_path)],
        "dbc_by_channel": {},
        "selected": {"100": {"Inverter_10ms": ["DcBusVoltage"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "mf4_cache"),
    })
    try:
        info = sess.info()
        k_v = "ch100/Inverter_10ms/DcBusVoltage"
        k_i = "ch100/Inverter_10ms/DcBusCurrent"
        sess.add_signals([k_v])
        st_v = sess.stats([k_v])[0]
        assert st_v["count"] == 8
        assert st_v["vmin"] == pytest.approx(400.0)
        assert st_v["vmax"] == pytest.approx(407.0)

        # Computed signal referencing UNSELECTED MDF4 signal k_i triggers auto-prefetch too!
        spec = computed_expr.ComputedSignalSpec(
            name="DcPower",
            unit="kW",
            expr=f"[{k_v}] * [{k_i}] / 1000.0",
            vars={},
        )
        spec_json, _refs, missing = computed_expr.build_rust_spec_json(spec, catalog_keys=[k_v, k_i])
        assert not missing
        res = sess.add_computed_signal(spec_json)
        assert res["ok"] is True
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            st_p = sess.stats([spec.key])[0]
            if not st_p.get("pending"):
                break
            time.sleep(0.02)
        st_p = sess.stats([spec.key])[0]
        assert st_p["pending"] is False
        assert st_p["count"] == 8
        assert st_p["vmin"] == pytest.approx(0.0)
        assert st_p["vmax"] == pytest.approx(407.0 * 7.0 / 1000.0, rel=1e-4)
    finally:
        sess.close()

    # 3) convert to CSV
    out_dir = tmp_path / "csv_out"
    out_dir.mkdir()
    core.convert({
        "blf_paths": [str(mf4_path)],
        "dbc_by_channel": {},
        "selected": {"100": {"Inverter_10ms": ["DcBusVoltage", "DcBusCurrent"]}},
        "split_by_message": True,
        "resample_hz": None,
        "out_dir": str(out_dir),
        "temp_dir": str(tmp_path / "tmp"),
        "export_format": "csv",
        "time_format": "relative_s",
    })
    csv_files = list(out_dir.glob("*.csv"))
    assert len(csv_files) == 1
    lines = csv_files[0].read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(lines) == 9  # header + 8 rows
    assert "DcBusVoltage" in lines[0] and "DcBusCurrent" in lines[0]


def test_signal_chip_strip_deduplicates_and_defers_collapsed_rebuilds(qapp: QApplication) -> None:
    strip = plot_minimap.SignalChipStrip()
    try:
        items = [
            {"key": "ch1/M/A", "name": "A", "color": "#4E79A7", "visible": True, "value": "1.0"},
            {"key": "ch1/M/B", "name": "B", "color": "#F28E2B", "visible": True, "value": "2.0"},
        ]
        strip.set_items(items, selected_key="ch1/M/A")
        first_card_id = id(strip._chip_frames["ch1/M/A"])

        # Identical update must NOT destroy & recreate widgets
        strip.set_items(items, selected_key="ch1/M/A")
        assert id(strip._chip_frames["ch1/M/A"]) == first_card_id

        # Collapsed updates defer widget rebuild until expanded
        strip.set_collapsed(True)
        items2 = items + [{"key": "ch1/M/C", "name": "C", "color": "#59A14F", "visible": True, "value": ""}]
        strip.set_items(items2, selected_key="ch1/M/C")
        assert "ch1/M/C" not in strip._chip_frames
        strip.set_collapsed(False)
        assert "ch1/M/C" in strip._chip_frames
    finally:
        strip.close()
        strip.deleteLater()
