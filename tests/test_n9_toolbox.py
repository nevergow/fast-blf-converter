"""Roadmap N9 tests: Toolbox v1.0 mapping validator, unit/direction normalization, and plugin invoke."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from cli.schema import ERR_BAD_ARGS, ERR_UNSUPPORTED, CliError
from cli.toolbox_mapping import (
    compute_file_sha256,
    generate_mapping_draft,
    load_mapping,
    save_mapping,
    validate_mapping,
)
from cli.toolbox_service import invoke_toolbox, list_toolbox_plugins
from cli.v2_service import execute_v2_request
from tests.test_n2_v2_inspect import _write_blf_bytes

TOOLBOX_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "toolbox_v1.schema.json"


def _validate_tb_def(instance: dict, def_name: str) -> None:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return
    schema = json.loads(TOOLBOX_SCHEMA_PATH.read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"}
    jsonschema.Draft202012Validator(sub).validate(instance)


def _make_toolbox_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Synthetic BMS log:
    - PackVolt_mV in mV: [398000, 400000, 403200, 400000, 398800] -> normalized * 0.001 V = [398.0, 400.0, 403.2, 400.0, 398.8], mean=400.0 V
    - PackCurrent in A (discharge_positive): [10, 20, 30, 20, 10] -> normalized sign=-1 -> [-10, -20, -30, -20, -10] A
    """
    dbc = tmp_path / "tb_bms.dbc"
    dbc.write_text(
        'VERSION ""\n'
        "NS_ :\nBS_:\nBU_: BMS\n"
        "BO_ 384 BMS: 8 BMS\n"
        ' SG_ PackVolt_mV : 0|32@1+ (1,0) [0|1000000] "mV" Vector__XXX\n'
        ' SG_ PackCurrent : 32|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n',
        encoding="utf-8",
    )
    volts_mv = [398000, 400000, 403200, 400000, 398800]
    currs = [10.0, 20.0, 30.0, 20.0, 10.0]
    frames = [
        (float(t), 1, 384, struct.pack("<Ih2x", v, int(round(c / 0.1))))
        for t, (v, c) in enumerate(zip(volts_mv, currs))
    ]
    blf = tmp_path / "tb_run.blf"
    _write_blf_bytes(blf, frames)
    return blf, dbc


def test_toolbox_mapping_validation_persistence_and_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "cfg"))
    from gui import presets as preset_store
    preset_store._DIR_CACHE.clear()

    blf, dbc = _make_toolbox_fixture(tmp_path)
    sha = compute_file_sha256(dbc)

    mapping = {
        "schema_version": "1.0",
        "dbc_fingerprints": [{"channel": 1, "sha256": sha, "path": str(dbc)}],
        "canonical_current_direction": "charge_positive",
        "bindings": [
            {
                "signal_key": "ch1/BMS/PackVolt_mV",
                "source_name": "PackVolt_mV",
                "frame_id": "0x180",
                "role": "pack_voltage",
                "source_unit": "mV",
                "unit": "V",
                "factor": 0.001,
                "offset": 0.0,
                "sign": 1,
                "confidence": 0.99,
                "review_required": False,
            },
            {
                "signal_key": "ch1/BMS/PackCurrent",
                "source_name": "PackCurrent",
                "frame_id": "0x180",
                "role": "pack_current",
                "source_unit": "A",
                "unit": "A",
                "factor": 1.0,
                "offset": 0.0,
                "sign": -1,
                "source_current_direction": "discharge_positive",
                "confidence": 0.95,
                "review_required": False,
            },
        ],
    }
    _validate_tb_def(mapping, "Mapping")
    validated = validate_mapping(mapping, dbc_by_channel={1: str(dbc)})
    assert len(validated["bindings"]) == 2

    saved_path = save_mapping("bms_demo", mapping)
    assert saved_path.is_file()
    assert load_mapping("bms_demo")["dbc_fingerprints"][0]["sha256"] == sha

    # Unknown current direction with review_required=False MUST be rejected
    bad_dir = json.loads(json.dumps(mapping))
    bad_dir["bindings"][1]["source_current_direction"] = "unknown"
    bad_dir["bindings"][1]["review_required"] = False
    with pytest.raises(CliError) as exc_info:
        validate_mapping(bad_dir)
    assert exc_info.value.code == ERR_BAD_ARGS

    # DBC SHA mismatch MUST be rejected
    bad_fp = json.loads(json.dumps(mapping))
    bad_fp["dbc_fingerprints"][0]["sha256"] = "0" * 64
    with pytest.raises(CliError) as exc_fp:
        validate_mapping(bad_fp, dbc_by_channel={1: str(dbc)})
    assert exc_fp.value.code == ERR_BAD_ARGS

    # Draft generator produces schema-valid mapping with review_required=True
    draft = generate_mapping_draft(
        {1: str(dbc)},
        [
            {"key": "ch1/BMS/PackVolt_mV", "signal": "PackVolt_mV", "unit": "mV", "frame_id": "0x180"},
            {"key": "ch1/BMS/PackCurrent", "signal": "PackCurrent", "unit": "A", "frame_id": "0x180"},
        ],
    )
    _validate_tb_def(draft, "Mapping")
    assert all(b["review_required"] is True for b in draft["bindings"])


