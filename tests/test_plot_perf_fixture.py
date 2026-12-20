"""Independent small-fixture checks through python-can and the native reader."""
import hashlib
import json

import can
import fast_blf_core

from make_plot_perf_fixture import generate


def unpack(message, word):
    return int.from_bytes(message.data[word * 2:word * 2 + 2], "little", signed=True)


def test_stream_fixture_roundtrip(tmp_path):
    out_dir = tmp_path / "fixture"
    meta = generate(out_dir, 64)
    blf = out_dir / "plot_perf.blf"
    dbc = out_dir / "plot_perf.dbc"
    manifest = json.loads((out_dir / "manifest.json").read_text())
    assert meta == manifest
    assert meta["frame_count"] == 384
    assert meta["epoch_utc_s"] == 1_704_067_200
    assert meta["channels"] == [1] and meta["input_channel"] == 0
    assert len(meta["catalog"]) == 6
    assert sum(len(message["signals"]) for message in meta["catalog"]) == 24
    assert len(meta["spikes"]) == 24

    for path, key in ((blf, "blf"), (dbc, "dbc")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert meta["sha256"][key] == digest
    dbc_text = dbc.read_text()
    assert dbc_text.count(" SG_ ") == 24
    frames = list(can.BLFReader(str(blf)))
    assert len(frames) == 384
    assert [frame.arbitration_id for frame in frames[:6]] == list(range(0x180, 0x186))
    assert all(len(frame.data) == 8 for frame in frames)

    # The BLF header stores time at millisecond resolution and python-can
    # exposes floats, so compare integer microseconds relative to first sample.
    base_time = frames[0].timestamp
    observed_us = [round((frame.timestamp - base_time) * 1_000_000) for frame in frames]
    frame_offsets_us = (0, 1666, 3333, 5000, 6666, 8333)
    expected_us = [tick * 10_000 + frame_offsets_us[msg]
                   for tick in range(64) for msg in range(6)]
    assert observed_us == expected_us
    assert meta["sample_extent_us"] == [0, expected_us[-1]]
    assert meta["duration_us"] == expected_us[-1]

    # Independent fixed oracle: four offsets and raw values, for every base
    # Voltage/Current signal. Check the event and each adjacent sample.
    schedules = {"Voltage": ((12, 30000), (25, -30000)),
                 "Current": ((38, 30000), (51, -30000))}
    declared = {(item["message"], item["signal"], item["kind"]): item for item in meta["spikes"]}
    assert len(declared) == 24
    for message_index in range(6):
        message_name = f"Message_{0x180 + message_index:03X}"
        for signal_name, events in schedules.items():
            word = ("Voltage", "Current").index(signal_name)
            for kind, (tick, raw) in zip(("max", "min"), events):
                item = declared[(message_name, signal_name, kind)]
                rel_us = tick * 10_000 + frame_offsets_us[message_index]
                assert item["key"] == f"ch1/{message_name}/{signal_name}"
                assert (item["tick"], item["relative_us"], item["raw"]) == (tick, rel_us, raw)
                assert (item["value"], item["unit"]) == (raw * (0.01 if word == 0 else 0.001), "V" if word == 0 else "A")
                index = tick * 6 + message_index
                assert unpack(frames[index], word) == raw
                for neighbor_tick in (tick - 1, tick + 1):
                    neighbor = frames[neighbor_tick * 6 + message_index]
                    baseline = ((neighbor_tick * 17 + message_index * 997 + word * 313) % 12001) - 6000
                    assert unpack(neighbor, word) == baseline
    for tick in range(64):
        for message_index in range(6):
            frame = frames[tick * 6 + message_index]
            for word in range(4):
                if word < 2 and tick in {12, 25, 38, 51}:
                    continue
                baseline = ((tick * 17 + message_index * 997 + word * 313) % 12001) - 6000
                assert unpack(frame, word) == baseline

    native = fast_blf_core.series_for_plot(dict(
        blf_paths=[str(blf)], dbc_by_channel={1: str(dbc)}, selected={},
        time_format="relative_s", buckets=100,
    ))
    assert native["ok"] and not native["errors"] and not native["dbc_errors"], native
    series = native["series"]
    assert len(series) == 24
    assert {(item["message"], item["signal"]) for item in series} == {
        (message["name"], signal["name"])
        for message in meta["catalog"] for signal in message["signals"]
    }
    voltage = next(item for item in series if item["message"] == "Message_180" and item["signal"] == "Voltage")
    current = next(item for item in series if item["message"] == "Message_180" and item["signal"] == "Current")
    assert voltage["vmin"] == -300 and voltage["vmax"] == 300
    assert current["vmin"] == -30 and current["vmax"] == 30
