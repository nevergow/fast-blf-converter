"""Stage C tests (C4, C5): Reusable declarative recipes, 20-row AI sample export,
and `.fbc` lightweight project session round-trip, directory move, and missing-file relocation.
"""
from __future__ import annotations

import json
import shutil
import struct
from pathlib import Path

import pytest

import fast_blf_core as core
from cli.schema import ERR_BAD_ARGS, CliError
from gui import external_recipes, presets as preset_store, project_session
from tests.test_n2_v2_inspect import _write_blf_bytes

ROOT = Path(__file__).resolve().parents[1]
RECIPE_SCHEMA = ROOT / "docs" / "schemas" / "external_recipe_v1.schema.json"
FBC_SCHEMA = ROOT / "docs" / "schemas" / "fbc_project_v1.schema.json"


def _validate_schema(instance: dict, schema_path: Path) -> None:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(instance)


def test_c4_recipe_persistence_auto_match_ambiguity_and_20_row_ai_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(tmp_path / "cfg"))
    preset_store._DIR_CACHE.clear()

    csv1 = tmp_path / "device_run1.csv"
    csv1.write_text(
        "Time,PackVolt (V),PackCurr (A)\n"
        + "\n".join(f"2026-01-01 00:00:{i:02d}.000,{400+i*0.1:.2f},{10+i*0.5:.2f}" for i in range(45))
        + "\n",
        encoding="utf-8",
    )
    insp1 = core.inspect_external_table(str(csv1), None, 50)

    # 1. AI sample export strictly capped at 20 raw rows!
    ai_sample = external_recipes.export_ai_sample_payload(insp1, max_rows=50)
    assert ai_sample["sample_rows_count"] == 20
    assert len(ai_sample["sample_rows"]) == 20

    # 2. Save recipe & validate against external_recipe_v1.schema.json
    rcp = external_recipes.make_default_recipe_from_inspect(insp1, name="Chroma_Cycler_A")
    _validate_schema(rcp, RECIPE_SCHEMA)
    external_recipes.save_recipe(rcp)

    # 3. Same-device new file auto-matches uniquely!
    csv2 = tmp_path / "device_run2.csv"
    csv2.write_text(
        "Time,PackVolt (V),PackCurr (A)\n2026-01-02 01:00:00.000,395.0,5.0\n",
        encoding="utf-8",
    )
    insp2 = core.inspect_external_table(str(csv2), None, 50)
    status, matched, _reason = external_recipes.match_recipes_for_inspect(insp2)
    assert status == "unique" and len(matched) == 1 and matched[0]["id"] == rcp["id"]

    # 4. Header changed -> status == "none" (opens preview)
    csv_changed = tmp_path / "device_changed.csv"
    csv_changed.write_text("Time,NewColX,NewColY\n2026-01-02 01:00:00.000,1,2\n", encoding="utf-8")
    st_chg, m_chg, _ = external_recipes.match_recipes_for_inspect(core.inspect_external_table(str(csv_changed), None, 50))
    assert st_chg == "none" and m_chg == []

    # 5. Competing recipe with same fingerprint -> status == "ambiguous"
    rcp2 = dict(rcp)
    rcp2["id"] = "rcp_competing_2"
    rcp2["name"] = "Chroma_Cycler_B"
    external_recipes.save_recipe(rcp2)
    st_amb, m_amb, _ = external_recipes.match_recipes_for_inspect(insp2)
    assert st_amb == "ambiguous" and len(m_amb) == 2

    # 6. Malicious / extra script field in pasted recipe JSON rejected cleanly
    bad_json = json.dumps({**rcp, "eval_script": "import os"})
    with pytest.raises(CliError) as exc_bad:
        external_recipes.parse_recipe_json_text(bad_json)
    assert exc_bad.value.code == ERR_BAD_ARGS


