"""Regression tests for the second real-world MDF 4.10 report ("L439" shape).

The synthetic fixture is built by :mod:`tests.mdf4_l439_fixture` and mirrors the
diagnostic profile that was reported for L439:

* suffix ``.mdf`` while the IDBLOCK version is MDF 4.10 (must route by header,
  not by file extension);
* HD flags == 0 with a valid ``start_time_ns``;
* 121 DG : 121 CG, ``dg_data`` points *directly* at a ``##DZ`` block (no
  ``##DL`` / ``##HL`` wrapper), every DZ is plain deflate (no transpose);
* 1,110 fixed-length channels, 738 of them with bit counts that are not a
  multiple of 8 (1/2/3/12/13/14/15 bit, ``cn_bit_offset = 0``);
* 281 channels converted through a ``cc_type = 7`` text table;
* 167 cross-CG duplicate signal names and 105 names with spaces / ``::`` / dots.

Covered end to end: header-version routing for ``.mdf`` / ``.dat`` / ``.mf4``,
the direct DG -> DZ path, bit-exact decoding of bit lengths that are not
byte aligned, enum conversions, scan/index uniqueness, the GUI signal tree and
its search filter, and PlotSession plotting of duplicate/special names.

Independent cross-check (dev-time, not a test dependency): asammdf 8.8.35 reads
this fixture as 121 groups / 1,110 channels and its raw samples equal every
``L439Signal.expected`` vector (1,110 / 1,110 match). The CN blocks therefore
carry the full 72-byte parameter section that real MDF 4.10 writers emit (the
core parser itself only needs the first 40 bytes).
"""
from __future__ import annotations

import os
import shutil
import struct

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import fast_blf_core as core
from gui import signal_search
from tests.mdf4_l439_fixture import (
    N_FIXED,
    N_GROUPS,
    N_RECORDS,
    NON_BYTE_BITS,
    START_NS,
    TABX_TEXTS,
    L439Fixture,
    build_l439_like,
)


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def l439(tmp_path_factory: pytest.TempPathFactory) -> L439Fixture:
    path = tmp_path_factory.mktemp("l439") / "L439.mdf"
    return build_l439_like(path)


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    from gui import main as gui_main
    from gui import theme_tokens

    app = QApplication.instance() or QApplication(["pytest-l439"])
    gui_main.load_theme(app, theme_tokens.LIGHT_MODE)
    return app


def _scan(path) -> dict:
    res = core.scan([str(path)], {})
    assert res["files"][0]["ok"] is True, res["files"][0].get("error")
    return res


def _open_session(l439: L439Fixture, cache_dir):
    return core.open_plot_session({
        "blf_paths": [str(l439.path)],
        "dbc_by_channel": {},
        "selected": {},
        "time_format": "relative_s",
        "cache_dir": str(cache_dir),
    })


def _fixture_lookup(l439: L439Fixture) -> dict[tuple[str, str], object]:
    return {
        (g.message_name, s.name): s
        for g in l439.groups
        for s in g.signals
    }


def _walk_mdf4_blocks(raw: bytes):
    """Yield (offset, block_id, links, data_offset) for every physical block."""
    off = 64
    n = len(raw)
    while off + 24 <= n:
        block_id = raw[off:off + 4]
        length = struct.unpack_from("<Q", raw, off + 8)[0]
        links_nr = struct.unpack_from("<Q", raw, off + 16)[0]
        links = [
            struct.unpack_from("<Q", raw, off + 24 + 8 * i)[0]
            for i in range(links_nr)
        ]
        data_off = off + 24 + 8 * links_nr
        yield off, block_id, links, data_off, length
        if length < 24:
            break
        off = (off + length + 7) & ~7


