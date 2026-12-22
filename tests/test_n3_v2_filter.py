"""Golden-data tests for Roadmap N3: v2.0 `filter` precise segments & cross-process reuse."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from cli.main import main as cli_main
from cli.schema import ERR_BAD_ARGS, ERR_EXPR_ERROR, ERR_SIGNAL_NOT_FOUND, ERR_STALE_CONTEXT
from cli.v2_context import read_segments_ndjson
from cli.v2_expr_parse import parse_v2_expr_text
from cli.v2_schema import SCHEMA_VERSION_V2
from cli.v2_service import execute_v2_request, execute_v2_safe
from tests.test_n2_v2_inspect import _validate_against_v2_schema, _write_blf_bytes


def _make_n3_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Golden synthetic BLF + DBC with:
    - 1 Hz timestamps t = 0..25 (26 samples)
    - Current (A):
        t = 0..4:    5.0 A
        t = 5..9:   20.0 A  (segment 1: [5, 10), end_inclusive=False, 5 rows)
        t = 10..14:  0.0 A
        t = 15..19: 30.0 A  (segment 2: [15, 20), end_inclusive=False, 5 rows)
        t = 20..24:  2.0 A
        t = 25:     50.0 A  (segment 3: [25, 25], end_inclusive=True, duration=0, 1 row)
    - BMS_Mode (enum 0=Standby, 1=Drive, 2=Charge, 99=unknown):
        t = 0..4:   0 (Standby)
        t = 5..14:  1 (Drive)
        t = 15..19: 2 (Charge)
        t = 20..24: 99 (unknown code -> comparison with "Drive" must be unknown, NOT true!)
        t = 25:     1 (Drive)
    """
    dbc_path = tmp_path / "n3_bms.dbc"
    dbc_path.write_text(
        'VERSION ""\n'
        "NS_ :\n"
        "BS_:\n"
        "BU_: BMS\n"
        "BO_ 256 BMS_Main: 8 BMS\n"
        ' SG_ Current : 0|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        ' SG_ Voltage : 16|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n'
        ' SG_ BMS_Mode : 32|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        'VAL_ 256 BMS_Mode 0 "Standby" 1 "Drive" 2 "Charge" ;\n',
        encoding="utf-8",
    )

    frames: list[tuple[float, int, int, bytes]] = []
    for t in range(26):
        if 5 <= t <= 9:
            cur, mode = 20.0, 1
        elif 10 <= t <= 14:
            cur, mode = 0.0, 1
        elif 15 <= t <= 19:
            cur, mode = 30.0, 2
        elif 20 <= t <= 24:
            cur, mode = 2.0, 99
        elif t == 25:
            cur, mode = 50.0, 1
        else:
            cur, mode = 5.0, 0
        c_raw = int(round(cur / 0.1))
        v_raw = int(round((400.0 + t * 0.5) / 0.1))
        data = struct.pack("<hHB3x", c_raw, v_raw, mode)
        frames.append((float(t), 1, 256, data))

    blf_path = tmp_path / "n3_golden.blf"
    _write_blf_bytes(blf_path, frames)
    return blf_path, dbc_path


def test_v2_filter_golden_segments_enum_and_boundaries(tmp_path: Path):
    blf_path, dbc_path = _make_n3_fixture(tmp_path)
    ws = tmp_path / "ws"
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # 1. Numeric condition: Current > 10 -> 3 segments: [5,10), [15,20), [25,25]
    req = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "filter",
        "context": {"source": src, "window": {"time_format": "relative_s", "start": 0, "end": 25}},
        "params": {
            "condition": {
                "op": "call",
                "fn": "gt",
                "args": [{"op": "var", "key": "ch1/BMS_Main/Current"}, {"op": "const", "value": 10}],
            }
        },
        "workspace": str(ws),
    }
    _validate_against_v2_schema(req, "FilterRequest")
    res = execute_v2_request(req)
    _validate_against_v2_schema(res, "FilterResponse")

    assert res["ok"] is True
    assert res["total_matched"] == 3
    assert res["returned"] == 3
    assert res["truncated"] is False
    assert res["data"]["matched_rows"] == 11  # 5 + 5 + 1
    segs = res["data"]["segments"]
    assert segs[0] == {"start": 5.0, "end": 10.0, "duration": 5.0, "end_inclusive": False}
    assert segs[1] == {"start": 15.0, "end": 20.0, "duration": 5.0, "end_inclusive": False}
    assert segs[2] == {"start": 25.0, "end": 25.0, "duration": 0.0, "end_inclusive": True}

    # Verify full NDJSON segments persisted in manifest
    ref1 = res["data"]["context_ref"]
    manifest = json.loads(Path(ref1["path"]).read_text(encoding="utf-8"))
    _validate_against_v2_schema(manifest, "ContextManifest")
    ndjson_segs = read_segments_ndjson(manifest["segments"])
    assert len(ndjson_segs) == 3

    # 2. Chained filter on ref1 with enum text comparison: BMS_Mode == "Drive"
    # Only t=5..9 and t=25 are Drive inside ref1 (t=15..19 is Charge, t=20..24 unknown!)
    res2 = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"ref": ref1},
        "params": {
            "condition": parse_v2_expr_text('BMS_Mode == "Drive"'),
        },
        "workspace": str(ws),
    })
    _validate_against_v2_schema(res2, "FilterResponse")
    assert res2["data"]["matched_rows"] == 6  # t=5..9 (5) + t=25 (1)
    assert res2["total_matched"] == 2
    # Note: inside parent segment [5, 10), t=9 is the last sample inside that segment -> end=9, end_inclusive=True
    assert res2["data"]["segments"][0]["start"] == 5.0
    assert res2["data"]["segments"][0]["end"] == 9.0
    assert res2["data"]["segments"][0]["end_inclusive"] is True
    assert res2["data"]["segments"][1] == {"start": 25.0, "end": 25.0, "duration": 0.0, "end_inclusive": True}

    # 3. Unknown enum code (99 at t=20..24) must evaluate to unknown, NOT match `ne("Drive")`!
    res_ne = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"source": src, "window": {"time_format": "relative_s", "start": 20, "end": 24}},
        "params": {"condition": parse_v2_expr_text('BMS_Mode != "Drive"')},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(res_ne, "FilterResponse")
    assert res_ne["data"]["matched_rows"] == 0
    assert res_ne["data"]["segments"] == []
    assert res_ne["total_matched"] == 0


