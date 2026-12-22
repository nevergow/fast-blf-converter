"""Stage C tests (C1, C2, C3): External Excel/CSV bench data import, preview/cleaning,
time recognition, multi-source alignment, O(N) Δt shift, edge suggestion, and cross-source analysis.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

import fast_blf_core as core
from cli.toolbox_mapping import compute_file_sha256
from cli.toolbox_service import invoke_toolbox
from gui import (
    external_align_dialog,
    external_data_panel,
    external_import_dialog,
    external_recipes,
)
from tests.test_n2_v2_inspect import _write_blf_bytes


def _write_minimal_xlsx(path: Path, sheets: dict[str, list[list[object]]], *, date1904: bool = False) -> None:
    """Create a real multi-sheet .xlsx file using stdlib zipfile (zero openpyxl dep)."""
    import zipfile

    sheet_names = list(sheets.keys())
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{i+1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                for i in range(len(sheet_names))
            )
            + "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        d1904_attr = ' date1904="1"' if date1904 else ""
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<workbookPr{d1904_attr}/>"
            "<sheets>"
            + "".join(
                f'<sheet name="{nm}" sheetId="{i+1}" r:id="rId{i+1}"/>'
                for i, nm in enumerate(sheet_names)
            )
            + "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(
                f'<Relationship Id="rId{i+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i+1}.xml"/>'
                for i in range(len(sheet_names))
            )
            + "</Relationships>",
        )
        for sidx, (_nm, rows) in enumerate(sheets.items()):
            xml_rows = []
            for r_i, row in enumerate(rows, start=1):
                cells = []
                for c_i, val in enumerate(row):
                    col_letter = chr(ord("A") + c_i)
                    ref = f"{col_letter}{r_i}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        esc = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
                xml_rows.append(f'<row r="{r_i}">{"".join(cells)}</row>')
            zf.writestr(
                f"xl/worksheets/sheet{sidx+1}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>',
            )


def test_c1_c2_rust_inspect_preview_cap_messy_csv_and_multisheet_xlsx(tmp_path: Path) -> None:
    # 1. Messy CSV with BOM, comments, blank lines, wrapping backticks, Date+Time dual columns, >120 rows
    csv_path = tmp_path / "bench_messy.csv"
    lines = [
        "\ufeff# Chroma Battery Cycler Export",
        "// Test ID: LAB-01",
        "",
        "`Date`,`Time`,`BenchVolt (V)`,`BenchCurr (A)`",
    ]
    for i in range(120):
        curr = 30.0 if 20 <= i <= 40 else (float("nan") if i == 5 else 0.0)
        c_str = "`ERR`" if i == 5 else f"`{curr}`"
        lines.append(f"`2026/01/01`,`00:{i//60:02d}:{i%60:02d}.000`,`{400.0 + i * 0.1:.2f}`,{c_str}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    insp = core.inspect_external_table(str(csv_path), None, 50)
    assert insp["file_kind"] == "csv"
    assert insp["has_bom"] is True
    assert len(insp["preview_rows"]) == 50  # Strictly capped at <= 50 even for 124-line file!
    assert insp["suggested_header_row"] == 3
    assert insp["header_columns"] == ["Date", "Time", "BenchVolt (V)", "BenchCurr (A)"]
    # Auto-detected Date + Time dual-column merge!
    assert any(c["date_col_index"] == 0 and c["col_index"] == 1 for c in insp["time_candidates"])

    # 2. Multi-sheet Excel: Sheet2 has more valid rows -> auto-selected by Rust kernel!
    xlsx_path = tmp_path / "bench_multi.xlsx"
    _write_minimal_xlsx(
        xlsx_path,
        {
            "Meta": [["Device", "Neware"], ["Operator", "Lab"]],
            "Measurements": [
                ["Timestamp", "ChamberTemp"],
                *[[46023.0 + i / 86400.0, 25.0 + i * 0.5] for i in range(15)],
            ],
        },
    )
    xinsp = core.inspect_external_table(str(xlsx_path), None, 50)
    assert xinsp["file_kind"] == "xlsx"
    assert xinsp["selected_sheet"] == "Measurements"
    assert len(xinsp["sheets"]) == 2
    assert xinsp["time_candidates"][0]["format"] == "excel_serial_1900"

    # 3. Real Qt C2 ExternalImportDialog renders <= 50 rows & produces valid recipe
    app = QApplication.instance() or QApplication(["pytest-c2"])
    dlg = external_import_dialog.ExternalImportDialog(file_path=csv_path)
    dlg.show()
    app.processEvents()
    assert dlg.table.rowCount() == 50
    rcp = dlg.build_recipe()
    assert rcp["schema_version"] == "1.0"
    assert len(rcp["columns"]) >= 2
    dlg.close()


def test_c1_c3_mixed_blf_and_external_cross_formula_offset_and_edge_align(tmp_path: Path) -> None:
    # Build BLF with wall clock 2026-01-01 00:00:00 UTC: Current jumps 0 -> 50 A at t = 4.0s
    dbc = tmp_path / "bms.dbc"
    dbc.write_text(
        'VERSION ""\nNS_ :\nBS_:\nBU_: BMS\n'
        "BO_ 256 Pack: 8 BMS\n"
        ' SG_ BlfCurr : 0|16@1- (0.1,0) [-1000|1000] "A" Vector__XXX\n'
        ' SG_ BlfVolt : 16|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n',
        encoding="utf-8",
    )
    blf_frames = []
    for t in range(12):
        curr = 50.0 if t >= 4 else 0.0
        blf_frames.append((float(t), 1, 256, struct.pack("<hH4x", int(curr * 10), int(400.0 * 10))))
    blf = tmp_path / "run.blf"
    _write_blf_bytes(blf, blf_frames)

    # External bench CSV has clock drifted 2.0s EARLY (jump happens at t = 2.0s instead of 4.0s -> true Δt = +2.0s!)
    ext_csv = tmp_path / "bench_curr.csv"
    ext_lines = ["Timestamp,BenchCurr,BenchVolt"]
    for t in range(12):
        curr = 50.0 if t >= 2 else 0.0
        volt = 405.0 if t == 5 else 400.0  # Known spike preserved!
        ext_lines.append(f"2026-01-01 00:00:{t:02d}.000,{curr},{volt}")
    ext_csv.write_text("\n".join(ext_lines) + "\n", encoding="utf-8")

    session = core.open_plot_session(
        {
            "blf_paths": [str(blf)],
            "dbc_by_channel": {1: str(dbc)},
            "selected": {"1": {"Pack": ["BlfCurr", "BlfVolt"]}},
            "time_format": "relative_s",
            "cache_dir": str(tmp_path / "cache"),
        }
    )
    try:
        mgr = external_data_panel.ExternalSourceManager()
        insp = core.inspect_external_table(str(ext_csv), None, 50)
        rcp = external_recipes.make_default_recipe_from_inspect(insp)
        rec = external_data_panel.ExternalSourceRecord(source_id="bench01", path=str(ext_csv), recipe=rcp)
        res = mgr.add_or_update(rec, session=session)
        assert res is not None and res["parsed_rows"] == 12
        ext_curr_key = "ext/bench01/BenchCurr"
        ext_volt_key = "ext/bench01/BenchVolt"

        # 1. Auto-align edge suggestion detects exact Δt = +2.0s!
        sug = session.suggest_external_offset("ch1/Pack/BlfCurr", ext_curr_key, 10.0, 5)
        assert len(sug["candidates"]) >= 1
        assert sug["candidates"][0]["delta_t_s"] == pytest.approx(2.0, abs=1e-3)
        assert sug["candidates"][0]["confidence"] >= 0.9

        # 2. Apply Δt = +2.0s in memory (ZERO disk re-read!), verify spike & shifted time!
        shift_res = mgr.set_offset("bench01", 2.0, session=session)
        assert shift_res["time_offset_s"] == pytest.approx(2.0)

        # Cross-source Rust v2_derive: BlfCurr - BenchCurr should be 0.0 over overlap [2..11]!
        drv = session.v2_derive(
            json.dumps(
                {
                    "definitions": [
                        {
                            "key": "calc/curr_diff",
                            "id": "curr_diff",
                            "unit": "A",
                            "ast": {
                                "op": "call",
                                "fn": "sub",
                                "args": [
                                    {"op": "var", "key": "ch1/Pack/BlfCurr"},
                                    {"op": "var", "key": ext_curr_key},
                                ],
                            },
                        }
                    ],
                    "window_start_rel": 2.0,
                    "window_end_rel": 11.0,
                }
            )
        )
        assert drv[0]["count"] > 0
        agg = session.v2_aggregate(
            json.dumps(
                {
                    "signals": ["calc/curr_diff", ext_volt_key],
                    "metrics": [{"id": "min", "op": "min"}, {"id": "max", "op": "max"}, {"id": "at", "op": "argmax"}],
                    "window_start_rel": 2.0,
                    "window_end_rel": 11.0,
                }
            )
        )
        # Aligned current difference is 0 everywhere!
        assert agg[0]["values"]["min"] == pytest.approx(0.0, abs=1e-6)
        assert agg[0]["values"]["max"] == pytest.approx(0.0, abs=1e-6)
        # External voltage spike (405V, originally at t=5s) shifted by +2.0s -> now at t=7.0s!
        assert agg[1]["values"]["max"] == pytest.approx(405.0, abs=1e-6)
        assert agg[1]["values"]["at"] == pytest.approx(7.0, abs=1e-6)

        # 3. Verify C3 ExternalAlignDialog widget runs cleanly
        app = QApplication.instance() or QApplication(["pytest-c3"])
        adlg = external_align_dialog.ExternalAlignDialog(
            source_name="bench_curr.csv",
            current_offset_s=0.0,
            ref_signals=[{"key": "ch1/Pack/BlfCurr", "signal": "BlfCurr", "unit": "A"}],
            ext_signals=[{"key": ext_curr_key, "signal": "BenchCurr", "unit": "A"}],
            session=session,
        )
        adlg._on_suggest()
        assert adlg.offset_seconds() == pytest.approx(0.0, abs=1e-3) or abs(adlg.offset_seconds()) < 1e-3
        adlg.close()
    finally:
        session.close()
