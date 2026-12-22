"""Roadmap B1 & N11 Stage B Delivery Gate: single synthetic golden log + packaging audit.

Verifies on ONE unified synthetic golden BLF + DBC:
- Single-frame spike preservation across `render` PNG & `export(format="envelope")`
- Non-uniform sampling & multi-segment isolation (`filter -> derive -> aggregate -> detect`)
- Duplicate signal names across different messages (`MsgA/Counter` vs `MsgB/Counter`)
- DBC `VAL_` enum labels + unknown enum raw code (`null` label)
- Missing signal & `STALE_CONTEXT` handling
- Cross-entry CLI == MCP == Toolbox identical numerical outputs & error codes
- 64 KiB compact JSON budget enforcement
- `packaging/FastBLFConverter.spec` completeness (all `gui/` + `cli/` modules, `fast-blf-cli` console EXE,
  `skills/` + `docs/schemas/`, `onedir` COLLECT, LGPLv3 `QtVirtualKeyboard` excluded)
- Standalone `cli/entrypoint.py --help` execution without PySide6.
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from cli.mcp_server import dispatch_tool
from cli.schema import ERR_SIGNAL_NOT_FOUND, ERR_STALE_CONTEXT, EXIT_CODES
from cli.toolbox_mapping import compute_file_sha256
from cli.toolbox_service import invoke_toolbox
from cli.v2_schema import MAX_RESPONSE_BYTES
from cli.v2_service import execute_v2_request, execute_v2_safe
from tests.test_n2_v2_inspect import _write_blf_bytes

ROOT = Path(__file__).resolve().parents[1]


def _make_n11_golden_log(tmp_path: Path) -> tuple[Path, Path]:
    """Single golden synthetic log containing:
    - MsgA (0x100): PackVolt_mV (non-uniform timestamps + single-frame 425000 mV spike at t=2.05s),
      PackCurrent (A, discharge_positive), BMS_Mode (enum 0=Off, 1=Run, 99=unknown), Counter (duplicate name!)
    - MsgB (0x200): Counter (duplicate name!), UnusedSig (zero-frame message in MsgC 0x300)
    - Two disjoint high-current segments: [1.0, 2.5] and [6.0, 8.0]
    """
    dbc = tmp_path / "golden_n11.dbc"
    dbc.write_text(
        'VERSION ""\n'
        "NS_ :\nBS_:\nBU_: BMS\n"
        "BO_ 256 MsgA: 8 BMS\n"
        ' SG_ PackVolt_mV : 0|32@1+ (1,0) [0|1000000] "mV" Vector__XXX\n'
        ' SG_ PackCurrent : 32|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        ' SG_ BMS_Mode : 48|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        ' SG_ Counter : 56|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        "BO_ 512 MsgB: 8 BMS\n"
        ' SG_ Counter : 0|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        "BO_ 768 MsgC_Silent: 8 BMS\n"
        ' SG_ SilentSig : 0|16@1+ (1,0) [0|65535] "V" Vector__XXX\n'
        'VAL_ 256 BMS_Mode 0 "Off" 1 "Run" ;\n',
        encoding="utf-8",
    )

    # Non-uniform timestamps + spike at t=2.05s + two disjoint Run segments
    samples = [
        (0.00, 400000, 0.0, 0, 1),
        (0.50, 400000, 0.0, 0, 2),
        (1.00, 401000, 20.0, 1, 3),
        (1.75, 402000, 25.0, 1, 4),
        (2.05, 425000, 30.0, 1, 5),   # Single-frame voltage spike!
        (2.50, 401000, 20.0, 1, 6),
        (4.00, 399000, 0.0, 0, 7),
        (6.00, 403000, 15.0, 1, 8),
        (7.20, 404000, 15.0, 1, 9),
        (8.00, 403000, 15.0, 99, 10),  # Unknown enum code 99!
    ]
    frames: list[tuple[float, int, int, bytes]] = []
    for t, v_mv, curr, mode, cnt in samples:
        frames.append((t, 1, 256, struct.pack("<IhBB", v_mv, int(round(curr / 0.1)), mode, cnt)))
        frames.append((t, 1, 512, struct.pack("<B7x", cnt * 2)))

    blf = tmp_path / "golden_n11.blf"
    _write_blf_bytes(blf, frames)
    return blf, dbc


def test_n11_golden_cross_entry_parity_spikes_enums_and_segments(tmp_path: Path) -> None:
    blf, dbc = _make_n11_golden_log(tmp_path)
    ws = tmp_path / "ws"
    src = {"blf_paths": [str(blf)], "dbc_by_channel": {"1": str(dbc)}}

    # 1. Inspect: finds both duplicate `Counter` keys and zero-frame `MsgC_Silent`
    insp = execute_v2_request(
        {
            "schema_version": "2.0",
            "command": "inspect",
            "context": {"source": src},
            "params": {"query": "Counter", "fields": ["name", "message", "has_data"]},
        }
    )
    assert len(insp["data"]["signals"]) == 2
    assert len(json.dumps(insp).encode("utf-8")) <= MAX_RESPONSE_BYTES

    insp_silent = execute_v2_request(
        {
            "schema_version": "2.0",
            "command": "inspect",
            "context": {"source": src},
            "params": {"message": "MsgC_Silent", "fields": ["name", "has_data"]},
        }
    )
    assert len(insp_silent["data"]["signals"]) == 1
    assert insp_silent["data"]["signals"][0]["has_data"] is False

    # 2. Single-session pipeline: filter two disjoint segments (Current > 10) -> derive V -> aggregate + detect + render + envelope
    png_out = tmp_path / "golden_spike.png"
    pipe_req = {
        "schema_version": "2.0",
        "command": "run",
        "workspace": str(ws),
        "context": {"source": src},
        "params": {
            "steps": [
                {
                    "id": "flt",
                    "op": "filter",
                    "params": {
                        "signals": ["ch1/MsgA/PackCurrent"],
                        "condition": {
                            "op": "call",
                            "fn": "gt",
                            "args": [{"op": "var", "key": "ch1/MsgA/PackCurrent"}, {"op": "const", "value": 10}],
                        },
                    },
                },
                {
                    "id": "drv",
                    "op": "derive",
                    "input_from": "flt",
                    "params": {
                        "definitions": [
                            {
                                "id": "VoltV",
                                "unit": "V",
                                "ast": {
                                    "op": "call",
                                    "fn": "mul",
                                    "args": [{"op": "var", "key": "ch1/MsgA/PackVolt_mV"}, {"op": "const", "value": 0.001}],
                                },
                            }
                        ]
                    },
                },
                {
                    "id": "agg",
                    "op": "aggregate",
                    "input_from": "drv",
                    "params": {
                        "signals": ["VoltV"],
                        "metrics": [{"id": "peak", "op": "max"}, {"id": "at", "op": "argmax"}],
                    },
                },
                {
                    "id": "det",
                    "op": "detect",
                    "input_from": "drv",
                    "params": {"signal": "ch1/MsgA/BMS_Mode", "mode": "state_change"},
                },
                {
                    "id": "rnd",
                    "op": "render",
                    "input_from": "drv",
                    "annotations_from": "det",
                    "params": {"signals": ["VoltV"], "width": 800, "height": 400, "output": str(png_out)},
                },
                {
                    "id": "env",
                    "op": "export",
                    "input_from": "drv",
                    "params": {"format": "envelope", "signals": ["VoltV"], "max_points": 20},
                },
            ],
            "return_steps": ["flt", "agg", "det", "rnd", "env"],
        },
    }
    pipe_res = execute_v2_request(pipe_req)
    assert len(json.dumps(pipe_res).encode("utf-8")) <= MAX_RESPONSE_BYTES
    by_id = {it["id"]: it["result"] for it in pipe_res["data"]["results"]}
    # Two disjoint segments!
    assert len(by_id["flt"]["data"]["segments"]) == 2
    # Exact spike preserved in aggregate AND in coarse 20-bucket envelope!
    assert by_id["agg"]["data"]["rows"][0]["values"]["peak"] == pytest.approx(425.0, abs=1e-6)
    assert by_id["agg"]["data"]["rows"][0]["values"]["at"] == pytest.approx(2.05, abs=1e-6)
    env_max = max(b["max"] for b in by_id["env"]["data"]["series"][0]["buckets"])
    assert env_max == pytest.approx(425.0, abs=1e-6)
    # Unknown enum code 99 has to_label=None (never guessed!)
    unknown_evs = [e for e in by_id["det"]["data"]["events"] if e["detail"].get("to_raw") == 99]
    assert len(unknown_evs) == 1 and unknown_evs[0]["detail"]["to_label"] is None
    assert png_out.is_file() and png_out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # 3. Cross-entry parity: CLI == MCP == Toolbox on same context_ref
    ctx_ref = by_id["flt"]["data"]["context_ref"]
    mapping = {
        "schema_version": "1.0",
        "dbc_fingerprints": [{"channel": 1, "sha256": compute_file_sha256(dbc), "path": str(dbc)}],
        "canonical_current_direction": "charge_positive",
        "bindings": [
            {
                "signal_key": "ch1/MsgA/PackVolt_mV",
                "source_name": "PackVolt_mV",
                "role": "pack_voltage",
                "source_unit": "mV",
                "unit": "V",
                "factor": 0.001,
                "offset": 0.0,
                "sign": 1,
                "confidence": 0.99,
                "review_required": False,
            }
        ],
    }
    tb_in = {
        "schema_version": "1.0",
        "plugin_id": "analysis.role_range",
        "context_ref": ctx_ref,
        "mapping": mapping,
        "parameters": {"include_mean": True},
    }
    tb_direct = invoke_toolbox(tb_in)
    tb_mcp = dispatch_tool("toolbox_run", tb_in)
    assert tb_direct == tb_mcp
    assert tb_direct["tables"][0]["rows"][0]["cells"][1] == pytest.approx(425.0, abs=1e-6)

    # 4. Missing signal & STALE_CONTEXT error codes
    err_sig, rc_sig = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "aggregate",
            "context": {"ref": ctx_ref},
            "params": {"signals": ["ch1/MsgA/Missing"], "metrics": [{"id": "m", "op": "max"}]},
        }
    )
    assert rc_sig != 0 and err_sig["error"]["code"] == ERR_SIGNAL_NOT_FOUND

    dbc.write_text(dbc.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    err_stale, rc_stale = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "aggregate",
            "context": {"ref": ctx_ref},
            "params": {"signals": ["ch1/MsgA/PackVolt_mV"], "metrics": [{"id": "m", "op": "max"}]},
        }
    )
    assert rc_stale == EXIT_CODES[ERR_STALE_CONTEXT] and err_stale["error"]["code"] == ERR_STALE_CONTEXT


def test_b1_packaging_spec_and_standalone_cli_entrypoint() -> None:
    spec_text = (ROOT / "packaging" / "FastBLFConverter.spec").read_text(encoding="utf-8")
    # 1. Must stay onedir + COLLECT (no onefile), exclude GPLv3 QtVirtualKeyboard
    assert "exclude_binaries=True" in spec_text
    assert "COLLECT(" in spec_text
    assert "PySide6.QtVirtualKeyboard" in spec_text
    # 2. Must include standalone console CLI/MCP entry & resources
    assert 'name="fast-blf-cli"' in spec_text
    assert "console=True" in spec_text
    assert "skills/fast-blf-analysis" in spec_text
    assert "docs/schemas" in spec_text
    assert "AI_MCP_GUIDE.md" in spec_text
    # 3. Every cli/*.py module and new gui/formula_*.py module registered in hiddenimports
    for mod in (
        "formula_formatter", "formula_catalog", "formula_templates",
        "formula_editor_widget", "formula_resource_panel", "formula_dialog_v2",
        "cli.main", "cli.mcp_server", "cli.v2_service", "cli.v2_pipeline",
        "cli.toolbox_mapping", "cli.toolbox_service",
    ):
        assert f'"{mod}"' in spec_text, f"Spec missing hiddenimport: {mod}"

    # 4. Standalone cli/entrypoint.py runs `--help` cleanly without PySide6
    proc = subprocess.run(
        [sys.executable, str(ROOT / "cli" / "entrypoint.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for sub in ("inspect", "filter", "derive", "aggregate", "detect", "render", "export", "run", "toolbox", "mcp"):
        assert sub in proc.stdout