def test_v2_filter_absolute_window_pagination_and_cross_process_cli(tmp_path: Path, capsys):
    blf_path, dbc_path = _make_n3_fixture(tmp_path)
    ws = tmp_path / "cli_ws"

    # First process via real subprocess: CLI filter with pagination limit=1 (full 3 segments still persisted!)
    proc1 = subprocess.run(
        [
            sys.executable, "-m", "cli", "filter",
            "--blf", str(blf_path),
            "--dbc", f"1:{dbc_path}",
            "--condition", "Current > 10",
            "--limit", "1",
            "--workspace", str(ws),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc1.returncode == 0, proc1.stderr or proc1.stdout
    out1 = json.loads(proc1.stdout)
    _validate_against_v2_schema(out1, "FilterResponse")
    assert out1["total_matched"] == 3
    assert out1["returned"] == 1
    assert out1["truncated"] is True
    ref1 = out1["data"]["context_ref"]

    # Second separate process reuses context_ref (proving truncated display does NOT truncate persisted selection!)
    proc2 = subprocess.run(
        [
            sys.executable, "-m", "cli", "filter",
            "--ref-id", ref1["id"],
            "--ref-path", ref1["path"],
            "--condition", 'BMS_Mode == "Charge"',
            "--workspace", str(ws),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr or proc2.stdout
    out2 = json.loads(proc2.stdout)
    _validate_against_v2_schema(out2, "FilterResponse")
    assert out2["total_matched"] == 1
    assert out2["data"]["matched_rows"] == 5  # t=15..19 from segment 2 (even though proc1 returned only segment 1!)
    assert out2["data"]["segments"][0]["start"] == 15.0

    # Absolute wall-clock window test (SYSTEMTIME (2026, 1, dow=4, day=1, 0, 0, 0, 0) -> 2026-01-01 00:00:00)
    res_abs = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {
            "source": {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}},
            "window": {
                "time_format": "absolute",
                "start": "2026-01-01 00:00:05",
                "end": "2026-01-01 00:00:09",
            },
        },
        "params": {},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(res_abs, "FilterResponse")
    assert res_abs["origin"]["has_wall_clock"] is True
    assert res_abs["data"]["matched_rows"] == 5
    assert res_abs["data"]["segments"][0]["start"] == pytest.approx(5.0, abs=1e-4)
    assert res_abs["data"]["segments"][0]["end"] == pytest.approx(9.0, abs=1e-4)


def test_v2_filter_empty_and_error_cases(tmp_path: Path):
    blf_path, dbc_path = _make_n3_fixture(tmp_path)
    ws = tmp_path / "err_ws"
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # 1. Valid query with 0 hits -> ok=True, empty segments, valid context_ref
    res_empty = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"source": src},
        "params": {"condition": parse_v2_expr_text("Current > 9999")},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(res_empty, "FilterResponse")
    assert res_empty["ok"] is True
    assert res_empty["data"]["segments"] == []
    assert res_empty["data"]["matched_rows"] == 0

    # 2. Unknown enum label -> EXPR_ERROR (exit 6)
    err_enum, rc_enum = execute_v2_safe({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"source": src},
        "params": {"condition": parse_v2_expr_text('BMS_Mode == "NonExistentState"')},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(err_enum, "ErrorResponse")
    assert rc_enum == 6
    assert err_enum["error"]["code"] == ERR_EXPR_ERROR

    # 3. Unknown signal -> SIGNAL_NOT_FOUND (exit 5)
    err_sig, rc_sig = execute_v2_safe({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"source": src},
        "params": {"condition": parse_v2_expr_text("NoSuchSignal > 0")},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(err_sig, "ErrorResponse")
    assert rc_sig == 5
    assert err_sig["error"]["code"] == ERR_SIGNAL_NOT_FOUND

    # 4. Inverted window -> BAD_ARGS (exit 2)
    err_win, rc_win = execute_v2_safe({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"source": src, "window": {"time_format": "relative_s", "start": 20, "end": 10}},
        "params": {},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(err_win, "ErrorResponse")
    assert rc_win == 2
    assert err_win["error"]["code"] == ERR_BAD_ARGS

    # 5. Stale context ref -> STALE_CONTEXT (exit 9)
    ref = res_empty["data"]["context_ref"]
    dbc_path.write_text(dbc_path.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    err_stale, rc_stale = execute_v2_safe({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"ref": ref},
        "params": {},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(err_stale, "ErrorResponse")
    assert rc_stale == 9
    assert err_stale["error"]["code"] == ERR_STALE_CONTEXT
