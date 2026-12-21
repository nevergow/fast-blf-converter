"""Automated tests for headless CLI `export-report` (HTML / Parquet / CSV + AI annotations) (Roadmap 4.5)."""
from __future__ import annotations

import json
from pathlib import Path

from cli.main import main as cli_main
from cli.schema import SCHEMA_VERSION
from gui import report_html
from test_dbc_enum_native import recording as recording
from test_dbc_enum_session import PLAIN, STANDARD


def test_cli_export_report_html_with_title_conclusion_and_annotations(recording, tmp_path: Path, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]
    out_html = tmp_path / "ai_report.html"

    rc = cli_main([
        "export-report",
        "--blf", blf,
        "--dbc", f"1:{dbc1}",
        "--signal", STANDARD,
        "--signal", PLAIN,
        "--format", "html",
        "--output", str(out_html),
        "--title", "BMS 异常诊断报告",
        "--conclusion", "检测到 0.25s~0.50s 进入 Two 状态，需排查主接触器。",
        "--annotation", "0.25:0.5:OverTemp:Peak 11.0V",
        "--annotation", '{"start":0.75,"end":0.75,"label":"FaultDrop","peak":9.5,"note":"Single drop"}',
    ])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["command"] == "export-report"
    assert data["format"] == "html"
    assert Path(data["output_path"]).is_file()
    assert data["annotations_count"] == 2
    assert data["has_conclusion"] is True

    html_text = out_html.read_text(encoding="utf-8")
    assert report_html.is_self_contained(html_text)
    assert "BMS 异常诊断报告" in html_text
    assert "需排查主接触器" in html_text
    assert "OverTemp" in html_text
    assert "FaultDrop" in html_text


def test_cli_export_report_csv_and_parquet(recording, tmp_path: Path, capsys):
    blf = recording["blf_paths"][0]
    dbc1 = recording["dbc_by_channel"][1]

    for fmt in ("csv", "parquet"):
        out_dir = tmp_path / f"out_{fmt}"
        rc = cli_main([
            "export-report",
            "--blf", blf,
            "--dbc", f"1:{dbc1}",
            "--signal", STANDARD,
            "--format", fmt,
            "--output", str(out_dir),
            "--title", f"{fmt.upper()} Export",
            "--conclusion", "Summary note",
        ])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["ok"] is True
        assert data["format"] == fmt
        assert len(data["tables"]) >= 1
        assert Path(data["tables"][0]["path"]).is_file()
        assert Path(data["tables"][0]["path"]).suffix.lower() == f".{fmt}"
        assert Path(data["summary_path"]).is_file()