# --------------------------------------------------------------------------- #
# 1) Fixture shape: exactly the L439 diagnostic profile, direct DG -> DZ
# --------------------------------------------------------------------------- #
def test_l439_like_file_matches_the_diagnostic_profile(l439: L439Fixture) -> None:
    raw = l439.path.read_bytes()
    # .mdf suffix, but IDBLOCK says MDF 4.10
    assert l439.path.suffix == ".mdf"
    assert raw[:8] == b"MDF     "
    assert struct.unpack_from("<H", raw, 28)[0] == 410

    blocks = list(_walk_mdf4_blocks(raw))
    by_id: dict[bytes, list] = {}
    for blk in blocks:
        by_id.setdefault(blk[1], []).append(blk)

    assert len(by_id.get(b"##DG", [])) == N_GROUPS
    assert len(by_id.get(b"##CG", [])) == N_GROUPS
    assert len(by_id.get(b"##CN", [])) == N_FIXED + N_GROUPS
    # L439 shape: no unsorted DG, no DL/HL/LD, no VLSD/CA blocks
    for absent in (b"##DL", b"##HL", b"##LD", b"##CA", b"##SG", b"##SI"):
        assert absent not in by_id, absent
    assert len(by_id.get(b"##DZ", [])) == N_GROUPS

    # HD: flags == 0, valid start_time_ns in the HD data area
    hd = by_id[b"##HD"][0]
    hd_data_off = hd[3]
    flags = struct.unpack_from("<B", raw, hd_data_off + 14)[0]
    assert flags == 0
    start_ns = struct.unpack_from("<Q", raw, hd_data_off)[0]
    assert start_ns == START_NS

    # Every DG data link (dg_data = link #2) targets a ##DZ directly, and every
    # DZ stores ##DT with zip_type == 0 (plain deflate, no transpose).
    dz_targets = set()
    for _off, _bid, links, _data_off, _length in by_id[b"##DG"]:
        data_link = links[2]
        assert raw[data_link:data_link + 4] == b"##DZ"
        dz_targets.add(data_link)
    assert len(dz_targets) == N_GROUPS
    for _off, _bid, _links, data_off, _length in by_id[b"##DZ"]:
        assert raw[data_off:data_off + 2] == b"DT"      # original_type
        assert raw[data_off + 2] == 0                    # zip_type == deflate
        assert raw[data_off + 5] == 0                    # reserved byte
        assert struct.unpack_from("<I", raw, data_off + 4)[0] <= 1  # zip_param 0/1

    # the fixture really carries the reported channel characteristics
    non_byte = [s for g in l439.groups for s in g.signals if s.bit_count % 8]
    assert len(non_byte) == 738
    assert {s.bit_count for s in non_byte} == set(NON_BYTE_BITS)
    assert all(s.byte_offset >= 0 for s in non_byte)
    tabx = [s for g in l439.groups for s in g.signals if s.enum_values is not None]
    assert len(tabx) == 281
    assert len(l439.duplicate_names) == 167
    assert len(l439.special_names) == 105


# --------------------------------------------------------------------------- #
# 2) Header-version routing, independent of the file extension
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("suffix", [".mdf", ".mf4", ".dat"])
def test_mdf4_content_routes_by_header_version_for_every_extension(
    l439: L439Fixture, tmp_path, suffix: str
) -> None:
    target = tmp_path / f"Renamed_L439{suffix}"
    shutil.copyfile(l439.path, target)
    assert target.suffix == suffix

    res = _scan(target)
    ch = res["channels"]["100"]
    assert ch["source_type"] == "mdf"
    msgs = ch["messages"]
    assert len(msgs) == N_GROUPS
    assert sum(len(m["signals"]) for m in msgs) == N_FIXED
    assert ch["start_time"].startswith("2026-11-24 16:24:44.906")
    assert res["files"][0]["start_epoch"] == pytest.approx(START_NS / 1e9, abs=1e-6)

    # values also come from the MDF 4 reader in every renamed copy
    sess = core.open_plot_session({
        "blf_paths": [str(target)],
        "dbc_by_channel": {},
        "selected": {},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / f"cache_{suffix.strip('.')}"),
    })
    try:
        info = sess.info()
        assert len(info["signals"]) == N_FIXED
        key = next(
            s["key"] for s in info["signals"]
            if s["signal"] == "BusStatistic::CAN1.Busload"
        )
        sess.add_signals([key])
        st = sess.stats([key])[0]
        assert st["count"] == N_RECORDS
        assert not st.get("pending")
    finally:
        sess.close()


