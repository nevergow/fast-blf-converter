"""Comprehensive tests for Roadmap N4: v2 Excel-like `derive` & named computed variables core."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from cli.cmd_stats import run_stats_or_eval
from cli.main import main as cli_main
from cli.schema import ERR_EXPR_ERROR, ERR_SIGNAL_NOT_FOUND
from cli.v2_expr_parse import parse_v2_expr_text
from cli.v2_schema import SCHEMA_VERSION_V2
from cli.v2_service import execute_v2_request, execute_v2_safe
from cli.v2_variables import (
    DbcBindingRecord,
    VariableStore,
    compute_dbc_fingerprint,
)
from tests.test_n2_v2_inspect import _validate_against_v2_schema, _write_blf_bytes


def _make_n4_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Synthetic BLF + DBC with 4 cell voltages, Voltage, Current at 1 Hz for t=0..9."""
    dbc_path = tmp_path / "n4_bms.dbc"
    dbc_path.write_text(
        'VERSION ""\n'
        "NS_ :\n"
        "BS_:\n"
        "BU_: BMS\n"
        "BO_ 256 PackMsg: 8 BMS\n"
        ' SG_ Voltage : 0|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n'
        ' SG_ Current : 16|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        "BO_ 257 Cells01: 8 BMS\n"
        ' SG_ Cell_V_1 : 0|16@1+ (0.001,0) [0|5] "V" Vector__XXX\n'
        ' SG_ Cell_V_2 : 16|16@1+ (0.001,0) [0|5] "V" Vector__XXX\n'
        ' SG_ Cell_V_3 : 32|16@1+ (0.001,0) [0|5] "V" Vector__XXX\n'
        ' SG_ Cell_V_4 : 48|16@1+ (0.001,0) [0|5] "V" Vector__XXX\n',
        encoding="utf-8",
    )

    frames: list[tuple[float, int, int, bytes]] = []
    for t in range(10):
        # Voltage = 400 + 2*t (rate = 2.0 V/s, v2 diff = 2.0 V), Current = 10 A
        v_raw = int(round((400.0 + 2.0 * t) / 0.1))
        c_raw = int(round(10.0 / 0.1))
        frames.append((float(t), 1, 256, struct.pack("<Hh4x", v_raw, c_raw)))
        # Cell_V_1..4: spread grows by 0.01 V per second (0.01 * t)
        c1 = 3300
        c2 = 3300 + 5 * t
        c3 = 3300 + 8 * t
        c4 = 3300 + 10 * t
        frames.append((float(t), 1, 257, struct.pack("<HHHH", c1, c2, c3, c4)))

    blf_path = tmp_path / "n4_run.blf"
    _write_blf_bytes(blf_path, frames)
    return blf_path, dbc_path


