"""Automated tests for headless CLI `slice` min/max envelope downsampling (Roadmap 4.4)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli.main import main as cli_main
from cli.schema import MAX_SLICE_POINTS, SCHEMA_VERSION
from test_dbc_enum_native import STD, recording as recording, write_blf
from test_dbc_enum_session import STANDARD


def test_cli_slice_preserves_spikes_and_enforces_point_cap(tmp_path: Path, capsys):
    # Create a 500-frame BLF with a single-frame spike at frame 250 (raw=120 -> 70V)
    dbc = tmp_path / "spike.dbc"
    dbc.write_text(
        f'VERSION ""\n\nBO_ {STD} Pack: 8 Vector__XXX\n'
        ' SG_ Volt : 0|8@1+ (1,0) [0|255] "V" Vector__XXX\n',
        encoding="utf-8",
    )
    blf = tmp_path / "spike.blf"
    frames = [(i * 0.01, 1, STD, 200 if i == 250 else 50) for i in range(500)]
    write_blf(blf, frames)

    # Request 60 envelope buckets -> single-frame spike (200V) MUST be preserved in max!
    rc = cli_main([
        "slice", "--blf", str(blf), "--dbc", f"1:{dbc}",
        "--signal", "Volt", "--start", "0.0", "--end", "5.0", "--max-points", "60",
    ])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["command"] == "slice"
    assert len(data["t"]) <= 60
    s = data["series"][0]
    assert max(v for v in s["max"] if v is not None) == pytest.approx(200.0)
    assert min(v for v in s["min"] if v is not None) == pytest.approx(50.0)

    # Hard cap prevents unbounded raw dumps even when user requests 10000 points
    rc2 = cli_main([
        "slice", "--blf", str(blf), "--dbc", f"1:{dbc}",
        "--signal", "Volt", "--max-points", "10000",
    ])
    assert rc2 == 0
    data2 = json.loads(capsys.readouterr().out)
    assert data2["window"]["max_points"] == MAX_SLICE_POINTS
    assert len(data2["t"]) <= MAX_SLICE_POINTS


def test_cli_slice_enum_labels_never_guess_mixed_buckets(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]
    # 2 buckets across [0, 1.25] mixes different enum states -> enum_labels must be None for mixed buckets
    rc = cli_main([
        "slice", "--blf", blf, "--dbc", f"1:{dbc1}",
        "--signal", STANDARD, "--start", "0.0", "--end", "1.25", "--max-points", "2",
    ])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    s = data["series"][0]
    assert "enum_labels" in s
    for lo, hi, lbl in zip(s["min"], s["max"], s["enum_labels"]):
        if lo is not None and hi is not None and lo != hi:
            assert lbl is None