def test_mdf3_content_named_mf4_still_routes_to_mdf3(tmp_path) -> None:
    """The reverse direction: MDF 3.20 bytes with a .mf4 suffix must not break."""
    from tests.test_gui_regressions import _build_synthetic_inca_dat

    path = tmp_path / "inca_but_named.mf4"
    _build_synthetic_inca_dat(path)
    res = _scan(path)
    ch = res["channels"]["100"]
    assert ch["source_type"] == "mdf"
    assert [m["name"] for m in ch["messages"]] == ["10ms"]
    assert [s["name"] for s in ch["messages"][0]["signals"]] == [
        "Eng_RPM", "Coolant_Temp",
    ]
    assert ch["start_time"].startswith("2026-12-08 14:30:00")

    # an MDF 3 header with a .dat suffix keeps working too
    dat = tmp_path / "inca_plain.dat"
    shutil.copyfile(path, dat)
    res_dat = _scan(dat)
    assert [m["name"] for m in res_dat["channels"]["100"]["messages"]] == ["10ms"]


# --------------------------------------------------------------------------- #
# 3) Scan/index: bit lengths, enum tables, duplicate + special names
# --------------------------------------------------------------------------- #
def test_l439_like_scan_preserves_duplicates_bits_and_enum_tables(
    l439: L439Fixture,
) -> None:
    res = _scan(l439.path)
    ch = res["channels"]["100"]
    assert ch["source_type"] == "mdf"
    assert ch["start_time"] == "2026-11-24 16:24:44.906"
    assert res["files"][0]["start_epoch"] == pytest.approx(START_NS / 1e9, abs=1e-6)

    msgs = ch["messages"]
    assert len(msgs) == N_GROUPS
    names = [m["name"] for m in msgs]
    # message names are unique even though 3 groups share the acq_name
    assert len(set(names)) == N_GROUPS
    assert {"BusStatistic", "BusStatistic_2", "BusStatistic_3"} <= set(names)
    # 121 CG * 1 time master is not exposed as a signal; 1110 fixed channels are
    assert sum(len(m["signals"]) for m in msgs) == N_FIXED

    by_signal: dict[str, list[tuple[str, dict]]] = {}
    by_msg = {}
    for m in msgs:
        assert m["frame_count"] == N_RECORDS
        by_msg[m["name"]] = {s["name"]: s for s in m["signals"]}
        for s in m["signals"]:
            by_signal.setdefault(s["name"], []).append((m["name"], s))

    lookup = _fixture_lookup(l439)
    for g in l439.groups:
        emitted = by_msg[g.message_name]
        assert len(emitted) == len(g.signals)
        for sig in g.signals:
            got = emitted[sig.name]
            # bit_len must be the exact bit count, not a rounded byte width
            assert got["bit_len"] == sig.bit_count, (g.message_name, sig.name)
            assert got["is_signed"] == sig.signed, (g.message_name, sig.name)
            if sig.enum_values is not None:
                assert got["enum_values"] == {
                    int(k): v for k, v in sig.enum_values.items()
                }, (g.message_name, sig.name)
                assert got["enum_values"] == TABX_TEXTS, (g.message_name, sig.name)

    # every duplicate name is preserved under every CG that carries it
    for name, carriers in l439.duplicate_names.items():
        assert sorted(msg for msg, _ in by_signal[name]) == sorted(carriers), name
    # special names with spaces / :: / dots survive verbatim
    for name in l439.special_names:
        assert name in by_signal, name
        msg, sig = by_signal[name][0]
        assert sig["name"] == name
        assert (msg, name) in lookup

    # all non-byte bit counts survive the scan/index stage
    seen_bits = {
        s["bit_len"]
        for entries in by_signal.values()
        for _, s in entries
    }
    assert seen_bits == set(NON_BYTE_BITS) | {8, 16, 32, 64}