def test_v2_derive_excel_functions_glob_and_topological_chain(tmp_path: Path):
    blf_path, dbc_path = _make_n4_fixture(tmp_path)
    ws = tmp_path / "ws"
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # Out-of-order definitions: `Energy` depends on `Power`, `CellSpread` uses glob `Cell_V_*`,
    # `DiffV` uses v2 `diff`, `RollV` uses rolling_mean(..., "3s"), `ClipSpread` uses `clip` + `if`.
    req = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "derive",
        "context": {"source": src},
        "params": {
            "definitions": [
                {
                    "id": "Energy",
                    "unit": "kWs",
                    "ast": parse_v2_expr_text("cumtrapz(Power)"),
                },
                {
                    "id": "Power",
                    "unit": "kW",
                    "ast": parse_v2_expr_text("Voltage * Current / 1000"),
                },
                {
                    "id": "CellSpread",
                    "unit": "V",
                    "ast": parse_v2_expr_text("row_max([Cell_V_*]) - row_min([Cell_V_*])"),
                },
                {
                    "id": "DiffV",
                    "unit": "V",
                    "ast": parse_v2_expr_text("diff(Voltage)"),
                },
                {
                    "id": "RollV",
                    "unit": "V",
                    "ast": parse_v2_expr_text('rolling_mean(Voltage, "3s")'),
                },
            ]
        },
        "workspace": str(ws),
    }
    _validate_against_v2_schema(req, "DeriveRequest")
    res = execute_v2_request(req)
    _validate_against_v2_schema(res, "DeriveResponse")

    assert res["ok"] is True
    assert res["total_matched"] == 5
    assert res["returned"] == 5
    assert res["truncated"] is False

    by_name = {s["name"]: s for s in res["data"]["signals"]}
    assert by_name["Power"]["count"] == 10
    assert by_name["Power"]["valid_count"] == 10
    assert by_name["CellSpread"]["count"] == 10
    assert by_name["CellSpread"]["valid_count"] == 10
    # diff(Voltage) has NaN at t=0 -> 10 rows, 9 valid!
    assert by_name["DiffV"]["count"] == 10
    assert by_name["DiffV"]["valid_count"] == 9
    assert by_name["RollV"]["valid_count"] == 10

    # Cross-process reuse: filter on derived `CellSpread > 0.05` (t=6..9 -> 4 rows!)
    ref = res["data"]["context_ref"]
    flt = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"ref": ref},
        "params": {"condition": parse_v2_expr_text("CellSpread > 0.05")},
        "workspace": str(ws),
    })
    _validate_against_v2_schema(flt, "FilterResponse")
    assert flt["data"]["matched_rows"] == 4
    assert flt["data"]["segments"] == [{"start": 6.0, "end": 9.0, "duration": 3.0, "end_inclusive": True}]

    # Verify v2 `diff` vs v1 `diff` preservation:
    # v2 DiffV is 2.0 on t=1..9 -> filter `DiffV == 2` hits 9 rows
    flt_diff = execute_v2_request({
        "schema_version": "2.0",
        "command": "filter",
        "context": {"ref": ref},
        "params": {"condition": parse_v2_expr_text("DiffV == 2")},
        "workspace": str(ws),
    })
    assert flt_diff["data"]["matched_rows"] == 9

    # v1 CLI eval `diff(Voltage)` still works with v1 derivative semantics
    v1_res = run_stats_or_eval(
        command="eval",
        blf_paths=[str(blf_path)],
        dbc_specs=[f"1:{dbc_path}"],
        signals=None,
        expr="diff(Voltage)",
        name="v1_dVdt",
        unit="V/s",
    )
    assert v1_res["ok"] is True
    assert v1_res["results"][0]["max"] == pytest.approx(2.0, abs=1e-6)


