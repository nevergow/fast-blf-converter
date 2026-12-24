"""独立/混合数据源时间范围同步回归（问题 2）。

覆盖：
* Rust 会话边界在外部源新增/偏移/删除后的重新计算（可扩也可缩）；
* 绝对时间戳外部源在 absolute 下的墙钟标签与 unix_s 下的 raw 坐标；
* GUI 画布在外部数据范围变化、时间口径切换后刷新 ``_full/_view/_raw_min``，
  适配后可平移/缩放到完整时间范围，删除数据源不残留旧边界；
* BLF + 外部数据混合时保留原始时间戳/墙钟，删除外部源后回到 BLF 范围。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import fast_blf_core as core
from gui import external_data_panel, external_recipes, plot_view
from gui.plot_session_range import snapshot_session_range
from tests.test_export_formula import app  # noqa: F401

BASE = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
BLF_BASE = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _write_csv(path, times, values, header=("Time", "Voltage(V)")):
    lines = [",".join(header)]
    for t, v in zip(times, values):
        lines.append(f"{t},{v}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _add_source(mgr, session, path, source_id, time_format):
    insp = core.inspect_external_table(str(path), None, 50)
    recipe = external_recipes.make_default_recipe_from_inspect(insp)
    recipe["time_config"]["format"] = time_format
    rec = external_data_panel.ExternalSourceRecord(
        source_id=source_id, path=str(path), recipe=recipe,
        file_sha256=str(insp.get("file_sha256") or ""),
    )
    mgr.add_or_update(rec, session=session)
    assert rec.status == "ready", rec.error_message
    return rec


def _iso(base: datetime, seconds: float) -> str:
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _wall(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)


def test_relative_external_bounds_recompute_on_add_offset_remove(tmp_path):
    a = _write_csv(tmp_path / "a.csv", [i for i in range(12)], [1.0 + i * 0.1 for i in range(12)])
    b = _write_csv(tmp_path / "b.csv", [50 + i for i in range(10)], [2.0 + i * 0.1 for i in range(10)])
    session = core.open_empty_plot_session(str(tmp_path / "cache"))
    try:
        session.set_time_format("relative_s")
        mgr = external_data_panel.ExternalSourceManager()
        _add_source(mgr, session, a, "src_a", "relative_s")
        bounds = session.time_bounds()
        assert bounds["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert bounds["t_max"] == pytest.approx(11.0, abs=1e-6)

        _add_source(mgr, session, b, "src_b", "relative_s")
        bounds = session.time_bounds()
        assert bounds["t_max"] == pytest.approx(59.0, abs=1e-6)

        # 偏移把数据移回 20..29s：边界必须收缩到基础源 ∪ 新范围，而不是保留旧最大值。
        session.set_external_offset("src_b", -30.0)
        bounds = session.time_bounds()
        assert bounds["t_max"] == pytest.approx(29.0, abs=1e-6)

        session.remove_external_source("src_b")
        bounds = session.time_bounds()
        assert bounds["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert bounds["t_max"] == pytest.approx(11.0, abs=1e-6)

        session.remove_external_source("src_a")
        bounds = session.time_bounds()
        assert bounds["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert bounds["t_max"] == pytest.approx(0.0, abs=1e-6)
    finally:
        session.close()


def test_absolute_external_bounds_survive_format_switches(tmp_path):
    a = _write_csv(tmp_path / "abs_a.csv", [_iso(BASE, i) for i in range(12)], [1.0] * 12)
    b = _write_csv(tmp_path / "abs_b.csv", [_iso(BASE, 50 + i) for i in range(10)], [2.0] * 10)
    session = core.open_empty_plot_session(str(tmp_path / "cache"))
    try:
        session.set_time_format("relative_s")
        mgr = external_data_panel.ExternalSourceManager()
        _add_source(mgr, session, a, "abs_a", "iso")
        _add_source(mgr, session, b, "abs_b", "iso")
        rel = session.time_bounds()
        assert rel["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert rel["t_max"] == pytest.approx(59.0, abs=1e-6)

        # 外部数据独立成会话时 raw 坐标从 0 开始，墙钟起点来自外部源 origin。
        session.set_time_format("absolute")
        absolute = session.time_bounds()
        assert _wall(absolute["t_min_str"]) == BASE
        assert _wall(absolute["t_max_str"]) == BASE + timedelta(seconds=59)
        session.set_time_format("unix_s")
        unix = session.time_bounds()
        assert unix["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert unix["t_max"] == pytest.approx(59.0, abs=1e-6)

        snap = snapshot_session_range(session, "absolute")
        assert snap is not None
        # 探测其他口径后会话必须恢复到调用方指定的口径。
        assert session.time_bounds()["t_min_str"] is not None
        assert snap["info"]["t_min_str"] == absolute["t_min_str"]
        assert snap["info"]["t_max_str"] == absolute["t_max_str"]
        assert snap["format_meta"]["abs_min_str"] == absolute["t_min_str"]
        assert snap["format_meta"]["abs_max_str"] == absolute["t_max_str"]

        snap = snapshot_session_range(session, "unix_s")
        assert snap["format_meta"]["raw_min"] == pytest.approx(0.0, abs=1e-6)
        assert snap["format_meta"]["raw_max"] == pytest.approx(59.0, abs=1e-6)
        assert snap["info"]["t_max"] == pytest.approx(59.0, abs=1e-6)

        # 删除后收缩：absolute 的末端标签不残留 59s。
        session.remove_external_source("abs_b")
        session.set_time_format("absolute")
        shrunk = session.time_bounds()
        assert _wall(shrunk["t_min_str"]) == BASE
        assert _wall(shrunk["t_max_str"]) == BASE + timedelta(seconds=11)
        session.set_time_format("unix_s")
        assert session.time_bounds()["t_max"] == pytest.approx(11.0, abs=1e-6)

        # 全部删除后回到空会话：不残留上一次的墙钟边界。
        session.remove_external_source("abs_a")
        session.set_time_format("absolute")
        empty = session.time_bounds()
        assert empty["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert empty["t_max"] == pytest.approx(0.0, abs=1e-6)
        # 空会话 `absolute` 允许回退到 epoch 占位标签，但绝不能残留上一次的 2026 墙钟。
        assert empty["t_min_str"] is None or empty["t_min_str"].startswith("1970-01-01")
        assert empty["t_max_str"] is None or empty["t_max_str"].startswith("1970-01-01")
    finally:
        session.close()


def test_canvas_range_follows_external_add_format_and_remove(app, tmp_path):  # noqa: F811
    a = _write_csv(tmp_path / "g_a.csv", [_iso(BASE, i) for i in range(12)],
                   [1.0 + i * 0.1 for i in range(12)])
    b = _write_csv(tmp_path / "g_b.csv", [_iso(BASE, 50 + i) for i in range(10)],
                   [2.0 + i * 0.1 for i in range(10)])
    session = core.open_empty_plot_session(str(tmp_path / "cache"))
    ws = None
    try:
        session.set_time_format("relative_s")
        mgr = external_data_panel.ExternalSourceManager()
        rec_a = _add_source(mgr, session, a, "g_a", "iso")
        keys = [s["key"] for s in rec_a.signals]
        snap = snapshot_session_range(session, "relative_s")
        cfg = {"selected": {}, "time_format": "relative_s"}
        ws = plot_view.PreviewWorkspace()
        ws.resize(1000, 620)
        ws.show()
        ws.set_session(session, session.info(), [], cfg, keys,
                       format_meta=snap["format_meta"], settings={"mode": "lanes"})
        canvas = ws.canvas
        assert canvas._full == pytest.approx([0.0, 11.0], abs=1e-6)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 11.0], abs=1e-6)

        # 第二次导入落在同一会话里：会话范围 0..59，但画布必须主动刷新（旧实现停留 0..11）。
        rec_b = _add_source(mgr, session, b, "g_b", "iso")
        b_keys = [s["key"] for s in rec_b.signals]
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 59.0], abs=1e-6)
        assert canvas._view == pytest.approx([0.0, 59.0], abs=1e-6)
        # 原有信号与显隐不被范围刷新清空。
        assert canvas.keys() == keys

        # 适配后能够到达右侧新区间；原来 max/full 仍为 11s 时会被夹回 [0, 11]。
        canvas.set_view_window(40.0, 55.0, coarse=False, push_undo=True)
        assert canvas._view == pytest.approx([40.0, 55.0], abs=1e-6)
        canvas.pan_pixels(10_000.0, fetch=False)
        assert canvas._view[0] == pytest.approx(0.0, abs=1e-6)  # 可一路平移到最左端
        canvas.pan_pixels(-10_000.0, fetch=False)
        assert canvas._view[1] == pytest.approx(59.0, abs=1e-6)  # 可平移到最右端

        # 切到 absolute：墙钟字符串刷新到 59s，不再停留在旧范围。
        ws.apply_time_format("absolute")
        assert canvas._full == pytest.approx([0.0, 59.0], abs=1e-6)
        assert canvas._t_min_str == "2026-01-01 00:00:00.000000"
        assert canvas._t_max_str == "2026-01-01 00:00:59.000000"

        # 切到 unix_s：raw 坐标来自会话（外部独立会话从 0 起），显示坐标 = raw − raw_min。
        ws.apply_time_format("unix_s")
        raw = session.time_bounds()
        assert raw["t_min"] == pytest.approx(0.0, abs=1e-6)
        assert raw["t_max"] == pytest.approx(59.0, abs=1e-6)
        assert canvas._raw_min == pytest.approx(raw["t_min"], abs=1e-3)
        disp = canvas._display_range()
        assert disp[0] == pytest.approx(raw["t_min"], abs=1e-3)
        assert disp[1] == pytest.approx(raw["t_max"], abs=1e-3)
        assert canvas._full == pytest.approx([0.0, 59.0], abs=1e-6)
        assert canvas.is_full_view()
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 59.0], abs=1e-6)

        # 删除第二个源后回到 11s：适配范围与视口同步收缩，不残留 59s 旧边界。
        session.remove_external_source("g_b")
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 11.0], abs=1e-6)
        assert canvas._view == pytest.approx([0.0, 11.0], abs=1e-6)
        disp = canvas._display_range()
        assert disp[0] == pytest.approx(raw["t_min"], abs=1e-3)
        assert disp[1] == pytest.approx(raw["t_min"] + 11.0, abs=1e-3)

        # 重新导入同一文件：范围恢复扩展，不残留 11s 旧边界，也不重复信号键。
        mgr.add_or_update(rec_b, session=session)
        assert rec_b.status == "ready"
        assert len(rec_b.signals) == 1
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 59.0], abs=1e-6)
        assert b_keys != keys
    finally:
        if ws is not None:
            ws.close()
            ws.deleteLater()
        session.close()


def test_mixed_blf_external_canvas_range_and_raw_origin(app, tmp_path):  # noqa: F811
    from make_plot_perf_fixture import generate

    manifest = generate(tmp_path / "fx", 64)
    keys = [f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"] for s in m["signals"]]
    cfg = {
        "blf_paths": [str(tmp_path / "fx/plot_perf.blf")],
        "dbc_by_channel": {1: str(tmp_path / "fx/plot_perf.dbc")},
        "selected": {"1": {m["name"]: [s["name"] for s in m["signals"]] for m in manifest["catalog"]}},
        "time_format": "relative_s",
        "cache_dir": str(tmp_path / "cache"),
    }
    session = core.open_plot_session(cfg)
    ws = None
    try:
        session.add_signals(keys)
        session.set_time_format("relative_s")
        abs_before = snapshot_session_range(session, "absolute")["info"]
        blf_span = session.time_bounds()["t_max"]
        snap = snapshot_session_range(session, "relative_s")
        ws = plot_view.PreviewWorkspace()
        ws.resize(1000, 620)
        ws.show()
        ws.set_session(session, session.info(), [], cfg, keys,
                       format_meta=snap["format_meta"], settings={"mode": "lanes"})
        canvas = ws.canvas
        canvas.fit_x()
        assert canvas._full == pytest.approx([0.0, blf_span], abs=1e-6)

        ext = _write_csv(tmp_path / "mix.csv",
                         [_iso(BLF_BASE, 1.0 + 0.5 * i) for i in range(5)],
                         [1.0, 2.0, 3.0, 2.0, 1.0])
        mgr = external_data_panel.ExternalSourceManager()
        rec = _add_source(mgr, session, ext, "mix", "iso")
        assert ws.refresh_session_range() is True
        # 外部绝对时间戳对齐到 BLF 的墙钟原点后，会话 span 扩到 3s，而不是被裁到 BLF 的 0.638s。
        assert canvas._full == pytest.approx([0.0, 3.0], abs=1e-6)
        assert canvas._view == pytest.approx([0.0, 3.0], abs=1e-6)
        assert canvas.keys() == keys  # BLF 信号仍保留

        ws.apply_time_format("unix_s")
        base_raw = BLF_BASE.timestamp()
        raw = session.time_bounds()
        assert raw["t_min"] == pytest.approx(base_raw, abs=1e-3)
        assert raw["t_max"] == pytest.approx(base_raw + 3.0, abs=1e-3)
        assert canvas._raw_min == pytest.approx(base_raw, abs=1e-3)
        disp = canvas._display_range()
        assert disp[0] == pytest.approx(base_raw, abs=1e-3)
        assert disp[1] == pytest.approx(base_raw + 3.0, abs=1e-3)
        assert canvas._full == pytest.approx([0.0, 3.0], abs=1e-6)

        # 调整外部源偏移：范围同步收缩/移动，raw 基准保持不变。
        session.set_external_offset("mix", -1.0)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 2.0], abs=1e-6)
        assert canvas._raw_min == pytest.approx(base_raw, abs=1e-3)
        raw = session.time_bounds()
        assert raw["t_max"] == pytest.approx(base_raw + 2.0, abs=1e-3)

        # 删除外部源后回到 BLF 原始范围，不残留 2s/3s 旧边界，墙钟标签恢复原值。
        session.remove_external_source(rec.source_id)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, blf_span], abs=1e-6)
        assert canvas._view == pytest.approx([0.0, blf_span], abs=1e-6)
        raw = session.time_bounds()
        assert raw["t_max"] == pytest.approx(base_raw + blf_span, abs=1e-3)
        ws.apply_time_format("absolute")
        assert canvas._t_min_str == abs_before["t_min_str"]
        assert canvas._t_max_str == abs_before["t_max_str"]
    finally:
        if ws is not None:
            ws.close()
            ws.deleteLater()
        session.close()