def test_toolbox_plugin_invoke_and_cli_roundtrip(tmp_path: Path) -> None:
    blf, dbc = _make_toolbox_fixture(tmp_path)
    sha = compute_file_sha256(dbc)

    # Validate every registered plugin's metadata against `$defs/Plugin`
    plugins = list_toolbox_plugins()
    assert any(p["id"] == "analysis.role_range" for p in plugins)
    for p in plugins:
        _validate_tb_def(p, "Plugin")

    # Create a persisted v2 context_ref via filter
    flt = execute_v2_request(
        {
            "schema_version": "2.0",
            "command": "filter",
            "workspace": str(tmp_path / "ws"),
            "context": {"source": {"blf_paths": [str(blf)], "dbc_by_channel": {"1": str(dbc)}}},
            "params": {"signals": ["ch1/BMS/PackVolt_mV"]},
        }
    )
    ctx_ref = flt["data"]["context_ref"]

    mapping = {
        "schema_version": "1.0",
        "dbc_fingerprints": [{"channel": 1, "sha256": sha, "path": str(dbc)}],
        "canonical_current_direction": "charge_positive",
        "bindings": [
            {
                "signal_key": "ch1/BMS/PackVolt_mV",
                "source_name": "PackVolt_mV",
                "frame_id": "0x180",
                "role": "pack_voltage",
                "source_unit": "mV",
                "unit": "V",
                "factor": 0.001,
                "offset": 0.0,
                "sign": 1,
                "confidence": 0.99,
                "review_required": False,
            },
            {
                "signal_key": "ch1/BMS/PackCurrent",
                "source_name": "PackCurrent",
                "frame_id": "0x180",
                "role": "pack_current",
                "source_unit": "A",
                "unit": "A",
                "factor": 1.0,
                "offset": 0.0,
                "sign": -1,
                "source_current_direction": "discharge_positive",
                "confidence": 0.95,
                "review_required": False,
            },
        ],
    }

    tb_in = {
        "schema_version": "1.0",
        "plugin_id": "analysis.role_range",
        "context_ref": ctx_ref,
        "mapping": mapping,
        "parameters": {"include_mean": True},
    }
    _validate_tb_def(tb_in, "Input")

    res = invoke_toolbox(tb_in)
    _validate_tb_def(res, "Result")
    rows = {r["cells"][0]: r for r in res["tables"][0]["rows"]}
    assert rows["Maximum"]["cells"][1] == pytest.approx(403.2, abs=1e-6)
    assert rows["Minimum"]["cells"][1] == pytest.approx(398.0, abs=1e-6)
    assert rows["Mean"]["cells"][1] == pytest.approx(400.0, abs=1e-6)
    assert rows["Maximum"]["jump"]["signals"] == ["ch1/BMS/PackVolt_mV"]
    assert res["charts"][0]["kind"] == "envelope"
    assert len(res["charts"][0]["series"][0]["points"]) > 0

    # Sign flip check on directional current plugin (-1 turns discharge_positive [10..30] into [-30..-10])
    cur_res = invoke_toolbox(
        {
            "schema_version": "1.0",
            "plugin_id": "analysis.current_summary",
            "context_ref": ctx_ref,
            "mapping": mapping,
            "parameters": {},
        }
    )
    _validate_tb_def(cur_res, "Result")
    c_rows = {r["cells"][0]: r["cells"][1] for r in cur_res["tables"][0]["rows"]}
    assert c_rows["Max Charge Current"] == pytest.approx(-10.0, abs=1e-6)
    assert c_rows["Min (Peak Discharge) Current"] == pytest.approx(-30.0, abs=1e-6)
    assert c_rows["Net Charge Integral (A·s)"] == pytest.approx(-80.0, abs=1e-6)

    # Review-required binding blocks directional plugin with BAD_ARGS
    unreviewed_map = json.loads(json.dumps(mapping))
    unreviewed_map["bindings"][1]["source_current_direction"] = "unknown"
    unreviewed_map["bindings"][1]["review_required"] = True
    with pytest.raises(CliError) as exc_rev:
        invoke_toolbox(
            {
                "schema_version": "1.0",
                "plugin_id": "analysis.current_summary",
                "context_ref": ctx_ref,
                "mapping": unreviewed_map,
                "parameters": {},
            }
        )
    assert exc_rev.value.code == ERR_BAD_ARGS

    # Unknown plugin rejected with UNSUPPORTED
    with pytest.raises(CliError) as exc_unk:
        invoke_toolbox({**tb_in, "plugin_id": "evil.exec_script"})
    assert exc_unk.value.code == ERR_UNSUPPORTED

    # Real CLI subprocess `python -m cli toolbox list` and `toolbox run`
    p_list = subprocess.run([sys.executable, "-m", "cli", "toolbox", "list"], capture_output=True, text=True, check=False)
    assert p_list.returncode == 0, p_list.stderr
    assert any(p["id"] == "analysis.role_range" for p in json.loads(p_list.stdout)["plugins"])

    req_file = tmp_path / "tb_req.json"
    req_file.write_text(json.dumps(tb_in), encoding="utf-8")
    p_run = subprocess.run(
        [sys.executable, "-m", "cli", "toolbox", "run", "--request", str(req_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_run.returncode == 0, p_run.stdout + p_run.stderr
    cli_res = json.loads(p_run.stdout)
    assert cli_res == res