def test_c5_fbc_project_roundtrip_directory_move_and_missing_relocation(tmp_path: Path) -> None:
    proj_dir = tmp_path / "workspace_orig"
    data_dir = proj_dir / "data"
    data_dir.mkdir(parents=True)

    dbc = data_dir / "bus.dbc"
    dbc.write_text(
        'VERSION ""\nNS_ :\nBS_:\nBU_: BMS\n'
        "BO_ 256 Pack: 8 BMS\n"
        ' SG_ Volt : 0|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n',
        encoding="utf-8",
    )
    blf = data_dir / "drive.blf"
    _write_blf_bytes(blf, [(float(t), 1, 256, struct.pack("<H6x", 4000 + t)) for t in range(5)])
    ext = data_dir / "bench.csv"
    ext.write_text("Time,Temp\n2026-01-01 00:00:00.000,25.0\n2026-01-01 00:00:01.000,26.0\n", encoding="utf-8")

    insp = core.inspect_external_table(str(ext), None, 50)
    rcp = external_recipes.make_default_recipe_from_inspect(insp)
    fbc_path = proj_dir / "battery_test.fbc"

    payload = project_session.build_fbc_project(
        project_path=fbc_path,
        blf_paths=[str(blf)],
        dbc_by_channel={1: str(dbc)},
        external_sources=[
            {
                "source_id": "ext1",
                "path": str(ext),
                "sheet_name": None,
                "origin_unix_s": 1767225600.0,
                "time_offset_s": 1.25,
                "recipe": rcp,
            }
        ],
        computed_signals=[{"key": "calc/p1", "name": "Power", "expr": "[Volt]*2", "unit": "W"}],
        variables=[{"id": "v1", "name": "V1", "expr": "[Volt]"}],
        reference_lines=[{"signal": "ch1/Pack/Volt", "value": 410.0, "label": "Max"}],
        view_state={
            "selected_order": ["ch1/Pack/Volt", "ext/ext1/Temp"],
            "view_mode": "lanes",
            "lane_heights": {"ch1/Pack/Volt": 0.6, "ext/ext1/Temp": 0.4},
            "x_range": [0.0, 4.0],
            "cursors": {"a": 1.0, "b": 3.0},
            "tabs": [{"title": "Overview"}],
            "active_tab": 0,
        },
        mapping_snapshot={"source_path": None, "mapping": {"schema_version": "1.0"}},
    )
    _validate_schema(payload, FBC_SCHEMA)
    # Relative paths stored & lightweight (< 16 KiB, zero raw waveform arrays!)
    assert payload["blf_sources"][0]["is_relative"] is True
    assert payload["blf_sources"][0]["path"] == "data/drive.blf"
    saved = project_session.save_fbc_project(fbc_path, payload)
    assert saved.stat().st_size < 16384

    # 1. Move ENTIRE project directory to a brand new location -> restores 100% cleanly!
    moved_dir = tmp_path / "workspace_moved_elsewhere"
    shutil.move(str(proj_dir), str(moved_dir))
    moved_fbc = moved_dir / "battery_test.fbc"
    loaded = project_session.load_fbc_project(moved_fbc)
    assert loaded["missing"] == []
    assert loaded["fingerprint_warnings"] == []
    assert loaded["resolved_blfs"][0]["exists"] is True
    assert loaded["resolved_externals"][0]["time_offset_s"] == pytest.approx(1.25)
    assert loaded["project"]["view_state"]["cursors"] == {"a": 1.0, "b": 3.0}

    # 2. Simulate one missing external source file -> detected cleanly, then manually relocated!
    reloc_dir = tmp_path / "relocated_archive"
    reloc_dir.mkdir()
    moved_ext = moved_dir / "data" / "bench.csv"
    new_ext = reloc_dir / "bench_renamed.csv"
    shutil.move(str(moved_ext), str(new_ext))

    loaded_miss = project_session.load_fbc_project(moved_fbc)
    assert len(loaded_miss["missing"]) == 1
    assert loaded_miss["missing"][0]["kind"] == "external"

    relocated = project_session.relocate_source_in_project(
        loaded_miss, kind="external", index=0, new_path=new_ext
    )
    assert relocated["missing"] == []
    assert relocated["resolved_externals"][0]["exists"] is True
    assert relocated["resolved_externals"][0]["fingerprint_ok"] is True

    # 3. Corrupt .fbc raises recoverable CliError without crashing
    bad_fbc = tmp_path / "corrupt.fbc"
    bad_fbc.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(CliError) as exc_cor:
        project_session.load_fbc_project(bad_fbc)
    assert exc_cor.value.code == ERR_BAD_ARGS


def test_c1_c5_external_only_session_and_mainwindow_drop_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify standalone external-only PlotSession (zero BLF) and MainWindow unified drop + .fbc save/open."""
    from PySide6.QtWidgets import QApplication
    from gui import main as gui_main

    root_iso = tmp_path / "iso"
    for d in (root_iso / "home", root_iso / "cfg", root_iso / "log", root_iso / "tmp"):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(root_iso / "home"))
    monkeypatch.setenv("FBLF_CONFIG_DIR", str(root_iso / "cfg"))
    monkeypatch.setenv("FAST_BLF_LOG_DIR", str(root_iso / "log"))
    monkeypatch.setenv("TMPDIR", str(root_iso / "tmp"))
    monkeypatch.setenv("FBLF_NO_RESTORE_WORKSPACE", "1")
    monkeypatch.setenv("FBLF_NO_AUTO_UPDATE", "1")
    preset_store._DIR_CACHE.clear()

    csv_p = tmp_path / "standalone_bench.csv"
    csv_p.write_text(
        "Time,PackVolt (V)\n2026-01-01 00:00:00.000,398.0\n2026-01-01 00:00:01.000,402.5\n",
        encoding="utf-8",
    )

    # 1. Standalone external-only Rust PlotSession (zero BLF!)
    sess = core.open_empty_plot_session(str(tmp_path / "ext_cache"))
    try:
        insp = core.inspect_external_table(str(csv_p), None, 50)
        rcp = external_recipes.make_default_recipe_from_inspect(insp)
        from gui import external_data_panel

        mgr = external_data_panel.ExternalSourceManager()
        rec = external_data_panel.ExternalSourceRecord(source_id="solo", path=str(csv_p), recipe=rcp)
        res = mgr.add_or_update(rec, session=sess)
        assert res["parsed_rows"] == 2
        sess.add_signals(["ext/solo/PackVolt"])
        view = sess.view_keys(0.0, 2.0, 100, ["ext/solo/PackVolt"])
        assert len(view["series"]) == 1
        assert max(view["series"][0]["max"]) == pytest.approx(402.5)
    finally:
        sess.close()

    # 2. Real MainWindow unified drop routing for .csv -> save .fbc -> reopen .fbc
    app = QApplication.instance() or QApplication(["pytest-c5-win"])
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    try:
        assert win._handle_external_files_drop([str(csv_p)]) is True
        app.processEvents()
        assert len(win.external_sources.list_sources()) == 1
        assert any(s.get("source_kind") == "external" for s in win._available_signals_for_computed())

        fbc_out = tmp_path / "gui_session.fbc"
        saved = win.save_fbc_project(str(fbc_out))
        assert saved is not None and saved.is_file()

        win.external_sources.clear()
        assert len(win.external_sources.list_sources()) == 0

        # Drag-drop .fbc restores external source cleanly!
        assert win._handle_external_files_drop([str(fbc_out)]) is True
        app.processEvents()
        assert len(win.external_sources.list_sources()) == 1
    finally:
        win.close()
        app.processEvents()

