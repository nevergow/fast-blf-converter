"""Comprehensive tests for Roadmap N2: shared v2 service, context manifest, and low-token inspect."""
from __future__ import annotations

import io
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cli.main import main as cli_main
from cli.schema import (
    ERR_BAD_ARGS,
    ERR_DBC_ERROR,
    ERR_FILE_NOT_FOUND,
    ERR_LIMIT_EXCEEDED,
    ERR_STALE_CONTEXT,
    ERR_UNSUPPORTED,
    SCHEMA_VERSION,
)
from cli.v2_context import load_context_manifest, save_context_manifest
from cli.v2_schema import (
    MAX_RESPONSE_BYTES,
    SCHEMA_VERSION_V2,
    enforce_response_budget,
    make_origin,
    parse_window_to_relative_s,
)
from cli.v2_service import execute_v2_request, execute_v2_safe

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "docs" / "schemas" / "ai_interface_v2.schema.json"


def _validate_against_v2_schema(instance: dict, def_name: str) -> None:
    """Validate an object against `$defs/<def_name>` in ai_interface_v2.schema.json when jsonschema is present."""
    try:
        import jsonschema
    except ImportError:
        return
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"}
    jsonschema.Draft202012Validator(sub).validate(instance)


def _write_blf_bytes(path: Path, frames: list[tuple[float, int, int, bytes]]) -> None:
    """Write a minimal valid Vector BLF (uncompressed LOG_CONTAINER with V1 CAN_MESSAGE objects)."""
    payload = bytearray()
    for t, channel, frame_id, data in sorted(frames, key=lambda x: x[0]):
        payload += struct.pack("<4sHHII", b"LOBJ", 32, 1, 48, 1)
        payload += struct.pack("<IHHQ", 2, 0, 0, round(t * 1_000_000_000))
        payload += struct.pack("<HBBI8s", channel, 0, len(data), frame_id, data.ljust(8, b"\x00")[:8])
    container = struct.pack("<4sHHIIH6xI4x", b"LOBJ", 16, 1, 32 + len(payload), 10, 0, len(payload))
    date = (2026, 1, 4, 1, 0, 0, 0, 0)
    header = struct.pack(
        "<4sI8B2Q2I16H",
        b"LOGG",
        144,
        5,
        0,
        0,
        0,
        2,
        6,
        8,
        1,
        144 + len(container) + len(payload),
        144 + 32 + len(payload),
        len(frames),
        0,
        *date,
        *date,
    )
    path.write_bytes(header.ljust(144, b"\0") + container + payload)


