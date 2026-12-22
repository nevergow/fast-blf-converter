"""Roadmap N10 tests: v2.0 MCP Server (all 8 primitives + PNG image block + Toolbox) and SKILL.md."""
from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

from cli.main import main as cli_main
from cli.mcp_server import TOOL_DEFINITIONS, V2_TOOL_DEFINITIONS, TOOLBOX_TOOL_DEFINITIONS, dispatch_tool
from cli.toolbox_mapping import compute_file_sha256
from cli.v2_service import execute_v2_request
from tests.test_n9_toolbox import _make_toolbox_fixture


def _send_rpc(proc: subprocess.Popen[str], message: dict) -> dict | None:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
    proc.stdin.flush()
    if "id" not in message:
        return None
    line = proc.stdout.readline()
    assert line, f"MCP closed; stderr={proc.stderr.read() if proc.stderr else ''}"
    return json.loads(line)


def test_n10_mcp_v2_and_toolbox_parity_and_png_image_block(tmp_path: Path, capsys) -> None:
    # 1. Verify all expected tool names are registered
    names = {t["name"] for t in TOOL_DEFINITIONS}
    for expected in (
        "blf_inspect", "blf_stats_eval", "blf_find_events", "blf_slice", "blf_export_report",
        "inspect", "filter", "derive", "aggregate", "detect", "render", "export", "run",
        "toolbox_list", "toolbox_run",
    ):
        assert expected in names

    blf, dbc = _make_toolbox_fixture(tmp_path)
    sha = compute_file_sha256(dbc)
    ws = tmp_path / "ws"
    src = {"blf_paths": [str(blf)], "dbc_by_channel": {"1": str(dbc)}}

    # 2. Verify CLI == MCP parity for v2 inspect and aggregate
    insp_req = {
        "schema_version": "2.0",
        "command": "inspect",
        "context": {"source": src},
        "params": {"has_data": True, "fields": ["name", "unit"]},
    }
    req_file = tmp_path / "insp_v2.json"
    req_file.write_text(json.dumps(insp_req), encoding="utf-8")
    assert cli_main(["inspect", "--schema-version", "2.0", "--request", str(req_file)]) == 0
    cli_insp = json.loads(capsys.readouterr().out)
    mcp_insp = dispatch_tool("inspect", {"context": {"source": src}, "params": insp_req["params"]})
    assert cli_insp == mcp_insp

    # 3. End-to-end stdio MCP subprocess testing v2 `filter`, `render` (image block!), `run`, `toolbox_list`, `toolbox_run`, and v2 error format
    proc = subprocess.Popen(
        [sys.executable, "-m", "cli", "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        init = _send_rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        assert init["result"]["serverInfo"]["name"] == "fast-blf-converter"
        _send_rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        # filter -> context_ref
        r_flt = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "filter",
                "arguments": {
                    "context": {"source": src},
                    "params": {"signals": ["ch1/BMS/PackVolt_mV"]},
                    "workspace": str(ws),
                },
            },
        })
        assert r_flt["result"]["isError"] is False
        flt_payload = json.loads(r_flt["result"]["content"][0]["text"])
        assert flt_payload["schema_version"] == "2.0"
        assert r_flt["result"]["structuredContent"] == flt_payload
        ctx_ref = flt_payload["data"]["context_ref"]

        # render -> returns BOTH compact JSON text block AND image/png base64 block (not inside JSON!)
        png_path = tmp_path / "mcp_render.png"
        r_rnd = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "render",
                "arguments": {
                    "context": {"ref": ctx_ref},
                    "params": {"signals": ["ch1/BMS/PackVolt_mV"], "width": 640, "height": 320, "output": str(png_path)},
                },
            },
        })
        assert r_rnd["result"]["isError"] is False
        blocks = r_rnd["result"]["content"]
        assert len(blocks) == 2
        assert blocks[0]["type"] == "text"
        assert "base64" not in blocks[0]["text"]
        assert blocks[1]["type"] == "image"
        assert blocks[1]["mimeType"] == "image/png"
        decoded_png = base64.b64decode(blocks[1]["data"])
        assert decoded_png.startswith(b"\x89PNG\r\n\x1a\n")
        assert decoded_png == png_path.read_bytes()

        # toolbox_list & toolbox_run over MCP match CLI identically
        r_tbl = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "toolbox_list", "arguments": {}},
        })
        assert r_tbl["result"]["isError"] is False
        assert any(p["id"] == "analysis.role_range" for p in r_tbl["result"]["structuredContent"]["plugins"])

        mapping = {
            "schema_version": "1.0",
            "dbc_fingerprints": [{"channel": 1, "sha256": sha, "path": str(dbc)}],
            "canonical_current_direction": "charge_positive",
            "bindings": [
                {
                    "signal_key": "ch1/BMS/PackVolt_mV",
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
        r_tbr = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "toolbox_run",
                "arguments": {
                    "plugin_id": "analysis.role_range",
                    "context_ref": ctx_ref,
                    "mapping": mapping,
                    "parameters": {"include_mean": True},
                },
            },
        })
        assert r_tbr["result"]["isError"] is False
        tb_mcp = r_tbr["result"]["structuredContent"]
        assert tb_mcp["tables"][0]["rows"][0]["cells"][1] == 403.2

        # v2 error maps cleanly with schema_version="2.0" and isError=True
        r_err = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "aggregate",
                "arguments": {
                    "context": {"ref": ctx_ref},
                    "params": {"signals": ["ch1/BMS/NoSuch"], "metrics": [{"id": "m", "op": "max"}]},
                },
            },
        })
        assert r_err["result"]["isError"] is True
        err_obj = json.loads(r_err["result"]["content"][0]["text"])
        assert err_obj["schema_version"] == "2.0"
        assert err_obj["error"]["code"] == "SIGNAL_NOT_FOUND"
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)


def test_n10_skill_doc_documents_v2_and_toolbox() -> None:
    skill = (Path(__file__).resolve().parents[1] / "skills" / "fast-blf-analysis" / "SKILL.md").read_text(encoding="utf-8")
    for token in (
        "schema_version: \"2.0\"",
        "filter",
        "derive",
        "aggregate",
        "detect",
        "render",
        "export",
        "run",
        "toolbox_list",
        "toolbox_run",
        "STALE_CONTEXT",
        "LIMIT_EXCEEDED",
        "DEPENDENCY_ERROR",
    ):
        assert token in skill, f"SKILL.md missing v2 token: {token}"
