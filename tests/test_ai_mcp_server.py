"""Comprehensive end-to-end tests for the thin MCP Server & all 5 AI CLI primitives (Roadmap 4.7)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cli.main import main as cli_main
from cli.mcp_server import TOOL_DEFINITIONS, dispatch_tool
from test_dbc_enum_native import recording as recording
from test_dbc_enum_session import PLAIN, STANDARD


def test_mcp_tool_definitions_schema_and_names():
    from cli.mcp_server import V1_TOOL_DEFINITIONS

    names = [t["name"] for t in V1_TOOL_DEFINITIONS]
    assert names == [
        "blf_inspect",
        "blf_stats_eval",
        "blf_find_events",
        "blf_slice",
        "blf_export_report",
    ]
    all_names = [t["name"] for t in TOOL_DEFINITIONS]
    for n in names:
        assert n in all_names
    for tool in V1_TOOL_DEFINITIONS:
        assert tool["description"].strip()
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert isinstance(schema["properties"], dict)
        assert isinstance(schema["required"], list)
        assert "blf_paths" in schema["required"]


def _send_rpc(proc: subprocess.Popen[str], message: dict) -> dict | None:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
    proc.stdin.flush()
    if "id" not in message:
        return None
    line = proc.stdout.readline()
    assert line, f"MCP server closed unexpectedly; stderr={proc.stderr.read() if proc.stderr else ''}"
    return json.loads(line)


def test_mcp_stdio_end_to_end_all_five_tools(recording, tmp_path: Path):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]
    out_html = tmp_path / "mcp_report.html"

    proc = subprocess.Popen(
        [sys.executable, "-m", "cli.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # 1. initialize + notification + ping
        init_resp = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
        })
        assert init_resp["result"]["serverInfo"]["name"] == "fast-blf-converter"
        assert "tools" in init_resp["result"]["capabilities"]
        _send_rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        ping_resp = _send_rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping_resp["result"] == {}

        # 2. tools/list
        list_resp = _send_rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        listed_names = [t["name"] for t in list_resp["result"]["tools"]]
        assert listed_names == [t["name"] for t in TOOL_DEFINITIONS]

        # 3. blf_inspect
        r_insp = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "blf_inspect",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "only_active": True,
                },
            },
        })
        assert r_insp["result"]["isError"] is False
        insp_text = r_insp["result"]["content"][0]["text"]
        assert len(insp_text) < 4096
        insp_data = json.loads(insp_text)
        assert insp_data["ok"] is True
        assert insp_data["schema_version"] == "1.0"
        assert any(s["key"] == STANDARD for s in insp_data["signals"])

        # 4. blf_stats_eval (both stats & formula eval)
        r_stats = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "blf_stats_eval",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "signals": [STANDARD],
                },
            },
        })
        assert r_stats["result"]["isError"] is False
        stats_text = r_stats["result"]["content"][0]["text"]
        assert len(stats_text) < 2048
        stats_data = json.loads(stats_text)["results"][0]
        assert stats_data["min"] == 9.5
        assert stats_data["max"] == 11.5

        r_eval = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "blf_stats_eval",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "expr": "A * 2 + 1",
                    "vars": [f"A={STANDARD}"],
                    "name": "DoublePlusOne",
                },
            },
        })
        assert r_eval["result"]["isError"] is False
        eval_data = json.loads(r_eval["result"]["content"][0]["text"])["results"][0]
        assert eval_data["min"] == 20.0
        assert eval_data["max"] == 24.0

        # 5. blf_find_events
        r_ev = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "blf_find_events",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "signal": STANDARD,
                    "state_change": True,
                },
            },
        })
        assert r_ev["result"]["isError"] is False
        ev_text = r_ev["result"]["content"][0]["text"]
        assert len(ev_text) < 4096
        ev_data = json.loads(ev_text)
        assert ev_data["total_matched"] >= 2

        # 6. blf_slice
        r_slice = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "blf_slice",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "signals": [STANDARD],
                    "start": 0.0,
                    "end": 1.25,
                    "max_points": 60,
                },
            },
        })
        assert r_slice["result"]["isError"] is False
        slice_text = r_slice["result"]["content"][0]["text"]
        assert len(slice_text) < 4096
        slice_series = json.loads(slice_text)["series"][0]
        assert max(slice_series["max"]) == 11.5
        assert min(slice_series["min"]) == 9.5

        # 7. blf_export_report
        r_exp = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "blf_export_report",
                "arguments": {
                    "blf_paths": [blf],
                    "dbc": [f"1:{dbc1}"],
                    "output": str(out_html),
                    "format": "html",
                    "signals": [STANDARD, PLAIN],
                    "title": "MCP Diagnostic Report",
                    "conclusion": "Peak voltage reached 11.0.",
                    "annotations": [{"start": 0.25, "end": 0.5, "label": "StateTwo", "note": "Verified"}],
                },
            },
        })
        assert r_exp["result"]["isError"] is False
        exp_payload = json.loads(r_exp["result"]["content"][0]["text"])
        assert exp_payload["ok"] is True
        assert out_html.is_file()
        html_txt = out_html.read_text(encoding="utf-8")
        assert "MCP Diagnostic Report" in html_txt
        assert "Peak voltage reached 11.0." in html_txt
        assert "StateTwo" in html_txt

        # 8. Error handling: unknown tool, missing file, unknown RPC method
        r_bad_tool = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "blf_nonexistent", "arguments": {}},
        })
        assert r_bad_tool["result"]["isError"] is True
        assert json.loads(r_bad_tool["result"]["content"][0]["text"])["error"]["code"] == "BAD_ARGS"

        r_missing = _send_rpc(proc, {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "blf_inspect", "arguments": {"blf_paths": [str(tmp_path / "nope.blf")]}},
        })
        assert r_missing["result"]["isError"] is True
        assert json.loads(r_missing["result"]["content"][0]["text"])["error"]["code"] == "FILE_NOT_FOUND"

        r_bad_method = _send_rpc(proc, {"jsonrpc": "2.0", "id": 12, "method": "resources/nonexistent"})
        assert r_bad_method["error"]["code"] == -32601
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)


def test_cli_and_mcp_outputs_are_identical_and_compact(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]

    # Compare CLI vs MCP outputs across inspect, stats, find-events, slice
    cases = [
        (
            ["inspect", "--blf", blf, "--dbc", f"1:{dbc1}", "--only-active"],
            ("blf_inspect", {"blf_paths": [blf], "dbc": [f"1:{dbc1}"], "only_active": True}),
            4096,
        ),
        (
            ["stats", "--blf", blf, "--dbc", f"1:{dbc1}", "--signal", PLAIN],
            ("blf_stats_eval", {"blf_paths": [blf], "dbc": [f"1:{dbc1}"], "signals": [PLAIN]}),
            2048,
        ),
        (
            ["find-events", "--blf", blf, "--dbc", f"1:{dbc1}", "--condition", f"{PLAIN} > 10.2"],
            ("blf_find_events", {"blf_paths": [blf], "dbc": [f"1:{dbc1}"], "condition": f"{PLAIN} > 10.2"}),
            2048,
        ),
        (
            ["slice", "--blf", blf, "--dbc", f"1:{dbc1}", "--signal", PLAIN, "--max-points", "40"],
            ("blf_slice", {"blf_paths": [blf], "dbc": [f"1:{dbc1}"], "signals": [PLAIN], "max_points": 40}),
            4096,
        ),
    ]
    for cli_argv, (mcp_name, mcp_args), max_bytes in cases:
        rc = cli_main(cli_argv)
        assert rc == 0
        raw_out = capsys.readouterr().out.strip()
        assert "\n" not in raw_out, "Default CLI JSON must be compact single-line"
        assert len(raw_out.encode("utf-8")) <= max_bytes
        cli_payload = json.loads(raw_out)
        mcp_payload = dispatch_tool(mcp_name, mcp_args)
        assert cli_payload == mcp_payload
