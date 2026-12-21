"""Automated tests for headless CLI `find-events` subcommand (Roadmap 4.3)."""
from __future__ import annotations

import json

import pytest

from cli.main import main as cli_main
from cli.schema import ERR_BAD_ARGS, SCHEMA_VERSION
from test_dbc_enum_native import recording as recording
from test_dbc_enum_session import STANDARD


def test_cli_find_events_threshold_duration_and_state_changes(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]

    # STANDARD values: 10.0@0, 11.0@0.25, 11.0@0.5, 9.5@0.75, 11.5@1.0, 10.5@1.25
    # Condition > 10.8:
    #   run 1: [0.25, 0.5] duration=0.25 peak=11.0
    #   run 2: [1.0, 1.0] duration=0.0 peak=11.5
    rc = cli_main([
        "find-events", "--blf", blf, "--dbc", f"1:{dbc1}",
        "--condition", f"{STANDARD} > 10.8", "--min-duration", "0.2",
    ])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["command"] == "find-events"
    assert data["total_matched"] == 1
    assert data["truncated"] is False
    ev = data["events"][0]
    assert ev["start"] == pytest.approx(0.25)
    assert ev["end"] == pytest.approx(0.5)
    assert ev["duration"] == pytest.approx(0.25)
    assert ev["peak"] == pytest.approx(11.0)
    assert ev["peak_label"] == "Two"

    # State changes on STANDARD with max-events cap = 2 (total transitions: 0->2, 2->-1, -1->3, 3->1 = 4)
    rc2 = cli_main([
        "find-events", "--blf", blf, "--dbc", f"1:{dbc1}",
        "--signal", STANDARD, "--state-change", "--max-events", "2",
    ])
    assert rc2 == 0
    sdata = json.loads(capsys.readouterr().out)
    assert sdata["total_matched"] == 4
    assert sdata["returned"] == 2
    assert sdata["truncated"] is True
    assert sdata["events"][0]["from_label"] == "Zero"
    assert sdata["events"][0]["to_label"] == "Two"
    assert sdata["events"][1]["from_label"] == "Two"
    assert sdata["events"][1]["to_label"] == "Neg"

    # Invalid condition -> structured BAD_ARGS error
    rc_bad = cli_main(["find-events", "--blf", blf, "--dbc", f"1:{dbc1}", "--condition", "invalid syntax"])
    assert rc_bad != 0
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False and err["error"]["code"] == ERR_BAD_ARGS
