"""Real BLF, disk frame cache, streaming callbacks and native enum cursor API."""

import json
import math
from pathlib import Path
import sys

import fast_blf_core as core
import fast_blf_core.fast_blf_core as native
import pytest

from test_dbc_enum_native import EXT, STD, STATES, recording, write_blf

STANDARD = "ch1/Twin/State"
EXTENDED = "ch1/Twin@80000123/State"
CHANNEL2 = "ch2/Twin/State"
PLAIN = "ch1/Twin/State_text"
PLAIN2 = "ch1/Twin/Twin_State_text"
ENUM_FIELDS = {"enum_values", "factor", "offset"}


def by_key(rows):
    result = {row["key"]: row for row in rows}
    assert len(result) == len(rows)
    return result


def test_enum_samples_are_real_frames_without_a_view(recording, tmp_path):
    assert Path(native.__file__).resolve().is_relative_to(Path(sys.prefix).resolve() / "lib")
    session = core.open_plot_session(dict(recording, cache_dir=str(tmp_path / "cache")))
    times = [1.25, 0.125, 0.75, -0.25, 1.125, 0.25, math.nan, 0.0625]
    keys = [STANDARD, EXTENDED, CHANNEL2, PLAIN, "calc/delta", "bad", STANDARD]
    expected = {
        STANDARD: [10.5, 10, 9.5, None, 11.5, 11, None, 10],
        EXTENDED: [10, 10, 10, None, 10, 10, None, None],
        CHANNEL2: [10, 10, 10, None, 10, 10, None, 10],
    }
    try:
        assert session.info()["pyramid_bytes"] == 0
        assert session.enum_samples(keys, times) == expected
        assert session.info()["pyramid_bytes"] == 0
        assert session.info_for_keys([])["signals"] == []
        assert session.enum_samples([STANDARD], [math.inf, -math.inf]) == {STANDARD: [None, None]}
        with pytest.raises(core.CoreError, match=r"^BAD_CONFIG:.*256.*8"):
            session.enum_samples([STANDARD] * 257, [0])
        with pytest.raises(core.CoreError, match=r"^BAD_CONFIG:.*256.*8"):
            session.enum_samples([STANDARD], [0] * 9)

        assert session.add_signals([STANDARD]) == {"added": 1, "pending": 0}
        bucket, = session.view(0, 0.3, 1)["series"]
        assert (bucket["min"], bucket["max"], bucket["mean"]) == ([10], [11], [10.5])
        assert session.enum_samples([STANDARD], [0.125, 1.25]) == {STANDARD: [10, 10.5]}

        cfg = {"mode": "range", "min": 9.75, "max": 11}
        assert session.set_signal_filter(STANDARD, cfg)["removed"] == 2  # raw -1 and 3 (9.5 and 11.5)
        assert session.enum_samples(keys, times) == dict(
            expected, **{STANDARD: [10.5, 10, None, None, None, 11, None, 10]}
        )
        session.set_signal_filter(STANDARD, None)
        assert session.enum_samples(keys, times) == expected
    finally:
        session.close()
    assert session.enum_samples(keys, times) == {}


def test_static_streaming_and_session_identity(recording, tmp_path):
    expected = {
        STANDARD: (1, STD, "State", STATES),
        EXTENDED: (1, EXT, "State", {0: "ExtendedZero"}),
        CHANNEL2: (2, STD, "State", {0: "ChannelTwoZero"}),
        PLAIN: (1, STD, "State_text", None),
        PLAIN2: (1, STD, "Twin_State_text", None),
    }
    events = []
    cfg = dict(recording, cache_dir=str(tmp_path / "cold"), preview_keys=list(expected))
    session = core.open_plot_session(cfg, events.append)
    try:
        static = by_key(core.series_for_plot(cfg)["series"])
        catalog = by_key(session.info()["signals"])
        subset = by_key(session.info_for_keys([EXTENDED, STANDARD, CHANNEL2])["signals"])
        assert subset == {key: catalog[key] for key in subset}
        assert set(subset) == {STANDARD, EXTENDED, CHANNEL2}
        chunks = [e["partial_preview"] for e in events if e.get("stage") == "preview_chunk"]
        assert chunks, events
        partial = by_key(chunks[-1]["series"])
        for mapping in (static, catalog, partial):
            assert set(mapping) == set(expected)
            for key, (channel, frame_id, sig_name, labels) in expected.items():
                item = mapping[key]
                assert (item["channel"], item["message"], item["frame_id"], item["signal"]) == (
                    channel, "Twin", frame_id, sig_name,
                )
                if labels is not None:
                    assert (item["enum_values"], item["factor"], item["offset"]) == (labels, 0.5, 10)
                elif mapping is not catalog:
                    assert ENUM_FIELDS.isdisjoint(item)
        assert partial[STANDARD]["mean"] == static[STANDARD]["mean"]
        assert session.add_signals(list(expected)) == {"added": len(expected), "pending": 0}
        view = by_key(session.view(0, 1.25, 100)["series"])
        assert {key: row["frame_id"] for key, row in view.items()} == {
            key: row[1] for key, row in expected.items()
        }
    finally:
        session.close()