# --------------------------------------------------------------------------- #
# 4) PlotSession: exact decode of every signal + duplicate/special plotting
# --------------------------------------------------------------------------- #
def test_l439_like_plot_session_decodes_all_1110_signals_exactly(
    l439: L439Fixture, tmp_path
) -> None:
    lookup = _fixture_lookup(l439)
    sess = _open_session(l439, tmp_path / "cache")
    try:
        info = sess.info()
        sigs = info["signals"]
        assert len(sigs) == N_FIXED
        keys = [s["key"] for s in sigs]
        assert len(set(keys)) == N_FIXED

        # index key is CG(msg)/signal and unique even for duplicate names
        by_key = {s["key"]: s for s in sigs}
        for key, s in by_key.items():
            assert s["channel"] == 100
            assert key == f"ch100/{s['message']}/{s['signal']}"
            assert (s["message"], s["signal"]) in lookup, key
            if s.get("enum_values"):
                assert s["enum_values"] == (
                    lookup[(s["message"], s["signal"])].enum_values
                )

        # duplicate names live under distinct messages, never overwritten
        for name, carriers in l439.duplicate_names.items():
            got = {
                s["message"] for s in sigs if s["signal"] == name
            }
            assert got == set(carriers), name

        sess.add_signals(keys)
        stats = sess.stats(keys)
        assert len(stats) == N_FIXED
        mismatches = []
        for st in stats:
            s = by_key[st["key"]]
            sig = lookup[(s["message"], s["signal"])]
            expected = sig.expected
            lo, hi = min(expected), max(expected)
            if (
                st["count"] != N_RECORDS
                or st.get("pending")
                or st["vmin"] != pytest.approx(float(lo), abs=1e-9)
                or st["vmax"] != pytest.approx(float(hi), abs=1e-9)
                or st["first"] != pytest.approx(float(expected[0]), abs=1e-9)
                or st["last"] != pytest.approx(float(expected[-1]), abs=1e-9)
            ):
                mismatches.append(
                    (st["key"], sig.bit_count, sig.signed, sig.enum_values is not None,
                     st, lo, hi)
                )
        assert not mismatches, mismatches[:5]

        # 4.1) drawing (`view_keys`) of duplicate-named signals: each message key
        # yields its own series with the correct per-CG values.
        dup_name = next(
            name for name, carriers in l439.duplicate_names.items()
            if len(carriers) >= 2
        )
        dup_keys = sorted(
            s["key"] for s in sigs if s["signal"] == dup_name
        )
        assert len(dup_keys) >= 2 and len(set(dup_keys)) == len(dup_keys)
        view = sess.view_keys(float(info["t_min"]), float(info["t_max"]), 4000, dup_keys)
        series = {s["key"]: s for s in view["series"]}
        assert set(series) == set(dup_keys)
        for key in dup_keys:
            s = by_key[key]
            sig = lookup[(s["message"], s["signal"])]
            expected = sig.expected
            got_min = min(series[key]["min"])
            got_max = max(series[key]["max"])
            assert got_min == pytest.approx(float(min(expected)), abs=1e-9), key
            assert got_max == pytest.approx(float(max(expected)), abs=1e-9), key

        # 4.2) special-character names (space / :: / dot) plot fine too
        special_keys = [
            s["key"] for s in sigs if " " in s["signal"] or "::" in s["signal"]
        ]
        assert len(special_keys) >= 105
        view = sess.view_keys(
            float(info["t_min"]), float(info["t_max"]), 4000, special_keys
        )
        assert {s["key"] for s in view["series"]} == set(special_keys)
    finally:
        sess.close()


# --------------------------------------------------------------------------- #
# 5) SignalQuery + GUI signal tree: duplicates/special names remain distinct
# --------------------------------------------------------------------------- #
def test_l439_like_signal_query_matches_special_names() -> None:
    assert signal_search.SignalQuery("BusStatistic::CAN1.Busload").matches(
        "BusStatistic::CAN1.Busload"
    )
    assert signal_search.SignalQuery("CAN1 Busload").matches(
        "BusStatistic::CAN1.Busload"
    )
    assert signal_search.SignalQuery("BusStatistic::CAN1.*").matches(
        "BusStatistic::CAN1.Busload"
    )
    assert signal_search.SignalQuery("Engine Speed 3").matches("Engine Speed 3")
    assert not signal_search.SignalQuery("BusStatistic::CAN3.Busload").matches(
        "BusStatistic::CAN1.Busload"
    )


