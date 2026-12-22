"""Roadmap N7 tests: v2.0 `run`/`pipeline` single-session orchestration and Stage A gate."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from cli.schema import ERR_DEPENDENCY_ERROR, ERR_SIGNAL_NOT_FOUND
from cli.v2_service import execute_v2_safe
from tests.test_n5_v2_aggregate_detect import _make_n5_fixture

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "ai_interface_v2.schema.json"


def _validate_def(instance: dict, def_name: str) -> None:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"}
    jsonschema.Draft202012Validator(sub).validate(instance)


def test_v2_pipeline_single_session_end_to_end(tmp_path: Path) -> None:
    blf, dbc = _make_n5_fixture(tmp_path)
    ws = tmp_path / "ws"
    png_out = tmp_path / "pipe_chart.png"
    html_out = tmp_path / "pipe_report.html"
    pq_out = tmp_path / "pipe_pq"

    req = {
        "schema_version": "2.0",
        "command": "run",
        "workspace": str(ws),
        "context": {
            "source": {
                "blf_paths": [str(blf)],
                "dbc_by_channel": {"1": str(dbc)},
            }
        },
        "params": {
            "steps": [
                {
                    "id": "flt",
                    "op": "filter",
                    "params": {
                        "signals": ["ch1/PackMsg/Current"],
                        "condition": {
                            "op": "call",
                            "fn": "gt",
                            "args": [
                                {"op": "var", "key": "ch1/PackMsg/Current"},
                                {"op": "const", "value": 10},
                            ],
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
                                "id": "Power",
                                "name": "PackPower",
                                "unit": "kW",
                                "ast": {
                                    "op": "call",
                                    "fn": "div",
                                    "args": [
                                        {
                                            "op": "call",
                                            "fn": "mul",
                                            "args": [
                                                {"op": "var", "key": "ch1/PackMsg/Current"},
                                                {"op": "var", "key": "ch1/PackMsg/Voltage"},
                                            ],
                                        },
                                        {"op": "const", "value": 1000},
                                    ],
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
                        "signals": ["Power"],
                        "metrics": [
                            {"id": "peak", "op": "max"},
                            {"id": "energy", "op": "trapz"},
                        ],
                    },
                },
                {
                    "id": "det",
                    "op": "detect",
                    "input_from": "drv",
                    "params": {
                        "signal": "Power",
                        "mode": "threshold",
                        "op": "ge",
                        "threshold": 7.0,
                        "min_duration": 0.5,
                    },
                },
                {
                    "id": "rnd",
                    "op": "render",
                    "input_from": "drv",
                    "annotations_from": "det",
                    "params": {
                        "signals": ["Power", "ch1/PackMsg/Current"],
                        "width": 640,
                        "height": 320,
                        "output": str(png_out),
                    },
                },
                {
                    "id": "exp_sum",
                    "op": "export",
                    "input_from": "drv",
                    "summary_from": "agg",
                    "params": {
                        "format": "summary",
                        "signals": ["Power"],
                    },
                },
                {
                    "id": "exp_html",
                    "op": "export",
                    "input_from": "drv",
                    "annotations_from": "det",
                    "params": {
                        "format": "html",
                        "signals": ["Power"],
                        "title": "Pipeline Report",
                        "conclusion": "All verified in one session.",
                        "output": str(html_out),
                    },
                },
                {
                    "id": "exp_pq",
                    "op": "export",
                    "input_from": "drv",
                    "params": {
                        "format": "parquet",
                        "signals": ["Power"],
                        "output": str(pq_out),
                    },
                },
            ],
            "return_steps": ["agg", "det", "rnd", "exp_sum", "exp_html", "exp_pq"],
        },
    }
    _validate_def(req, "RunRequest")

    # Verify PlotSession is opened ONCE across the entire 8-step pipeline!
    import cli.v2_pipeline as v2_pipe

    orig_open = v2_pipe.open_v2_session
    open_count = 0

    def counting_open(*a, **kw):
        nonlocal open_count
        open_count += 1
        return orig_open(*a, **kw)

    with mock.patch.object(v2_pipe, "open_v2_session", side_effect=counting_open):
        resp, rc = execute_v2_safe(req)

    assert rc == 0, resp
    assert open_count == 1
    _validate_def(resp, "RunResponse")
    assert resp["data"]["completed_steps"] == [
        "flt", "drv", "agg", "det", "rnd", "exp_sum", "exp_html", "exp_pq",
    ]
    assert resp["total_matched"] == 6
    assert resp["returned"] == 6
    assert resp["truncated"] is False

    by_id = {item["id"]: item["result"] for item in resp["data"]["results"]}
    agg_row = by_id["agg"]["data"]["rows"][0]
    assert agg_row["values"]["peak"] == pytest.approx(12.0, abs=1e-6)
    # summary_from reused aggregate rows verbatim
    assert by_id["exp_sum"]["data"]["rows"][0]["values"]["peak"] == pytest.approx(12.0, abs=1e-6)
    assert len(by_id["det"]["data"]["events"]) >= 1
    assert png_out.is_file() and png_out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert html_out.is_file() and "Pipeline Report" in html_out.read_text(encoding="utf-8")
    assert by_id["exp_pq"]["data"]["total_rows"] > 0

    # Also test default return_steps (omitted -> returns only last step) via real CLI subprocess `run` & `pipeline`
    req_cli = {
        "schema_version": "2.0",
        "command": "run",
        "workspace": str(ws),
        "context": req["context"],
        "params": {
            "steps": req["params"]["steps"][:3],  # flt -> drv -> agg
        },
    }
    req_file = tmp_path / "run_req.json"
    req_file.write_text(json.dumps(req_cli), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "cli", "run", "--request", str(req_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cli_resp = json.loads(proc.stdout)
    _validate_def(cli_resp, "RunResponse")
    assert cli_resp["data"]["completed_steps"] == ["flt", "drv", "agg"]
    assert [r["id"] for r in cli_resp["data"]["results"]] == ["agg"]


def test_v2_pipeline_dependency_errors_and_step_failure_reporting(tmp_path: Path) -> None:
    blf, dbc = _make_n5_fixture(tmp_path)
    base_ctx = {"source": {"blf_paths": [str(blf)], "dbc_by_channel": {"1": str(dbc)}}}

    # 1. Forward reference -> DEPENDENCY_ERROR (exit 12)
    r_fwd, rc_fwd = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "run",
            "context": base_ctx,
            "params": {
                "steps": [
                    {
                        "id": "a",
                        "op": "aggregate",
                        "input_from": "b",
                        "params": {"signals": ["ch1/PackMsg/Current"], "metrics": [{"id": "m", "op": "max"}]},
                    },
                    {
                        "id": "b",
                        "op": "filter",
                        "params": {"signals": ["ch1/PackMsg/Current"]},
                    },
                ]
            },
        }
    )
    assert rc_fwd == 12
    assert r_fwd["error"]["code"] == ERR_DEPENDENCY_ERROR
    _validate_def(r_fwd, "RunResponse")

    # 2. annotations_from pointing to non-detect step -> DEPENDENCY_ERROR
    r_ann, rc_ann = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "run",
            "context": base_ctx,
            "params": {
                "steps": [
                    {
                        "id": "a",
                        "op": "aggregate",
                        "params": {"signals": ["ch1/PackMsg/Current"], "metrics": [{"id": "m", "op": "max"}]},
                    },
                    {
                        "id": "r",
                        "op": "render",
                        "annotations_from": "a",
                        "params": {"signals": ["ch1/PackMsg/Current"]},
                    },
                ]
            },
        }
    )
    assert rc_ann == 12
    assert r_ann["error"]["code"] == ERR_DEPENDENCY_ERROR

    # 3. summary_from pointing to non-aggregate step -> DEPENDENCY_ERROR
    r_sum, rc_sum = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "run",
            "context": base_ctx,
            "params": {
                "steps": [
                    {
                        "id": "d",
                        "op": "detect",
                        "params": {
                            "signal": "ch1/PackMsg/Current",
                            "mode": "threshold",
                            "op": "gt",
                            "threshold": 5.0,
                        },
                    },
                    {
                        "id": "e",
                        "op": "export",
                        "summary_from": "d",
                        "params": {"format": "summary", "signals": ["ch1/PackMsg/Current"]},
                    },
                ]
            },
        }
    )
    assert rc_sum == 12
    assert r_sum["error"]["code"] == ERR_DEPENDENCY_ERROR

    # 4. Mid-pipeline runtime failure reports details.failed_step & details.completed_steps
    r_fail, rc_fail = execute_v2_safe(
        {
            "schema_version": "2.0",
            "command": "run",
            "workspace": str(tmp_path / "ws_fail"),
            "context": base_ctx,
            "params": {
                "steps": [
                    {
                        "id": "step1",
                        "op": "filter",
                        "params": {"signals": ["ch1/PackMsg/Current"]},
                    },
                    {
                        "id": "step2",
                        "op": "aggregate",
                        "input_from": "step1",
                        "params": {
                            "signals": ["ch1/PackMsg/NoSuchSignal"],
                            "metrics": [{"id": "m", "op": "max"}],
                        },
                    },
                    {
                        "id": "step3",
                        "op": "export",
                        "params": {"format": "summary", "signals": ["ch1/PackMsg/Current"]},
                    },
                ]
            },
        }
    )
    assert rc_fail != 0
    assert r_fail["ok"] is False
    assert r_fail["error"]["code"] == ERR_SIGNAL_NOT_FOUND
    assert r_fail["error"]["details"]["failed_step"] == "step2"
    assert r_fail["error"]["details"]["completed_steps"] == ["step1"]
    _validate_def(r_fail, "RunResponse")