def test_key_does_not_drift_when_lowest_id_has_no_frames(recording, tmp_path):
    blf = tmp_path / "extended-only.blf"
    write_blf(blf, [(0.0, 1, EXT, 0), (0.5, 1, EXT, 2)])
    cfg = dict(recording, blf_paths=[str(blf)], selected={"1": {"Twin": ["State"]}},
               cache_dir=str(tmp_path / "cache"), preview_keys=[STANDARD, EXTENDED])
    static = by_key(core.series_for_plot(cfg)["series"])
    assert set(static) == {EXTENDED}
    events = []
    session = core.open_plot_session(cfg, events.append)
    try:
        assert session.enum_samples([STANDARD, EXTENDED, CHANNEL2], [0.5]) == {EXTENDED: [11]}
        last = [e["partial_preview"] for e in events if e.get("stage") == "preview_chunk"][-1]
        assert set(by_key(last["series"])) == {EXTENDED}
    finally:
        session.close()


def test_cursor_time_formats_ties_spike_filter_and_io_error(recording, tmp_path):
    blf = tmp_path / "ties.blf"
    write_blf(blf, [(1024, 1, STD, 0), (1024.25, 1, STD, 0), (1024.25, 1, STD, 2),
                    (1024.5, 1, STD, 0), (1024.75, 1, STD, 0)])
    cache = tmp_path / "cache"
    session = core.open_plot_session(dict(recording, blf_paths=[str(blf)], cache_dir=str(cache)))
    try:
        session.add_signals([STANDARD])  # Use the coarse upper bound as well as the raw segment.
        just_before_tie = math.nextafter(0.25, 0.0)
        for mode in ("relative_s", "relative_ms", "absolute"):
            session.set_time_format(mode)
            assert session.enum_samples([STANDARD], [just_before_tie, 0.25, 0, -1e-10, 0.4]) == {
                STANDARD: [10, 11, 10, None, 11],
            }
        session.set_time_format("unix_s")
        t0 = session.info()["t_min"]
        assert session.enum_samples([STANDARD], [t0 + 0.25, t0 + 0.125]) == {STANDARD: [11, 10]}
        session.set_time_format("relative_s")
        spike = {"mode": "spike", "threshold": 0.5}
        assert session.set_signal_filter(STANDARD, spike)["removed"] == 1  # raw 2 (11)
        assert session.enum_samples([STANDARD], [0.4, 0.5]) == {STANDARD: [None, 10]}
        meta, = cache.rglob("meta.json")
        segment, = [m for m in json.loads(meta.read_text())["messages"]
                    if m["channel"] == 1 and m["frame_id"] == STD]
        (meta.parent / segment["file"]).write_bytes(b"")
        with pytest.raises(core.CoreError, match=r"^BLF_PARSE:"):
            session.enum_samples([STANDARD], [0.25])
    finally:
        session.close()


def test_mux_invalid_frame_and_spike_context_limit(tmp_path):
    dbc = tmp_path / "mux.dbc"
    dbc.write_text(
        f'VERSION ""\n\nBO_ {STD} Muxed: 8 Vector__XXX\n'
        ' SG_ Mode M : 0|1@1+ (1,0) [0|1] "" Vector__XXX\n'
        ' SG_ State m1 : 1|7@1+ (1,0) [0|127] "" Vector__XXX\n\n'
        f'VAL_ {STD} State 0 "Zero" 2 "Two" ;\n',
        encoding="utf-8",
    )
    blf = tmp_path / "mux.blf"
    write_blf(blf, [(0, 1, STD, 1), *((t, 1, STD, 0) for t in range(1, 11)), (11, 1, STD, 5)])
    key = "ch1/Muxed/State"
    session = core.open_plot_session(dict(
        blf_paths=[str(blf)], dbc_by_channel={1: str(dbc)}, selected={}, cache_dir=str(tmp_path / "cache"),
    ))
    try:
        assert session.enum_samples([key], [0, 5, 11]) == {key: [0, None, 2]}
        session.set_signal_filter(key, {"mode": "spike", "threshold": 0.5})
        with pytest.raises(core.CoreError, match=r"^BAD_CONFIG:.*8"):
            session.enum_samples([key], [11])
    finally:
        session.close()
