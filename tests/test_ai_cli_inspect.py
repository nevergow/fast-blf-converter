"""Automated tests for headless CLI `inspect` and unified JSON schema v1.0 (Roadmap 4.1)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cli.main import main as cli_main
from cli.schema import ERR_FILE_NOT_FOUND, SCHEMA_VERSION
from test_dbc_enum_native import recording as recording


def test_cli_inspect_metadata_enums_filtering_and_compact_json(recording, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]
    dbc2 = recording["dbc_by_channel"][2]

    rc = cli_main(["inspect", "--blf", blf, "--dbc", f"1:{dbc1}", "--dbc", f"2:{dbc2}"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert "\n" not in out  # compact single-line JSON by default
    data = json.loads(out)
    assert data["ok"] is True
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["command"] == "inspect"
    assert data["summary"]["file_count"] == 1
    assert data["summary"]["total_frames"] == 11
    assert data["summary"]["duration_s"] == 1.25
    assert data["summary"]["channels"] == [1, 2]
    assert data["summary"]["total_signals"] >= 5

    by_key = {s["key"]: s for s in data["signals"]}
    assert "ch1/Twin/State" in by_key or any(k.endswith("/State") for k in by_key)
    enum_sigs = [s for s in data["signals"] if s.get("enum_values")]
    assert len(enum_sigs) == 3
    labels = {v for s in enum_sigs for v in s["enum_values"].values()}
    assert {"Zero", "RealOne", "Neg", "Two", "ExtendedZero", "ChannelTwoZero"}.issubset(labels)

    # Wildcard + keyword filter + limit cap
    rc2 = cli_main(["inspect", "--blf", blf, "--dbc", f"1:{dbc1}", "--keyword", "*_text", "--limit", "1"])
    assert rc2 == 0
    data2 = json.loads(capsys.readouterr().out)
    assert data2["summary"]["matched_signals"] == 2
    assert data2["summary"]["returned_signals"] == 1
    assert data2["summary"]["truncated"] is True


def test_cli_inspect_help_and_structured_errors(tmp_path: Path, capsys):
    # Structured error on missing BLF
    missing = str(tmp_path / "nope.blf")
    rc = cli_main(["inspect", "--blf", missing])
    assert rc != 0
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False
    assert err["schema_version"] == SCHEMA_VERSION
    assert err["error"]["code"] == ERR_FILE_NOT_FOUND

    # --help works via `python -m cli` subprocess with zero GUI/PySide6 dependency
    proc = subprocess.run(
        [sys.executable, "-m", "cli", "inspect", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--blf" in proc.stdout and "--keyword" in proc.stdout