def test_v2_derive_cycle_detection_and_cli_entry(tmp_path: Path, capsys):
    blf_path, dbc_path = _make_n4_fixture(tmp_path)
    ws = tmp_path / "ws2"
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # Indirect cycle: A -> B -> A must return EXPR_ERROR (exit 6)
    err_cyc, rc_cyc = execute_v2_safe({
        "schema_version": "2.0",
        "command": "derive",
        "context": {"source": src},
        "params": {
            "definitions": [
                {"id": "A", "unit": "V", "ast": parse_v2_expr_text("B + 1")},
                {"id": "B", "unit": "V", "ast": parse_v2_expr_text("A + 1")},
            ]
        },
        "workspace": str(ws),
    })
    _validate_against_v2_schema(err_cyc, "ErrorResponse")
    assert rc_cyc == 6
    assert err_cyc["error"]["code"] == ERR_EXPR_ERROR

    # Glob matching zero signals -> SIGNAL_NOT_FOUND (exit 5)
    err_glob, rc_glob = execute_v2_safe({
        "schema_version": "2.0",
        "command": "derive",
        "context": {"source": src},
        "params": {
            "definitions": [
                {"id": "Missing", "unit": "V", "ast": parse_v2_expr_text("row_max([NoSuch_*])")},
            ]
        },
        "workspace": str(ws),
    })
    assert rc_glob == 5
    assert err_glob["error"]["code"] == ERR_SIGNAL_NOT_FOUND

    # CLI derive entrypoint
    rc = cli_main([
        "derive",
        "--blf", str(blf_path),
        "--dbc", f"1:{dbc_path}",
        "--def", "Spread=row_max([Cell_V_*]) - row_min([Cell_V_*])",
        "--unit", "V",
        "--workspace", str(ws),
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(out, "DeriveResponse")
    assert out["data"]["signals"][0]["name"] == "Spread"
    assert out["data"]["signals"][0]["valid_count"] == 10


def test_named_variable_store_topology_invalidation_and_dbc_recovery(tmp_path: Path):
    _, dbc_a = _make_n4_fixture(tmp_path)
    dbc_a_moved = tmp_path / "moved_dir" / "renamed.dbc"
    dbc_a_moved.parent.mkdir(parents=True, exist_ok=True)
    dbc_a_moved.write_bytes(dbc_a.read_bytes())

    fp_a = compute_dbc_fingerprint(dbc_a)
    assert fp_a == compute_dbc_fingerprint(dbc_a_moved)

    store_path = tmp_path / "formula_variables.v1"
    store = VariableStore(store_path)

    v_pow = store.upsert(
        name="PackPower",
        expr="[PackV] * [PackI] / 1000",
        unit="kW",
        dbc_fingerprint=fp_a,
        slot_bindings={
            "PackV": DbcBindingRecord("PackV", "ch1/PackMsg/Voltage", "Voltage", 1, "0x100", "V"),
            "PackI": DbcBindingRecord("PackI", "ch1/PackMsg/Current", "Current", 1, "0x100", "A"),
        },
    )
    v_filt = store.upsert(name="PowerFiltered", expr="lowpass([PackPower], 0.2)", unit="kW")
    v_eng = store.upsert(name="Energy", expr="cumtrapz([PowerFiltered]) / 3600", unit="kWh")

    # Topological order: PackPower -> PowerFiltered -> Energy
    assert store.topological_order() == [v_pow.id, v_filt.id, v_eng.id]
    # Upstream invalidation: changing PackPower invalidates [PowerFiltered, Energy]
    assert store.downstream_dependents(v_pow.id) == [v_filt.id, v_eng.id]

    # Cycle detection: editing PackPower to reference Energy must fail cleanly
    with pytest.raises(Exception) as exc_cyc:
        store.upsert(var_id=v_pow.id, name="PackPower", expr="[Energy] + 1", unit="kW")
    assert getattr(exc_cyc.value, "code", None) == ERR_EXPR_ERROR

    # Rename keeps stable ID & key intact, persists across reload
    old_key = v_pow.key
    store.rename(v_pow.id, "TotalPower")
    reloaded = VariableStore(store_path)
    assert reloaded.get(v_pow.id).key == old_key
    assert reloaded.get(v_pow.id).name == "TotalPower"
    assert reloaded.downstream_dependents(v_pow.id) == [v_filt.id, v_eng.id]

    # DBC recovery on moved DBC (same SHA-256 fingerprint)
    cat_a = [
        {"key": "ch1/PackMsg/Voltage", "signal": "Voltage", "unit": "V", "message": "PackMsg", "frame_id": "0x100"},
        {"key": "ch1/PackMsg/Current", "signal": "Current", "unit": "A", "message": "PackMsg", "frame_id": "0x100"},
    ]
    rec_ok = reloaded.resolve_bindings_for_dbc(v_pow.id, [compute_dbc_fingerprint(dbc_a_moved)], cat_a)
    assert rec_ok["status"] == "bound"
    assert rec_ok["resolved"] == {"PackV": "ch1/PackMsg/Voltage", "PackI": "ch1/PackMsg/Current"}

    # Different DBC -> unbound with candidate suggestions
    cat_b = [
        {"key": "ch1/NewBMS/Voltage", "signal": "Voltage", "unit": "V", "message": "NewBMS", "frame_id": "0x200"},
        {"key": "ch1/NewBMS/BusCurrent", "signal": "BusCurrent", "unit": "A", "message": "NewBMS", "frame_id": "0x200"},
    ]
    rec_new = reloaded.resolve_bindings_for_dbc(v_pow.id, ["0" * 64], cat_b)
    assert rec_new["status"] == "unbound"
    assert "PackV" in rec_new["unbound"] and rec_new["unbound"]["PackV"][0]["key"] == "ch1/NewBMS/Voltage"
