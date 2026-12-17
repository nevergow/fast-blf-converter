#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.0.1 修复与增强端到端回归测试（覆盖 #1–#11a/b）。"""

from __future__ import annotations

import csv
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FBLF_NO_AUTO_UPDATE", "1")
os.environ.setdefault("FBLF_NO_RESTORE_WORKSPACE", "1")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import fast_blf_core as core
from gui import computed_expr, i18n, main as gui_main, plot_view, presets as preset_store, theme_tokens, ui_kit, updater


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_val_dbc(tmp_path: Path) -> Path:
    dbc = tmp_path / "bms_enum.dbc"
    dbc.write_text(
        'VERSION ""\n'
        'NS_ :\n'
        'BS_:\n'
        'BU_: BMS VCU\n'
        'BO_ 256 BMS_Status: 8 BMS\n'
        ' SG_ VehSpd : 0|16@1+ (0.1,0) [0|300] "km/h" VCU\n'
        ' SG_ BMS_State : 16|8@1+ (1,0) [0|7] "" VCU\n'
        ' SG_ CellV_01 : 24|8@1+ (0.01,3.0) [3|5.55] "V" VCU\n'
        ' SG_ CellV_02 : 32|8@1+ (0.01,3.0) [3|5.55] "V" VCU\n'
        ' SG_ CellV_03 : 40|8@1+ (0.01,3.0) [3|5.55] "V" VCU\n'
        'VAL_ 256 BMS_State 0 "Init" 1 "Precharge" 2 "Charging" 3 "Fault" ;\n',
        encoding="utf-8",
    )
    return dbc


def test_item1_timeline_slider_and_absolute_slicing(qapp, tmp_path):
    """#1: TimelineRangeSlider 交互 + scan time_bounds + convert 绝对时间切片。"""
    slider = ui_kit.TimelineRangeSlider()
    slider.resize(300, 56)
    slider.set_bounds(120.0, origin_epoch=1_700_000_000.0, reset_selection=True)
    assert slider.has_bounds()
    slider.set_absolute_mode(True)
    emitted: list[tuple[float, float]] = []
    slider.range_changed.connect(lambda a, b: emitted.append((a, b)))
    slider.set_range(10.0, 45.5, emit=True)
    assert emitted[-1] == (10.0, 45.5)

    blf = ROOT / "fixtures" / "multi_channel.blf"
    dbc = ROOT / "fixtures" / "demo.dbc"
    rep = core.scan([str(blf)], {1: str(dbc)}, lambda _p: None)
    tb = rep.get("time_bounds")
    assert isinstance(tb, dict)
    assert tb["t_min"] is not None and tb["t_max"] is not None
    assert tb["duration_s"] is not None and tb["duration_s"] >= 0.0

    # 绝对时间窗口截取（取前半段）
    t0 = float(tb["t_min"])
    t1 = float(tb["t_max"])
    if t1 > t0 + 0.05:
        mid = t0 + (t1 - t0) * 0.5
        out_dir = tmp_path / "abs_slice"
        res = core.convert(
            {
                "blf_paths": [str(blf)],
                "dbc_by_channel": {1: str(dbc)},
                "selected": {},
                "split_by_message": False,
                "resample_hz": None,
                "export_format": "csv",
                "time_format": "unix_s",
                "time_start_abs_s": t0,
                "time_end_abs_s": mid,
                "out_dir": str(out_dir),
                "temp_dir": str(tmp_path / "tmp_abs"),
            },
            lambda _p: None,
        )
        assert res["ok"] is True
        csv_path = Path(res["tables"][0]["path"])
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        assert rows
        ts_vals = [float(r["timestamp"]) for r in rows]
        assert min(ts_vals) >= t0 - 1e-6
        assert max(ts_vals) <= mid + 1e-6