def test_l439_like_gui_tree_and_search_keep_all_cross_cg_duplicates(
    qapp, l439: L439Fixture, tmp_path, monkeypatch
) -> None:
    from gui import main as gui_main
    from tests.test_gui_regressions import _make_window

    scan_res = _scan(l439.path)
    win = _make_window(tmp_path, monkeypatch)
    try:
        win.channel_summary = dict(scan_res["channels"])
        win.dbc_by_channel = {}
        win._populate_signal_tree()

        # every one of the 1,110 signals is in the tree under a unique key
        keys = list(win._sig_item_by_key.keys())
        assert len(keys) == N_FIXED
        assert len(set(keys)) == N_FIXED
        assert set(keys) == {
            f"ch100/{m['name']}/{s['name']}"
            for m in scan_res["channels"]["100"]["messages"]
            for s in m["signals"]
        }

        # duplicates are two separate tree items under different message nodes
        dup_name = next(
            name for name, carriers in l439.duplicate_names.items()
            if len(carriers) >= 2
        )
        carriers = l439.duplicate_names[dup_name]
        dup_keys = [k for k in keys if k.split("/", 2)[2] == dup_name]
        assert len(dup_keys) == len(carriers)
        msgs_by_key = {
            win._sig_item_by_key[k].data(gui_main.MSG_ROLE) for k in dup_keys
        }
        assert msgs_by_key == set(carriers)
        # each item reports its own message (CG) in its role data
        for k in dup_keys:
            item = win._sig_item_by_key[k]
            assert item.data(gui_main.MSG_ROLE) == k.split("/")[1]
        # meta index keeps the distinct CG names
        assert {win._sig_meta_by_key[k][1] for k in dup_keys} == set(carriers)

        # search for a special-character signal → exactly its duplicates show,
        # each carrying its own CG/message distinction
        assert win._visible_signal_items is not None
        win.signal_proxy.set_keyword(dup_name)
        visible = win._visible_signal_items()
        vis_keys = [win._signal_item_key(i) for i in visible]
        # substring search also keeps longer prefix matches; every exact
        # duplicate must be visible under its own CG, none may be collapsed
        assert set(dup_keys) <= set(vis_keys), (dup_name, carriers)

        # search a name with a space: all duplicates are listed, not collapsed
        space_name = next(n for n in l439.special_names if " " in n and n in l439.duplicate_names)
        win.signal_proxy.set_keyword(space_name)
        visible = win._visible_signal_items()
        vis_keys = [win._signal_item_key(i) for i in visible]
        expected = [
            f"ch100/{m}/{space_name}"
            for m in l439.duplicate_names[space_name]
        ]
        assert set(expected) <= set(vis_keys)

        # searching by message/CG name narrows the tree to that CG's signals
        cg_msg = "BusStatistic_2"
        win.signal_proxy.set_keyword(cg_msg)
        visible = win._visible_signal_items()
        assert visible, "message node search must show its children"
        assert all(
            win._signal_item_key(i).startswith(f"ch100/{cg_msg}/") for i in visible
        )
        assert len(visible) == len(
            next(
                m for m in scan_res["channels"]["100"]["messages"]
                if m["name"] == cg_msg
            )["signals"]
        )
        win.signal_proxy.set_keyword("")
    finally:
        win.close()


# --------------------------------------------------------------------------- #
# 6) GUI O(1) header time: MDF 4 start_time_ns must win over file mtime
# --------------------------------------------------------------------------- #
def test_gui_header_time_bounds_read_mdf4_start_time_ns(l439: L439Fixture) -> None:
    from gui.blf_widgets import _read_log_start_epoch, _read_log_time_bounds

    t0, t1 = _read_log_time_bounds(str(l439.path))
    assert t0 == pytest.approx(START_NS / 1e9, abs=1e-6)
    assert t1 is None
    assert _read_log_start_epoch(str(l439.path)) == pytest.approx(
        START_NS / 1e9, abs=1e-6
    )
    # the fixture's mtime differs from its header start time, so the assertion
    # above proves the HD start_time_ns was actually read
    assert abs(l439.path.stat().st_mtime - START_NS / 1e9) > 1.0

    # time_flags bit1: tz/dst offsets add to an UTC start_time_ns …
    raw = bytearray(l439.path.read_bytes())
    hd = next(b for b in _walk_mdf4_blocks(bytes(raw)) if b[1] == b"##HD")
    data_off = hd[3]
    raw[data_off + 8:data_off + 10] = struct.pack("<h", 480)   # UTC+8
    raw[data_off + 10:data_off + 12] = struct.pack("<h", 0)
    raw[data_off + 12] = 0x02                                   # tz offsets valid
    tz_path = l439.path.with_name("L439_tz.mf4")
    tz_path.write_bytes(raw)
    t0, _ = _read_log_time_bounds(str(tz_path))
    assert t0 == pytest.approx(START_NS / 1e9 + 480 * 60, abs=1e-6)

    # … while bit0 (local time) means the timestamp is already wall-clock.
    raw[data_off + 12] = 0x03
    tz_path.write_bytes(raw)
    t0, _ = _read_log_time_bounds(str(tz_path))
    assert t0 == pytest.approx(START_NS / 1e9, abs=1e-6)
