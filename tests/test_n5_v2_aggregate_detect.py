"""Golden-data tests for Roadmap N5: v2.0 `aggregate` and `detect` exact analysis."""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import pytest

from cli.main import main as cli_main
from cli.schema import ERR_BAD_ARGS, ERR_SIGNAL_NOT_FOUND
from cli.v2_expr_parse import parse_v2_expr_text
from cli.v2_schema import SCHEMA_VERSION_V2
from cli.v2_service import execute_v2_request, execute_v2_safe
from tests.test_n2_v2_inspect import _validate_against_v2_schema, _write_blf_bytes


def _make_n5_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Golden synthetic BLF + DBC (1 Hz, t = 0..10, 11 samples):
    - Current (A): [0, 0, 10, 20, 30, 30, 30, 10, 0, -20, -20]
        * min=-20 @ t=9 (earliest tie), max=30 @ t=4 (earliest tie)
        * edge rise >= 10 A/s: pairs (1->2: +10, 2->3: +10, 3->4: +10) -> start=1, end=4, dur=3, peak=+10, samples=4
        * edge fall >= 15 A/s: pairs (6->7: -20, 7->8: -10 [breaks!], 8->9: -20) -> two separate fall events!
        * threshold Current >= 20, min_duration=2 -> t=3..6 (dur=3, peak=30, peak_time=4, samples=4)
    - BMS_Mode (enum 0=Standby, 1=Drive, 2=Charge, 99=unknown):
        t=0..1: 0 (Standby)
        t=2..6: 1 (Drive)    -> persists 5s (2->7)
        t=7:    2 (Charge)   -> brief 1s (7->8)
        t=8..9: 0 (Standby)  -> persists 2s (8->10)
        t=10:   99 (unknown) -> raw=99, label=None
    """
    dbc_path = tmp_path / "n5_bms.dbc"
    dbc_path.write_text(
        'VERSION ""\n'
        "NS_ :\n"
        "BS_:\n"
        "BU_: BMS\n"
        "BO_ 256 PackMsg: 8 BMS\n"
        ' SG_ Current : 0|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        ' SG_ Voltage : 16|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n'
        ' SG_ BMS_Mode : 32|8@1+ (1,0) [0|255] "" Vector__XXX\n'
        'VAL_ 256 BMS_Mode 0 "Standby" 1 "Drive" 2 "Charge" ;\n',
        encoding="utf-8",
    )

    currents = [0.0, 0.0, 10.0, 20.0, 30.0, 30.0, 30.0, 10.0, 0.0, -20.0, -20.0]
    modes = [0, 0, 1, 1, 1, 1, 1, 2, 0, 0, 99]
    frames: list[tuple[float, int, int, bytes]] = []
    for t, (cur, mode) in enumerate(zip(currents, modes)):
        c_raw = int(round(cur / 0.1))
        v_raw = int(round(400.0 / 0.1))
        frames.append((float(t), 1, 256, struct.pack("<hHB3x", c_raw, v_raw, mode)))

    blf_path = tmp_path / "n5_golden.blf"
    _write_blf_bytes(blf_path, frames)
    return blf_path, dbc_path


def test_v2_aggregate_golden_metrics_and_group_by(tmp_path: Path):
    blf_path, dbc_path = _make_n5_fixture(tmp_path)
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # 1. Full ungrouped metrics check against independent Python math oracle
    req = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "aggregate",
        "context": {"source": src},
        "params": {
            "signals": ["ch1/PackMsg/Current"],
            "metrics": [
                {"id": "mn", "op": "min"},
                {"id": "mx", "op": "max"},
                {"id": "avg", "op": "mean"},
                {"id": "sd", "op": "std"},
                {"id": "p50", "op": "quantile", "q": 0.5},
                {"id": "p90", "op": "quantile", "q": 0.9},
                {"id": "area", "op": "trapz"},
                {"id": "tmin", "op": "argmin"},
                {"id": "tmax", "op": "argmax"},
                {"id": "hi_s", "op": "duration_where", "condition": parse_v2_expr_text("Current >= 20")},
            ],
        },
    }
    _validate_against_v2_schema(req, "AggregateRequest")
    res = execute_v2_request(req)
    _validate_against_v2_schema(res, "AggregateResponse")

    row = res["data"]["rows"][0]
    vals = [0.0, 0.0, 10.0, 20.0, 30.0, 30.0, 30.0, 10.0, 0.0, -20.0, -20.0]
    exp_mean = sum(vals) / len(vals)
    exp_std = math.sqrt(sum((v - exp_mean) ** 2 for v in vals) / len(vals))
    exp_trapz = sum(0.5 * (vals[i] + vals[i + 1]) * 1.0 for i in range(len(vals) - 1))

    assert row["count"] == 11
    assert row["valid_count"] == 11
    assert row["unit"] == "A"
    assert row["group"] == {"mode": "all"}
    assert row["values"]["mn"] == pytest.approx(-20.0)
    assert row["values"]["mx"] == pytest.approx(30.0)
    assert row["values"]["tmin"] == pytest.approx(9.0)   # earliest of t=9,10
    assert row["values"]["tmax"] == pytest.approx(4.0)   # earliest of t=4,5,6
    assert row["values"]["avg"] == pytest.approx(exp_mean, abs=1e-6)
    assert row["values"]["sd"] == pytest.approx(exp_std, abs=1e-6)
    assert row["values"]["p50"] == pytest.approx(10.0)
    assert row["values"]["area"] == pytest.approx(exp_trapz, abs=1e-6)
    # Current >= 20 at t=3,4,5,6 -> ZOH intervals [3,4),[4,5),[5,6),[6,7) = 4.0s
    assert row["values"]["hi_s"] == pytest.approx(4.0, abs=1e-6)

    # 2. group_by time_bucket (5s): [0,5), [5,10), [10,15) -> trapz sums MUST equal total exp_trapz!
    res_tb = execute_v2_request({
        "schema_version": "2.0",
        "command": "aggregate",
        "context": {"source": src},
        "params": {
            "signals": ["Current"],
            "metrics": [{"id": "area", "op": "trapz"}, {"id": "mx", "op": "max"}],
            "group_by": {"mode": "time_bucket", "width": "5s"},
        },
    })
    _validate_against_v2_schema(res_tb, "AggregateResponse")
    tb_rows = res_tb["data"]["rows"]
    assert len(tb_rows) == 3
    assert [r["group"]["start"] for r in tb_rows] == [0.0, 5.0, 10.0]
    total_bucket_trapz = sum(r["values"]["area"] or 0.0 for r in tb_rows)
    assert total_bucket_trapz == pytest.approx(exp_trapz, abs=1e-6)

    # 3. group_by enum (BMS_Mode): raw codes 0, 1, 2, 99 sorted ascending; unknown 99 has label=None
    res_en = execute_v2_request({
        "schema_version": "2.0",
        "command": "aggregate",
        "context": {"source": src},
        "params": {
            "signals": ["Current"],
            "metrics": [{"id": "mx", "op": "max"}, {"id": "area", "op": "trapz"}],
            "group_by": {"mode": "enum", "signal": "BMS_Mode"},
        },
    })
    _validate_against_v2_schema(res_en, "AggregateResponse")
    en_rows = res_en["data"]["rows"]
    assert [(r["group"]["raw"], r["group"]["label"]) for r in en_rows] == [
        (0, "Standby"),
        (1, "Drive"),
        (2, "Charge"),
        (99, None),
    ]
    assert sum(r["values"]["area"] or 0.0 for r in en_rows) == pytest.approx(exp_trapz, abs=1e-6)


def test_v2_detect_threshold_state_change_and_edge(tmp_path: Path, capsys):
    blf_path, dbc_path = _make_n5_fixture(tmp_path)
    src = {"blf_paths": [str(blf_path)], "dbc_by_channel": {"1": str(dbc_path)}}

    # 1. Threshold mode: Current >= 20, min_duration=2 -> t=3..6, dur=3, peak=30 @ t=4
    res_thr = execute_v2_request({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {
            "signal": "Current",
            "mode": "threshold",
            "op": "ge",
            "threshold": 20,
            "min_duration": 2.0,
        },
    })
    _validate_against_v2_schema(res_thr, "DetectResponse")
    assert res_thr["total_matched"] == 1
    ev = res_thr["data"]["events"][0]
    assert ev["start"] == 3.0 and ev["end"] == 6.0 and ev["duration"] == 3.0
    assert ev["peak"] == 30.0
    assert ev["detail"]["peak_time"] == 4.0
    assert ev["detail"]["samples"] == 4
    assert ev["detail"]["peak_unit"] == "A"

    # 2. State change mode: all 4 transitions vs min_duration=2 filtering out brief 1s Charge state
    res_sc_all = execute_v2_request({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {"signal": "BMS_Mode", "mode": "state_change"},
    })
    _validate_against_v2_schema(res_sc_all, "DetectResponse")
    assert res_sc_all["total_matched"] == 4
    evs = res_sc_all["data"]["events"]
    assert [(e["start"], e["detail"]["from_raw"], e["detail"]["to_raw"], e["detail"]["to_label"]) for e in evs] == [
        (2.0, 0, 1, "Drive"),
        (7.0, 1, 2, "Charge"),
        (8.0, 2, 0, "Standby"),
        (10.0, 0, 99, None),
    ]
    assert all(e["duration"] == 0.0 for e in evs)

    res_sc_min = execute_v2_request({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {"signal": "BMS_Mode", "mode": "state_change", "min_duration": 2.0},
    })
    assert [(e["start"], e["detail"]["to_label"]) for e in res_sc_min["data"]["events"]] == [
        (2.0, "Drive"),
        (8.0, "Standby"),
    ]

    # 3. Edge mode: rise >= 10 A/s -> single contiguous ramp [1, 4], dur=3, peak=+10 A/s, samples=4
    res_rise = execute_v2_request({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {
            "signal": "Current",
            "mode": "edge",
            "direction": "rise",
            "slope_threshold": 10.0,
        },
    })
    _validate_against_v2_schema(res_rise, "DetectResponse")
    assert res_rise["total_matched"] == 1
    er = res_rise["data"]["events"][0]
    assert er["start"] == 1.0 and er["end"] == 4.0 and er["duration"] == 3.0
    assert er["peak"] == pytest.approx(10.0)
    assert er["detail"]["samples"] == 4
    assert er["detail"]["peak_unit"] == "A/s"

    # Edge fall >= 15 A/s -> two separate falls: [6, 7] and [8, 9] with peak = -20 A/s
    res_fall = execute_v2_request({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {
            "signal": "Current",
            "mode": "edge",
            "direction": "fall",
            "slope_threshold": 15.0,
            "limit": 1,
        },
    })
    _validate_against_v2_schema(res_fall, "DetectResponse")
    assert res_fall["total_matched"] == 2
    assert res_fall["returned"] == 1
    assert res_fall["truncated"] is True
    assert res_fall["data"]["events"][0]["peak"] == pytest.approx(-20.0)

    # 4. CLI aggregate & detect smoke
    rc_a = cli_main([
        "aggregate",
        "--blf", str(blf_path),
        "--dbc", f"1:{dbc_path}",
        "--signal", "Current",
        "--metric", "mx:max",
        "--metric", "p90:quantile:0.9",
    ])
    assert rc_a == 0
    pa = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(pa, "AggregateResponse")
    assert pa["data"]["rows"][0]["values"]["mx"] == pytest.approx(30.0)

    rc_d = cli_main([
        "detect",
        "--blf", str(blf_path),
        "--dbc", f"1:{dbc_path}",
        "--signal", "Current",
        "--mode", "edge",
        "--direction", "rise",
        "--slope-threshold", "10",
    ])
    assert rc_d == 0
    pd = json.loads(capsys.readouterr().out)
    _validate_against_v2_schema(pd, "DetectResponse")
    assert pd["total_matched"] == 1

    # 5. Invalid mode/params error check
    err, rc_err = execute_v2_safe({
        "schema_version": "2.0",
        "command": "detect",
        "context": {"source": src},
        "params": {"signal": "Current", "mode": "state_change", "op": "gt"},
    })
    assert rc_err == 2 and err["error"]["code"] == ERR_BAD_ARGS