def test_items_2_3_4_5_6_8_9_10_gui_fixes(qapp, tmp_path, monkeypatch):
    """#2/#3/#4/#5/#6/#8/#9/#10 GUI 综合回归测试。"""
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(preset_store, "config_dir", lambda: cfg_dir)
    monkeypatch.setattr(theme_tokens, "load_last_workspace", lambda: "preview")
    monkeypatch.setattr(theme_tokens, "save_last_workspace", lambda _m: None)
    win = gui_main.MainWindow()
    win.quiet_dialogs = True
    try:
        win.resize(1280, 800)
        win.show()
        qapp.processEvents()

        # #2: 左栏变窄时自动进入紧凑图标态，不裁切
        win._update_sidebar_compact_headers(230)
        assert win.btn_blf_accordion_add.text() == ""
        assert win.btn_blf_accordion_add.property("compact") == "true"
        assert win.preview_btn_add_dbc.text() == ""
        assert win.preview_btn_add_dbc.property("compact") == "true"
        win._update_sidebar_compact_headers(340)
        assert win.btn_blf_accordion_add.property("compact") == "false"
        assert win.preview_btn_add_dbc.property("compact") == "false"

        # #3: 视图标签页去掉外层边框盒子
        tab_qss = win.preview_workspace.tab_strip.styleSheet()
        assert "QFrame#viewTabWell { background: transparent; border: none; }" in tab_qss

        # #4: 左侧栏取消固定后点击画布自动收起
        win.btn_pin_sidebar.setChecked(False)
        assert win._sidebar_pinned is False
        assert win._preview_sidebar_open is True
        ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(20.0, 20.0),
            QPointF(20.0, 20.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.eventFilter(win.preview_workspace.canvas, ev)
        qapp.processEvents()
        assert win._preview_sidebar_open is False

        # #5 & #6: 设置右栏英文无裁切 + 图钉固定功能
        assert win.settings_drawer.target_width() >= 380
        assert hasattr(win.settings_drawer, "_pin_btn")
        assert win.settings_drawer._pin_btn.isVisibleTo(win.settings_drawer) is True
        win.set_language_mode("en", persist=False)
        win.settings_drawer.open_page("settings", animate=False)
        qapp.processEvents()
        scroll = win.settings_drawer._pages["settings"][1]
        body = scroll.widget()
        assert body.minimumSizeHint().width() <= win.settings_drawer.target_width()
        win.settings_drawer.set_pinned(True)
        qapp.processEvents()
        assert win._settings_drawer_pinned is True
        assert win._settings_scrim.isVisible() is False
        win.settings_drawer.set_pinned(False)
        qapp.processEvents()
        assert win._settings_scrim.isVisible() is True
        win.set_language_mode("zh", persist=False)

        # #8: 切换主题使用 QSS 缓存且正常完成
        win.set_theme_mode(theme_tokens.DARK_MODE, persist=False, animate=False)
        assert theme_tokens.DARK_MODE in gui_main._THEME_QSS_CACHE
        win.set_theme_mode(theme_tokens.LIGHT_MODE, persist=False, animate=False)
        assert theme_tokens.LIGHT_MODE in gui_main._THEME_QSS_CACHE

        # #9: 参考线按钮不再拼接数量，改用 hasRefLines 属性 + Tooltip
        ws = win.preview_workspace
        ws.add_reference_line(
            plot_view.ReferenceLine(id="r1", target_key="ch1/M/S", value=12.0, label="Limit")
        )
        assert ws.btn_ref_lines.text() == i18n.tr("参考线")
        assert ws.btn_ref_lines.property("hasRefLines") == "true"
        assert "(1)" in ws.btn_ref_lines.toolTip()

        # #10: DBC 栏徽章清晰标明 DBC 数量而非易误解的纯数字
        win.dbc_by_channel = {1: "a.dbc", 2: "b.dbc"}
        win._refresh_dbc_label()
        assert win.lbl_dbc_side_badge.text() == "2 DBC"
    finally:
        win.close()


def test_item7_windows_ps1_updater_and_mirror_candidates(tmp_path):
    """#7: Windows PowerShell 自更新脚本（UTF-8 BOM / 中文路径 / Wait-Process / 排除 configs）与镜像安全门禁。"""
    src_zip = tmp_path / "FastBLFConverter-portable.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("FastBLFConverter.exe", b"new-exe")
        zf.writestr("configs/default.json", b"{}")
    app_dir = tmp_path / "测试中文目录"
    app_dir.mkdir()
    script_path, _content = updater.prepare_windows_update_script(
        src_zip,
        app_dir,
        exe_name="FastBLFConverter.exe",
        pid=54321,
        stage_parent=tmp_path / "暂存目录",
    )
    assert script_path.suffix == ".ps1"
    raw = script_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text = script_path.read_text(encoding="utf-8-sig")
    assert "/XD configs" in text
    assert "FastBLFConverter.exe" in text
    assert "Get-Process -Id $waitPid" in text
    assert "timeout /t" not in text
    assert "测试中文目录" in text

    url = "https://github.com/nevergow/fast-blf-converter/releases/download/v1.0.1/FastBLFConverter-portable.zip"
    # 无 SHA-256 时绝不走第三方镜像
    cands_no_sha = updater.build_download_candidates(url, use_mirror=True, has_sha256=False)
    assert len(cands_no_sha) == 1 and cands_no_sha[0][1] == url
    # 有 SHA-256 且开启加速时优先尝试镜像并保留直连兜底
    cands_with_sha = updater.build_download_candidates(url, use_mirror=True, has_sha256=True)
    assert len(cands_with_sha) >= 2
    assert cands_with_sha[-1][1] == url


def test_item11a_dbc_enum_decoding_scan_preview_and_export(tmp_path):
    """#11a: DBC VAL_ 枚举映射透出到 parse_dbc / 游标格式化 / convert 附加 _text 列。"""
    dbc_path = _make_val_dbc(tmp_path)
    parsed = core.parse_dbc({1: str(dbc_path)})
    msgs = parsed["channels"]["1"]["messages"]
    sigs = {s["name"]: s for s in msgs[0]["signals"]}
    assert sigs["BMS_State"]["enum_values"] == {
        0: "Init",
        1: "Precharge",
        2: "Charging",
        3: "Fault",
    }

    # GUI 游标与图例枚举文本格式化
    meta = {"enum_values": {0: "Init", 2: "Charging"}, "factor": 1.0, "offset": 0.0}
    assert plot_view._lookup_enum_label(2.0, meta) == "Charging"
    assert plot_view._fmt_legend_val(2.0, enum_label="Charging") == "2.000 (Charging)"

    # 端到端导出：若 fixtures/demo.dbc 或带 VAL_ 的 DBC 解码导出附加 _text 列
    # 使用 fixtures/multi_channel.blf + 自定义带 VAL_ 的 DBC（给 demo 里的现有 ID 加 VAL_）
    demo_dbc_text = (ROOT / "fixtures" / "demo.dbc").read_text(encoding="utf-8")
    # 找出 demo.dbc 中首个 BO_ 和首个 SG_ 追加 VAL_
    val_dbc = tmp_path / "demo_with_val.dbc"
    first_bo_id = None
    first_sg_name = None
    for ln in demo_dbc_text.splitlines():
        s = ln.strip()
        if s.startswith("BO_ ") and first_bo_id is None:
            first_bo_id = s.split()[1]
        elif s.startswith("SG_ ") and first_bo_id is not None and first_sg_name is None:
            first_sg_name = s.split()[1]
            break
    assert first_bo_id and first_sg_name
    val_dbc.write_text(
        demo_dbc_text + f'\nVAL_ {first_bo_id} {first_sg_name} 0 "ZeroState" 1 "OneState" 10 "TenState" ;\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "enum_export"
    res = core.convert(
        {
            "blf_paths": [str(ROOT / "fixtures" / "multi_channel.blf")],
            "dbc_by_channel": {1: str(val_dbc)},
            "selected": {},
            "split_by_message": False,
            "resample_hz": None,
            "export_format": "csv",
            "time_format": "relative_s",
            "decode_enum_text": True,
            "out_dir": str(out_dir),
            "temp_dir": str(tmp_path / "tmp_enum"),
        },
        lambda _p: None,
    )
    assert res["ok"] is True
    with open(res["tables"][0]["path"], encoding="utf-8-sig") as fh:
        header = next(csv.reader(fh))
    assert any(h.endswith("_text") for h in header), f"预期包含 _text 状态列，实际表头：{header}"


def test_item11b_computed_wildcard_presets_and_export(tmp_path):
    """#11b: 通配符多信号聚合 + BMS 能量预设 + 全量 convert() 导出计算信号。"""
    preset_ids = {p.id for p in computed_expr.COMPUTED_PRESETS}
    assert {"energy_wh", "charge_wh", "discharge_wh", "capacity_ah", "cell_spread"} <= preset_ids

    catalog = [
        "ch1/BMS_Status/CellV_01",
        "ch1/BMS_Status/CellV_02",
        "ch1/BMS_Status/CellV_03",
        "ch1/BMS_Status/CellV_04",
    ]
    ast_dict, refs = computed_expr.compile_expression(
        "max([CellV_*]) - min([CellV_*])", catalog_keys=catalog
    )
    assert ast_dict["op"] == "binary" and ast_dict["fn_name"] == "sub"
    assert set(refs) == set(catalog)

    ast_spread, refs2 = computed_expr.compile_expression(
        "spread([CellV_*]) + mean([CellV_*])", catalog_keys=catalog
    )
    assert ast_spread["op"] == "binary"
    assert set(refs2) == set(catalog)

    # 端到端导出计算信号到 CSV（使用 fixtures/multi_channel.blf + demo.dbc）
    scan_rep = core.scan(
        [str(ROOT / "fixtures" / "multi_channel.blf")],
        {1: str(ROOT / "fixtures" / "demo.dbc")},
        lambda _p: None,
    )
    ch1_msgs = scan_rep["channels"]["1"]["messages"]
    picked_keys: list[str] = []
    for m in ch1_msgs:
        if m.get("frame_count", 0) > 0:
            for s in m.get("signals") or []:
                picked_keys.append(f"ch1/{m['name']}/{s['name']}")
                if len(picked_keys) >= 2:
                    break
        if len(picked_keys) >= 2:
            break
    assert len(picked_keys) >= 1
    spec = computed_expr.ComputedSignalSpec(
        key="calc/test_metric",
        name="TestPower",
        unit="kW",
        expr="A * 2.0",
        vars={"A": picked_keys[0]},
    )
    spec_json, _refs, _missing = computed_expr.build_rust_spec_json(spec, catalog_keys=picked_keys)
    out_dir = tmp_path / "comp_export"
    res = core.convert(
        {
            "blf_paths": [str(ROOT / "fixtures" / "multi_channel.blf")],
            "dbc_by_channel": {1: str(ROOT / "fixtures" / "demo.dbc")},
            "selected": {},
            "split_by_message": False,
            "resample_hz": None,
            "export_format": "csv",
            "time_format": "relative_s",
            "computed_signals": [spec_json],
            "out_dir": str(out_dir),
            "temp_dir": str(tmp_path / "tmp_comp"),
        },
        lambda _p: None,
    )
    assert res["ok"] is True
    with open(res["tables"][0]["path"], encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert rows and "TestPower" in rows[0]
