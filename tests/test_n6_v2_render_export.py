"""Comprehensive tests for Roadmap N6: headless PNG `render` and multi-exit `export`."""
from __future__ import annotations

import csv
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from cli.main import main as cli_main
from cli.schema import ERR_BAD_ARGS, ERR_LIMIT_EXCEEDED
from cli.v2_expr_parse import parse_v2_expr_text
from cli.v2_schema import SCHEMA_VERSION_V2
from cli.v2_service import execute_v2_request, execute_v2_safe
from tests.test_n2_v2_inspect import _validate_against_v2_schema, _write_blf_bytes


def _make_n6_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Synthetic BLF + DBC (200 frames at 10 Hz over 0..19.9s) with a single-frame spike at t=10.0s."""
    dbc_path = tmp_path / "n6_bms.dbc"
    dbc_path.write_text(
        'VERSION ""\n'
        "NS_ :\n"
        "BS_:\n"
        "BU_: BMS\n"
        "BO_ 256 PackMsg: 8 BMS\n"
        ' SG_ Voltage : 0|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n'
        ' SG_ Current : 16|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n',
        encoding="utf-8",
    )

    frames: list[tuple[float, int, int, bytes]] = []
    for i in range(200):
        t = i * 0.1
        v = 520.0 if i == 100 else (400.0 + (i % 10) * 0.5)  # single-frame +120V spike at t=10.0s!
        c = 50.0 if 50 <= i < 150 else 10.0
        frames.append((t, 1, 256, struct.pack("<Hh4x", int(round(v / 0.1)), int(round(c / 0.1)))))

    blf_path = tmp_path / "n6_spike.blf"
    _write_blf_bytes(blf_path, frames)
    return blf_path, dbc_path


def test_v2_render_zero_qt_png_with_spikes_refs_and_annotations(tmp_path: Path):
    blf_path, dbc_path = _make_n6_fixture(tmp_path)
    out_png = tmp_path / "triage.png"

    # Run via real subprocess blocking PySide6 to prove ZERO Qt dependency!
    req = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "render",
        "context": {
            "source": {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}},
            "window": {"time_format": "relative_s", "start": 0, "end": 19.9},
        },
        "params": {
            "signals": ["ch1/PackMsg/Voltage", "ch1/PackMsg/Current"],
            "width": 1200,
            "height": 600,
            "reference_lines": [{"signal": "Voltage", "value": 450.0, "label": "Limit 450V"}],
            "annotations": [{"start": 9.5, "end": 10.5, "label": "Spike Window"}],
            "output": str(out_png),
        },
    }
    _validate_against_v2_schema(req, "RenderRequest")
    req_file = tmp_path / "render_req.json"
    req_file.write_text(json.dumps(req), encoding="utf-8")

    # Verify zero PySide6 import inside a fresh subprocess
    probe = (
        "import sys; sys.modules['PySide6'] = None; "
        "from cli.main import main; "
        f"raise SystemExit(main(['render', '--request', {str(req_file)!r}]))"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    res = json.loads(proc.stdout)
    _validate_against_v2_schema(res, "RenderResponse")

    assert res["ok"] is True
    assert res["data"]["width"] == 1200
    assert res["data"]["height"] == 600
    assert res["data"]["unit_by_signal"]["ch1/PackMsg/Voltage"] == "V"
    assert res["data"]["unit_by_signal"]["ch1/PackMsg/Current"] == "A"

    # Verify valid PNG header + IHDR dimensions + size well under 2 MiB
    raw = out_png.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    ihdr_w, ihdr_h = struct.unpack(">II", raw[16:24])
    assert (ihdr_w, ihdr_h) == (1200, 600)
    assert len(raw) == res["data"]["artifact"]["bytes"]
    assert len(raw) < 2 * 1024 * 1024


def test_v2_export_all_five_formats_including_derived_parquet_csv_html(tmp_path: Path):
    blf_path, dbc_path = _make_n6_fixture(tmp_path)
    ws = tmp_path / "ws"
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # Derive Power_kW first so we verify exporting BOTH original & derived signals!
    drv = execute_v2_request({
        "schema_version": "2.0",
        "command": "derive",
        "context": {"source": src},
        "params": {
            "definitions": [
                {"id": "Power_kW", "unit": "kW", "ast": parse_v2_expr_text("Voltage * Current / 1000")}
            ]
        },
        "workspace": str(ws),
    })
    ref = drv["data"]["context_ref"]

    # 1. summary format
    res_sum = execute_v2_request({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref},
        "params": {"format": "summary", "signals": ["Voltage", "Power_kW"]},
    })
    _validate_against_v2_schema(res_sum, "ExportResponse")
    assert res_sum["data"]["format"] == "summary"
    assert len(res_sum["data"]["rows"]) == 2
    assert res_sum["data"]["rows"][0]["values"]["max"] == pytest.approx(520.0)

    # 2. envelope format (must preserve 520.0V single-frame spike inside <= 40 buckets!)
    res_env = execute_v2_request({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref},
        "params": {"format": "envelope", "signals": ["Voltage"], "max_points": 40},
    })
    _validate_against_v2_schema(res_env, "ExportResponse")
    s0 = res_env["data"]["series"][0]
    assert s0["count"] == 200
    assert len(s0["buckets"]) <= 40
    assert max(b["max"] for b in s0["buckets"]) == pytest.approx(520.0, abs=1e-3)

    # 3. parquet subset on narrowed window [5.0, 14.9] (exact 100 rows per table)
    pq_dir = tmp_path / "pq_out"
    res_pq = execute_v2_request({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref, "window": {"time_format": "relative_s", "start": 5.0, "end": 14.9}},
        "params": {
            "format": "parquet",
            "signals": ["Voltage", "Power_kW"],
            "output": str(pq_dir),
            "split_by_message": True,
        },
    })
    _validate_against_v2_schema(res_pq, "ExportResponse")
    assert res_pq["total_matched"] == 2
    assert res_pq["data"]["total_rows"] == 200  # 100 rows in Ch1_PackMsg + 100 rows in Computed
    for art in res_pq["data"]["artifacts"]:
        assert Path(art["path"]).is_file()
        assert art["rows"] == 100
        assert art["media_type"] == "application/vnd.apache.parquet"
        assert Path(art["path"]).read_bytes()[:4] == b"PAR1"

    # 4. csv wide merged subset on [5.0, 9.9] (50 rows)
    csv_file = tmp_path / "merged.csv"
    res_csv = execute_v2_request({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref, "window": {"time_format": "relative_s", "start": 5.0, "end": 9.9}},
        "params": {
            "format": "csv",
            "signals": ["Voltage", "Power_kW"],
            "output": str(csv_file),
            "split_by_message": False,
        },
    })
    _validate_against_v2_schema(res_csv, "ExportResponse")
    assert res_csv["data"]["total_rows"] == 50
    with csv_file.open(encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["timestamp", "Voltage", "Power_kW"]
    assert len(rows) == 51  # header + 50 rows

    # 5. html offline report with escaped title/conclusion/annotations
    html_file = tmp_path / "report.html"
    res_html = execute_v2_request({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref},
        "params": {
            "format": "html",
            "signals": ["Voltage", "Power_kW"],
            "output": str(html_file),
            "title": "Spike <Triage> Report",
            "conclusion": "Peak voltage reached 520V at t=10.0s.",
            "annotations": [{"start": 9.9, "end": 10.1, "label": "Overvoltage"}],
        },
    })
    _validate_against_v2_schema(res_html, "ExportResponse")
    html_text = html_file.read_text(encoding="utf-8")
    assert "Peak voltage reached 520V at t=10.0s." in html_text
    assert "Overvoltage" in html_text
    assert "<Triage>" not in html_text  # properly HTML-escaped!

    # 6. max_rows budget rejection leaves zero partial files
    err_cap, rc_cap = execute_v2_safe({
        "schema_version": "2.0",
        "command": "export",
        "context": {"ref": ref},
        "params": {
            "format": "csv",
            "signals": ["Voltage"],
            "output": str(tmp_path / "should_not_exist.csv"),
            "max_rows": 10,
        },
    })
    _validate_against_v2_schema(err_cap, "ErrorResponse")
    assert rc_cap == 8 and err_cap["error"]["code"] == ERR_LIMIT_EXCEEDED
    assert not (tmp_path / "should_not_exist.csv").exists()