def _make_n2_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a rich synthetic BLF + DBC covering:
    - 12 cell voltage signals across 3 observed messages (foldable count=12, message_count=3)
    - 2 temp signals (count=2 -> NOT folded)
    - Unit case-sensitivity ('V' vs 'v' vs ' V ' trimmed)
    - Unobserved DBC message (has_data=False)
    - CM_ SG_ signal comments (short + >512 chars)
    - VAL_ enum tables (normal + >64 entries for enum_truncated)
    """
    lines = [
        'VERSION ""',
        "NS_ :",
        "BS_:",
        "BU_: BMS",
        "",
    ]
    # 3 observed messages with 4 Cell_V_k signals each (total 12, unit "V" / " V " trimmed)
    idx = 1
    for m_idx in range(1, 4):
        msg_id = 0x100 + m_idx
        lines.append(f"BO_ {msg_id} Cells{m_idx:02d}: 8 BMS")
        for s_idx in range(4):
            unit = " V " if idx == 1 else "V"
            lines.append(f' SG_ Cell_V_{idx} : {s_idx * 16}|16@1+ (0.001,0) [0|5] "{unit}" Vector__XXX')
            idx += 1
        lines.append("")

    # Case-sensitive unit test: 3 signals with lowercase "v" -> separate group from "V"
    lines.append("BO_ 272 LowerUnitMsg: 8 BMS")
    for k in range(1, 4):
        lines.append(f' SG_ Cell_V_{k + 100} : {(k - 1) * 16}|16@1+ (0.001,0) [0|5] "v" Vector__XXX')
    lines.append("")

    # 2 Temp signals (count < 3 -> NOT folded) + no-digit signal + Enum signal + BigEnum signal
    lines.append("BO_ 288 PackStatus: 8 BMS")
    lines.append(' SG_ Pack_T_1 : 0|8@1+ (1,-40) [-40|215] "degC" Vector__XXX')
    lines.append(' SG_ Pack_T_2 : 8|8@1+ (1,-40) [-40|215] "degC" Vector__XXX')
    lines.append(' SG_ PackCurrent : 16|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX')
    lines.append(' SG_ BMS_Mode : 32|8@1+ (1,0) [0|255] "" Vector__XXX')
    lines.append(' SG_ FaultCode : 40|8@1+ (1,0) [0|255] "" Vector__XXX')
    lines.append("")

    # Unobserved message (0 frames in BLF -> has_data=False)
    lines.append("BO_ 512 UnobservedDiag: 8 BMS")
    lines.append(' SG_ Diag_Flag : 0|8@1+ (1,0) [0|255] "" Vector__XXX')
    lines.append(' SG_ Diag_Counter : 8|16@1+ (1,0) [0|65535] "" Vector__XXX')
    lines.append("")

    # Comments: short + >512 chars
    long_comment = "L" * 600
    lines.append('CM_ SG_ 288 PackCurrent "Pack bus current (positive = discharge)";')
    lines.append(f'CM_ SG_ 288 BMS_Mode "{long_comment}";')
    lines.append('CM_ SG_ 512 Diag_Flag "Diagnostic flag from unobserved message";')

    # VAL_ enums: small + >64 entries
    lines.append('VAL_ 288 BMS_Mode 0 "Standby" 1 "Drive" 2 "Charge" ;')
    big_pairs = " ".join(f'{i} "Fault_{i}"' for i in range(70))
    lines.append(f"VAL_ 288 FaultCode {big_pairs} ;")

    dbc_path = tmp_path / "n2_bms.dbc"
    dbc_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Write BLF frames for 0x101..0x103, 0x110 (272), 0x120 (288), leaving 0x200 (512) unobserved.
    blf_path = tmp_path / "n2_run.blf"
    frame_rows = [
        (0.0, 1, 0x101, struct.pack("<HHHH", 3300, 3310, 3320, 3330)),
        (0.1, 1, 0x102, struct.pack("<HHHH", 3340, 3350, 3360, 3370)),
        (0.2, 1, 0x103, struct.pack("<HHHH", 3380, 3390, 3400, 3410)),
        (0.3, 1, 0x110, struct.pack("<HHHH", 3200, 3210, 3220, 0)),
        (0.5, 1, 0x120, struct.pack("<BBhBBH", 65, 66, 150, 1, 5, 0)),
        (1.0, 1, 0x120, struct.pack("<BBhBBH", 66, 67, 200, 2, 7, 0)),
    ]
    _write_blf_bytes(blf_path, frame_rows)
    return blf_path, dbc_path


def test_v2_inspect_directory_folding_and_full_catalog(tmp_path: Path):
    blf_path, dbc_path = _make_n2_fixture(tmp_path)
    req = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "inspect",
        "context": {
            "source": {
                "blf_paths": [str(blf_path)],
                "dbc_by_channel": {"1": str(dbc_path)},
            }
        },
        "params": {},
    }
    _validate_against_v2_schema(req, "InspectRequest")
    res = execute_v2_request(req)
    _validate_against_v2_schema(res, "InspectResponse")

    assert res["ok"] is True
    assert res["schema_version"] == "2.0"
    assert res["command"] == "inspect"
    data = res["data"]
    assert data["mode"] == "directory"

    ov = data["overview"]
    assert ov["file_count"] == 1
    assert ov["total_frames"] == 6
    assert ov["channels"] == [1]
    assert ov["start"] == 0.0
    assert ov["end"] == pytest.approx(1.0, abs=1e-4)
    # 12 Cell_V ("V") + 3 Cell_V ("v") + 5 PackStatus + 2 UnobservedDiag = 22 total, 20 active
    assert ov["total_signals"] == 22
    assert ov["active_signals"] == 20
    assert res["total_matched"] == 22
    assert res["truncated"] is False

    groups = [e for e in data["directory"] if e["kind"] == "group"]
    singles = [e for e in data["directory"] if e["kind"] == "signal"]

    # Two separate groups because "V" (trimmed from " V ") != "v" (case-sensitive)
    by_unit = {g["unit"]: g for g in groups}
    assert set(by_unit.keys()) == {"V", "v"}
    g_upper = by_unit["V"]
    assert g_upper["template"] == "Cell_V_{N}"
    assert g_upper["count"] == 12
    assert g_upper["message_count"] == 3
    assert g_upper["number_ranges"] == [{"position": 1, "min": "1", "max": "12"}]
    assert g_upper["example"] == "Cell_V_1"
    assert g_upper["example_key"] == "ch1/Cells01/Cell_V_1"

    g_lower = by_unit["v"]
    assert g_lower["count"] == 3
    assert g_lower["message_count"] == 1
    assert g_lower["number_ranges"] == [{"position": 1, "min": "101", "max": "103"}]

    # Pack_T_1 and Pack_T_2 (count=2 < 3) remain standalone signals
    single_names = {s["name"] for s in singles}
    assert {"Pack_T_1", "Pack_T_2", "PackCurrent", "BMS_Mode", "FaultCode", "Diag_Flag", "Diag_Counter"} == single_names
    assert data["directory_total_entries"] == 2 + 7
    assert res["returned"] == 9


def test_v2_inspect_filters_fields_pagination_and_truncation(tmp_path: Path):
    blf_path, dbc_path = _make_n2_fixture(tmp_path)
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # 1. --has-data excludes UnobservedDiag signals
    res_active = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"has_data": True, "limit": 200},
    })
    _validate_against_v2_schema(res_active, "InspectResponse")
    assert res_active["data"]["mode"] == "signals"
    assert res_active["total_matched"] == 20
    assert res_active["returned"] == 20
    assert res_active["truncated"] is False
    # Default fields: key + name, unit, message (no comment/enum_values)
    first_row = res_active["data"]["signals"][0]
    assert set(first_row.keys()) == {"key", "name", "unit", "message"}

    # 2. --glob '*' lists all 22 signals including unobserved, with pagination
    page1 = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"glob": "*", "limit": 5, "offset": 0, "fields": ["name", "has_data"]},
    })
    page2 = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"glob": "*", "limit": 5, "offset": 5, "fields": ["name", "has_data"]},
    })
    _validate_against_v2_schema(page1, "InspectResponse")
    assert page1["total_matched"] == 22
    assert page1["returned"] == 5
    assert page1["truncated"] is True
    assert {r["key"] for r in page1["data"]["signals"]}.isdisjoint({r["key"] for r in page2["data"]["signals"]})

    # 3. --message exact match + on-demand comment & enum_values (and truncation flags)
    res_msg = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {
            "message": "PackStatus",
            "fields": ["name", "unit", "channel", "frame_id", "has_data", "comment", "enum_values"],
        },
    })
    _validate_against_v2_schema(res_msg, "InspectResponse")
    by_name = {r["name"]: r for r in res_msg["data"]["signals"]}
    assert by_name["PackCurrent"]["comment"] == "Pack bus current (positive = discharge)"
    assert by_name["PackCurrent"]["channel"] == 1
    assert by_name["PackCurrent"]["frame_id"] == "0x120"
    assert by_name["PackCurrent"]["has_data"] is True
    assert len(by_name["BMS_Mode"]["comment"]) == 512
    assert by_name["BMS_Mode"]["enum_values"] == {"0": "Standby", "1": "Drive", "2": "Charge"}
    assert len(by_name["FaultCode"]["enum_values"]) == 64
    assert by_name["FaultCode"]["enum_truncated"] is True
    assert res_msg["truncated"] is True  # item-level truncation propagates to top-level

    # 4. --regex (linear-time Rust regex) + --query ANDed
    res_rx = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"regex": r"^Cell_V_1[0-2]$", "query": "Cells03"},
    })
    _validate_against_v2_schema(res_rx, "InspectResponse")
    assert [r["name"] for r in res_rx["data"]["signals"]] == ["Cell_V_10", "Cell_V_11", "Cell_V_12"]

    # 5. Invalid regex returns structured BAD_ARGS
    err_rx, rc_rx = execute_v2_safe({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"regex": "[unclosed"},
    })
    _validate_against_v2_schema(err_rx, "ErrorResponse")
    assert rc_rx == 2
    assert err_rx["ok"] is False
    assert err_rx["error"]["code"] == ERR_BAD_ARGS


def test_v2_context_manifest_persistence_and_staleness(tmp_path: Path):
    blf_path, dbc_path = _make_n2_fixture(tmp_path)
    ws = tmp_path / ".fblf-ai"
    from cli.v2_context import compute_source_identity

    ident = compute_source_identity([str(blf_path)], {1: str(dbc_path)})
    assert len(ident) == 64
    ref = save_context_manifest(
        prefix="inspect",
        blf_paths=[str(blf_path)],
        dbc_by_channel={1: str(dbc_path)},
        source_identity=ident,
        origin=make_origin(1760000000.0, has_wall_clock=True),
        workspace=str(ws),
        segments=[{"start": 0.0, "end": 0.5, "duration": 0.5, "end_inclusive": True}],
    )
    manifest_obj = json.loads(Path(ref["path"]).read_text(encoding="utf-8"))
    _validate_against_v2_schema(manifest_obj, "ContextManifest")

    # Reuse context ref in inspect
    res = execute_v2_request({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"ref": ref},
        "params": {"message": "UnobservedDiag", "fields": ["name", "has_data", "comment"]},
    })
    _validate_against_v2_schema(res, "InspectResponse")
    assert res["total_matched"] == 2
    assert all(r["has_data"] is False for r in res["data"]["signals"])

    # Mutate DBC -> must fail with STALE_CONTEXT (exit code 9)
    dbc_path.write_text(dbc_path.read_text(encoding="utf-8") + "\n// modified\n", encoding="utf-8")
    err_stale, rc_stale = execute_v2_safe({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"ref": ref},
        "params": {},
    })
    _validate_against_v2_schema(err_stale, "ErrorResponse")
    assert rc_stale == 9
    assert err_stale["error"]["code"] == ERR_STALE_CONTEXT


def test_v2_cli_flags_request_file_stdin_parse_error_and_v1_compat(tmp_path: Path, capsys, monkeypatch):
    blf_path, dbc_path = _make_n2_fixture(tmp_path)

    # 1. CLI v2 via flags
    rc = cli_main([
        "inspect",
        "--schema-version", "2.0",
        "--blf", str(blf_path),
        "--dbc", f"1:{dbc_path}",
        "--glob", "Pack_*",
        "--fields", "name,unit",
        "--fields", "has_data",
    ])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert "\n" not in out
    payload = json.loads(out)
    _validate_against_v2_schema(payload, "InspectResponse")
    assert payload["schema_version"] == "2.0"
    assert payload["total_matched"] == 2

    # 2. CLI v2 via --request file
    req_file = tmp_path / "req.json"
    req_file.write_text(json.dumps({
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}},
        "params": {"limit": 3},
    }), encoding="utf-8")
    rc_req = cli_main(["inspect", "--schema-version", "2.0", "--request", str(req_file)])
    assert rc_req == 0
    p_req = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(p_req, "InspectResponse")
    assert p_req["returned"] == 3
    assert p_req["truncated"] is True

    # 3. CLI v2 via --request - (stdin)
    monkeypatch.setattr(sys, "stdin", io.StringIO(req_file.read_text(encoding="utf-8")))
    rc_stdin = cli_main(["inspect", "--schema-version", "2.0", "--request", "-"])
    assert rc_stdin == 0
    p_stdin = json.loads(capsys.readouterr().out)
    assert p_stdin["data"]["mode"] == "directory"

    # 4. Mutual exclusion: --request + --blf -> structured v2 BAD_ARGS (exit 2)
    rc_conflict = cli_main(["inspect", "--schema-version", "2.0", "--request", str(req_file), "--blf", str(blf_path)])
    assert rc_conflict == 2
    p_conf = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(p_conf, "ErrorResponse")
    assert p_conf["error"]["code"] == ERR_BAD_ARGS

    # 5. CLI v2 argparse error emits structured JSON instead of raw stderr text
    rc_bad = cli_main(["inspect", "--schema-version", "2.0", "--unknown-v2-flag"])
    assert rc_bad == 2
    p_bad = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(p_bad, "ErrorResponse")
    assert p_bad["schema_version"] == "2.0"
    assert p_bad["error"]["code"] == ERR_BAD_ARGS

    # 6. v1 compatibility preserved when --schema-version omitted
    rc_v1 = cli_main(["inspect", "--blf", str(blf_path), "--dbc", f"1:{dbc_path}"])
    assert rc_v1 == 0
    p_v1 = json.loads(capsys.readouterr().out)
    assert p_v1["schema_version"] == SCHEMA_VERSION
    assert "summary" in p_v1 and "data" not in p_v1


def test_v2_budget_enforcement_and_time_origin_parsing():
    # Pageable budget trims complete items and sets truncated=True
    big_items = [{"key": f"ch1/M/S_{i}", "name": f"S_{i}", "comment": "x" * 400} for i in range(300)]
    payload = {
        "ok": True,
        "schema_version": "2.0",
        "command": "inspect",
        "origin": make_origin(None, has_wall_clock=False),
        "data": {"signals": big_items},
        "total_matched": len(big_items),
        "returned": len(big_items),
        "truncated": False,
        "warnings": [],
    }
    trimmed = enforce_response_budget(payload, items_path=("data", "signals"), max_bytes=8192)
    assert trimmed["truncated"] is True
    assert 0 < trimmed["returned"] < len(big_items)
    assert len(trimmed["data"]["signals"]) == trimmed["returned"]
    assert len(json.dumps(trimmed, separators=(",", ":")).encode("utf-8")) <= 8192

    # Non-pageable oversized payload raises LIMIT_EXCEEDED
    with pytest.raises(Exception) as exc_info:
        enforce_response_budget({"blob": "a" * (MAX_RESPONSE_BYTES + 100)}, items_path=None)
    assert getattr(exc_info.value, "code", None) == ERR_LIMIT_EXCEEDED

    # Window conversion: relative_s, relative_ms, unix_s, absolute, and no-wall-clock rejection
    wall_origin = make_origin(1760000000.0, has_wall_clock=True)
    assert parse_window_to_relative_s({"time_format": "relative_ms", "start": 500, "end": 2500}, wall_origin) == (0.5, 2.5)
    assert parse_window_to_relative_s({"time_format": "unix_s", "start": 1760000010, "end": 1760000020}, wall_origin) == (10.0, 20.0)

    no_wall = make_origin(None, has_wall_clock=False)
    with pytest.raises(Exception) as exc_nw:
        parse_window_to_relative_s({"time_format": "absolute", "start": "2025-10-09 00:00:00"}, no_wall)
    assert getattr(exc_nw.value, "code", None) == ERR_BAD_ARGS

    # Unsupported schema_version returns UNSUPPORTED (exit 11)
    err_u, rc_u = execute_v2_safe({
        "schema_version": "9.9",
        "command": "inspect",
        "context": {"source": {"blf_paths": [str(SCHEMA_PATH)]}},
        "params": {},
    })
    assert rc_u == 11
    assert err_u["error"]["code"] == ERR_UNSUPPORTED
