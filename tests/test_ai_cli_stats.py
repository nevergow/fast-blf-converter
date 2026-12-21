"""Automated tests for headless CLI `stats` and `eval` subcommands (Roadmap 4.2)."""
from __future__ import annotations

import json

import pytest

from cli.main import main as cli_main
from cli.schema import ERR_EXPR_ERROR, ERR_SIGNAL_NOT_FOUND, SCHEMA_VERSION
from test_dbc_enum_native import recording as recording
from test_dbc_enum_session import PLAIN, STANDARD


def test_cli_stats_full_and_windowed_with_enum_labels(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]

    # Full range stats on STANDARD (values: 10.0@0, 11.0@0.25, 11.0@0.5, 9.5@0.75, 11.5@1.0, 10.5@1.25)
    rc = cli_main(["stats", "--blf", blf, "--dbc", f"1:{dbc1}", "--signal", STANDARD, "--signal", PLAIN])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["command"] == "stats"
    by_key = {r["key"]: r for r in data["results"]}
    st = by_key[STANDARD]
    assert st["count"] == 6
    assert st["min"] == pytest.approx(9.5)
    assert st["t_min_val"] == pytest.approx(0.75)
    assert st["min_label"] == "Neg"
    assert st["max"] == pytest.approx(11.5)
    assert st["t_max_val"] == pytest.approx(1.0)
    assert st["first"] == pytest.approx(10.0)
    assert st["first_label"] == "Zero"
    assert st["last"] == pytest.approx(10.5)
    assert st["last_label"] == "RealOne"
    assert st["delta_y"] == pytest.approx(0.5)
    assert st["duration_s"] == pytest.approx(1.25)
    assert st["p95"] is not None and 11.0 <= st["p95"] <= 11.5
    assert st["integral"] is not None and st["integral"] > 10.0
    # Must NEVER dump raw arrays
    assert "t" not in st and "values" not in st

    # Windowed stats [0.25, 0.75]: samples 11.0@0.25, 11.0@0.5, 9.5@0.75
    rc2 = cli_main([
        "stats", "--blf", blf, "--dbc", f"1:{dbc1}",
        "--signal", STANDARD, "--start", "0.25", "--end", "0.75",
    ])
    assert rc2 == 0
    wdata = json.loads(capsys.readouterr().out)
    wst = wdata["results"][0]
    assert wst["count"] == 3
    assert wst["min"] == pytest.approx(9.5)
    assert wst["max"] == pytest.approx(11.0)
    assert wst["delta_y"] == pytest.approx(-1.5)
    assert wst["duration_s"] == pytest.approx(0.5)


def test_cli_eval_formula_and_error_codes(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]

    # Formula: (State - 10) * 2 -> raw values: 0, 2, 2, -1, 3, 1 -> min=-1, max=3
    rc = cli_main([
        "eval", "--blf", blf, "--dbc", f"1:{dbc1}",
        "--var", f"A={STANDARD}",
        "--expr", "(A - 10) * 2",
        "--name", "ScaledState", "--unit", "cnt",
    ])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["command"] == "eval"
    row = data["results"][0]
    assert row["name"] == "ScaledState"
    assert row["unit"] == "cnt"
    assert row["count"] == 6
    assert row["min"] == pytest.approx(-1.0)
    assert row["max"] == pytest.approx(3.0)
    assert row["delta_y"] == pytest.approx(1.0)

    # Error handling: bad formula syntax -> EXPR_ERROR
    rc_bad = cli_main(["eval", "--blf", blf, "--dbc", f"1:{dbc1}", "--var", f"A={STANDARD}", "--expr", "A + * 2"])
    assert rc_bad != 0
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False and err["error"]["code"] == ERR_EXPR_ERROR

    # Error handling: unknown signal -> SIGNAL_NOT_FOUND
    rc_nf = cli_main(["stats", "--blf", blf, "--dbc", f"1:{dbc1}", "--signal", "DoesNotExist"])
    assert rc_nf != 0
    err2 = json.loads(capsys.readouterr().out)
    assert err2["ok"] is False and err2["error"]["code"] == ERR_SIGNAL_NOT_FOUND
