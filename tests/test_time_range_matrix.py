"""问题 2 回归矩阵：独立/混合数据源的适配、缩放、平移与范围同步。

矩阵（见 ``test_single_source_matrix`` / ``test_mixed_source_matrix``）：

* 仅 BLF
* 仅 MDF（.mf4）
* 仅 Excel（.xlsx）
* 仅 CSV
* BLF + MDF
* BLF + Excel
* MDF + CSV
* MDF + Excel
* 多个同类型数据源：2 × MF4、2 × XLSX、2 × CSV

每个组合都在真实 ``PreviewWorkspace`` / ``PlotCanvas`` 上验证：适配范围等于会话真实
时间范围、滚轮缩放、框选缩放、左右平移到两端、恢复全局视图。混合/外部组合还验证
非零起始时间、时间偏移、删除数据源/重新导入后的范围收缩与重新适配。
"""
from __future__ import annotations

import os
import struct
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QPointF

import fast_blf_core as core
from gui import external_data_panel, external_recipes, plot_view
from gui.plot_session_range import snapshot_session_range
from tests.test_export_formula import app  # noqa: F401

BLF_EPOCH_S = 1_704_067_200  # tests/make_plot_perf_fixture.py 的 EPOCH_S（2024-01-01 UTC）
BLF_BASE = datetime(2024, 1, 1, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# fixture builders
# ---------------------------------------------------------------------------
def _build_mf4(path: Path, *, samples: int = 8, start_s: float = BLF_EPOCH_S,
               group: str = "Inverter_10ms") -> Path:
    """生成一份合法的 ASAM MDF 4.10 文件（HL -> DL -> DZ 转置 + 虚拟主时间）。"""
    buf = bytearray(64)
    buf[0:8] = b"MDF     "
    buf[8:16] = b"4.10    "
    buf[16:24] = b"FBLFTEST"
    struct.pack_into("<H", buf, 28, 410)

    def align8() -> None:
        while len(buf) % 8 != 0:
            buf.append(0)

    def add_block(tag: bytes, links: list[int], data: bytes) -> int:
        align8()
        off = len(buf)
        length = 24 + len(links) * 8 + len(data)
        buf.extend(tag)
        buf.extend(struct.pack("<IQQ", 0, length, len(links)))
        for link in links:
            buf.extend(struct.pack("<Q", link))
        buf.extend(data)
        align8()
        return off

    def patch_link(blk_off: int, link_idx: int, target: int) -> None:
        struct.pack_into("<Q", buf, blk_off + 24 + link_idx * 8, target)

    def add_tx(text: str) -> int:
        return add_block(b"##TX", [], text.encode("utf-8") + b"\x00")

    def add_cc_linear(offset: float, factor: float) -> int:
        data = bytearray(24 + 16)
        data[0] = 1
        struct.pack_into("<H", data, 6, 2)
        struct.pack_into("<dd", data, 24, offset, factor)
        return add_block(b"##CC", [0, 0, 0, 0], bytes(data))

    def make_cn(cn_type: int, sync_type: int, data_type: int, bit_off: int,
                byte_off: int, bit_cnt: int) -> bytes:
        data = bytearray(40)
        data[0] = cn_type
        data[1] = sync_type
        data[2] = data_type
        data[3] = bit_off
        struct.pack_into("<IIII", data, 4, byte_off, bit_cnt, 0, 0)
        return bytes(data)

    hd_data = bytearray(32)
    start_ns = int(round(float(start_s) * 1_000_000_000))
    struct.pack_into("<QhhB", hd_data, 0, start_ns, 480, 0, 0x02)
    hd_off = add_block(b"##HD", [0, 0, 0, 0, 0, 0], bytes(hd_data))
    assert hd_off == 64

    tx_group = add_tx(group)
    tx_t = add_tx("time")
    tx_v = add_tx("DcBusVoltage")
    tx_i = add_tx("DcBusCurrent")
    tx_uv = add_tx("V")
    tx_ui = add_tx("A")
    cc_t = add_cc_linear(0.0, 0.01)  # 10 ms 虚拟主时间
    cc_v = add_cc_linear(0.0, 0.1)
    cc_i = add_cc_linear(-100.0, 0.5)

    cn_i = add_block(b"##CN", [0, 0, tx_i, 0, cc_i, 0, tx_ui, 0], make_cn(0, 0, 0, 0, 2, 16))
    cn_v = add_block(b"##CN", [cn_i, 0, tx_v, 0, cc_v, 0, tx_uv, 0], make_cn(0, 0, 0, 0, 0, 16))
    cn_t = add_block(b"##CN", [cn_v, 0, tx_t, 0, cc_t, 0, 0, 0], make_cn(3, 1, 0, 0, 0, 0))

    raw = bytearray()
    for k in range(int(samples)):
        raw.extend(struct.pack("<HH", 4000 + k * 10, 200 + k * 2))
    cols = 4
    rows = len(raw) // cols
    transposed = bytearray(len(raw))
    for c in range(cols):
        for r in range(rows):
            transposed[c * rows + r] = raw[r * cols + c]
    compressed = zlib.compress(bytes(transposed))
    dz_data = b"DT" + bytes([1, 0]) + struct.pack("<IQQ", cols, len(raw), len(compressed)) + compressed
    dz_off = add_block(b"##DZ", [], dz_data)
    dl_off = add_block(b"##DL", [0, dz_off], bytes(8))
    hl_off = add_block(b"##HL", [dl_off], bytes(8))

    cg_data = bytearray(32)
    struct.pack_into("<Q", cg_data, 8, int(samples))
    struct.pack_into("<I", cg_data, 24, 4)
    cg_off = add_block(b"##CG", [0, cn_t, tx_group, 0, 0, 0], bytes(cg_data))
    dg_off = add_block(b"##DG", [0, cg_off, hl_off, 0], bytes(8))
    patch_link(hd_off, 0, dg_off)
    path.write_bytes(bytes(buf))
    return path


def _write_csv(path: Path, times, values) -> Path:
    lines = ["Time,Voltage(V)"]
    lines.extend(f"{t},{v}" for t, v in zip(times, values))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_xlsx(path: Path, times, values) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Time", "Voltage(V)"])
    for t, v in zip(times, values):
        ws.append([t, float(v)])
    wb.save(path)
    return path


def _iso(base: datetime, seconds: float) -> str:
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _add_external(mgr, session, path: Path, source_id: str, time_format: str = "relative_s"):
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


def _voltage_keys(rec) -> list[str]:
    return [str(item["key"]) for item in rec.signals if str(item["key"]).endswith("/Voltage")]


@pytest.fixture(scope="module")
def blf_bundle(tmp_path_factory):
    """用 make_plot_perf_fixture 生成一个带绝对时间戳的 BLF + DBC。"""
    from make_plot_perf_fixture import generate

    root = tmp_path_factory.mktemp("blf_time_range_matrix")
    manifest = generate(root, 64)
    selected = {m["name"]: [s["name"] for s in m["signals"]] for m in manifest["catalog"]}
    keys = [f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"] for s in m["signals"]]
    return {
        "blf": str(root / "plot_perf.blf"),
        "dbc": str(root / "plot_perf.dbc"),
        "selected": selected,
        "keys": keys,
        "duration_s": float(manifest["duration_us"]) / 1_000_000.0,
    }


def _blf_session(bundle, cache_dir: Path, *, extra_paths=(), extra_selected=None):
    cfg = {
        "blf_paths": [bundle["blf"], *[str(p) for p in extra_paths]],
        "dbc_by_channel": {1: bundle["dbc"]},
        "selected": {"1": bundle["selected"], **(extra_selected or {})},
        "time_format": "relative_s",
        "cache_dir": str(cache_dir),
    }
    session = core.open_plot_session(cfg)
    keys = list(bundle["keys"])
    for channel, messages in (extra_selected or {}).items():
        for message_name, signal_names in messages.items():
            keys.extend(f"ch{channel}/{message_name}/{sig}" for sig in signal_names)
    return session, cfg, keys


def _mdf_session(cache_dir: Path, *paths: Path, groups=("Inverter_10ms",), keys=None):
    selected = {"100": {g: ["DcBusVoltage"] for g in groups}}
    cfg = {
        "blf_paths": [str(p) for p in paths],
        "dbc_by_channel": {},
        "selected": selected,
        "time_format": "relative_s",
        "cache_dir": str(cache_dir),
    }
    session = core.open_plot_session(cfg)
    if keys is None:
        keys = [f"ch100/{g}/DcBusVoltage" for g in groups]
    session.add_signals(keys)
    return session, cfg, keys


def _external_session(cache_dir: Path):
    session = core.open_empty_plot_session(str(cache_dir))
    session.set_time_format("relative_s")
    return session, {"selected": {}, "time_format": "relative_s"}


def _open_ws(session, keys, cfg, *, width: int = 1100, height: int = 620):
    snap = snapshot_session_range(session, "relative_s")
    assert snap is not None
    ws = plot_view.PreviewWorkspace()
    ws.resize(width, height)
    ws.show()
    ws.set_session(session, session.info(), [], cfg, list(keys),
                   format_meta=snap["format_meta"], settings={"mode": "lanes"})
    return ws


def _close_ws(ws) -> None:
    if ws is not None:
        ws.close()
        ws.deleteLater()


def _assert_canvas_interactions(canvas, span: float) -> None:
    """在真实 PlotCanvas 上验证：适配、滚轮缩放、框选缩放、左右平移、恢复全局视图。"""
    eps = max(1e-6, span * 1e-4)
    canvas.fit_x()
    assert canvas._full == pytest.approx([0.0, span], abs=eps)
    assert canvas._view == pytest.approx([0.0, span], abs=eps)
    assert canvas.is_full_view()

    # 滚轮放大（中心）后视口严格变小且不越出完整范围；再缩小回全局。
    canvas.zoom_at(0.5, fetch=False)
    zoomed = list(canvas._view)
    assert zoomed[1] - zoomed[0] == pytest.approx(span * 0.5, rel=1e-3)
    assert zoomed[0] >= -eps and zoomed[1] <= span + eps
    canvas.zoom_at(2.0, fetch=False)
    assert canvas._view[1] - canvas._view[0] == pytest.approx(span, rel=1e-3)

    # 框选缩放：时间轴 25%..75%，纵向高度 10px（<16px => 仅缩 X 轴）。
    canvas.fit_x()
    rect = canvas._time_rect()
    assert rect.width() > 10 and rect.height() > 10
    mid_y = rect.center().y()
    anchor = QPointF(rect.left() + rect.width() * 0.25, mid_y - 5.0)
    pos = QPointF(rect.left() + rect.width() * 0.75, mid_y + 5.0)
    canvas._commit_selection(anchor, pos)
    boxed = list(canvas._view)
    assert boxed[0] == pytest.approx(span * 0.25, abs=0.02 * span)
    assert boxed[1] == pytest.approx(span * 0.75, abs=0.02 * span)

    # 左右平移：可以一路拖到最左 / 最右，且不会越过完整范围。
    canvas.pan_pixels(10_000.0, fetch=False)
    assert canvas._view[0] == pytest.approx(0.0, abs=eps)
    canvas.pan_pixels(-10_000.0, fetch=False)
    assert canvas._view[1] == pytest.approx(span, abs=eps)

    # 缩放后可以到达并浏览靠右的时间区间（旧 bug 中被旧 _full 夹回而不可达）。
    canvas.fit_x()
    canvas.set_view_window(span * 0.60, span * 0.95, coarse=False, push_undo=False)
    assert canvas._view[0] == pytest.approx(span * 0.60, abs=0.02 * span)
    canvas.pan_pixels(-10_000.0, fetch=False)
    assert canvas._view[1] == pytest.approx(span, abs=eps)
    canvas.pan_pixels(10_000.0, fetch=False)
    assert canvas._view[0] == pytest.approx(0.0, abs=eps)

    # 恢复全局视图（reset_view / fit_all）。
    canvas.reset_view(fetch=False)
    assert canvas._view == pytest.approx([0.0, span], abs=eps)
    assert canvas.is_full_view()
    canvas.fit_all()
    assert canvas._view == pytest.approx([0.0, span], abs=eps)
    assert not canvas._y_override


# ---------------------------------------------------------------------------
# 单数据源矩阵
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", ["blf", "mdf", "excel", "csv"])
def test_single_source_matrix(source, app, tmp_path, blf_bundle):
    ws = None
    session = None
    try:
        if source == "blf":
            session, cfg, keys = _blf_session(blf_bundle, tmp_path / "cache")
            session.add_signals(keys)
            expected = blf_bundle["duration_s"]
        elif source == "mdf":
            mf4 = _build_mf4(tmp_path / "only.mf4", samples=12)
            session, cfg, keys = _mdf_session(tmp_path / "cache", mf4)
            expected = 0.11  # 12 个 10ms 采样 => 0.11s
        else:
            # 非零起始时间 100s；只有数值列 Voltage 参与绘图。
            times = [100 + i for i in range(6)]
            values = [1.0 + 0.5 * i for i in range(6)]
            path = tmp_path / f"only.{'xlsx' if source == 'excel' else 'csv'}"
            (_write_xlsx if source == "excel" else _write_csv)(path, times, values)
            session, cfg = _external_session(tmp_path / "cache")
            mgr = external_data_panel.ExternalSourceManager()
            rec = _add_external(mgr, session, path, "only", "relative_s")
            keys = _voltage_keys(rec)
            expected = 5.0  # 非零起始被相对口径归一到 0..5s

        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        assert set(canvas.keys()) == set(keys)
        assert canvas._full == pytest.approx([0.0, expected], abs=1e-4)
        assert session.time_bounds()["t_max"] == pytest.approx(expected, abs=1e-4)
        _assert_canvas_interactions(canvas, expected)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


# ---------------------------------------------------------------------------
# 混合 / 多源矩阵
# ---------------------------------------------------------------------------
def test_mixed_blf_mdf_matrix(app, tmp_path, blf_bundle):
    """BLF + MDF（不含 Excel/CSV）：各自独立加载、范围合并、画布交互正常。"""
    ws = None
    session = None
    try:
        mf4 = _build_mf4(tmp_path / "mix.mf4", samples=8)
        session, cfg, keys = _blf_session(
            blf_bundle, tmp_path / "cache", extra_paths=[mf4],
            extra_selected={"100": {"Inverter_10ms": ["DcBusVoltage"]}},
        )
        session.add_signals(keys)
        span0 = session.time_bounds()
        span0 = float(span0["t_max"]) - float(span0["t_min"])
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        # MDF 的 HD 启动时间基于真实绝对时间，可能比 BLF 起点晚数小时；画布必须严格
        # 跟随会话真实范围，而不是停留在只含 BLF 的初始范围。
        assert canvas._full == pytest.approx([0.0, span0], abs=1e-3)
        assert span0 > blf_bundle["duration_s"]
        assert set(canvas.keys()) == set(keys)
        _assert_canvas_interactions(canvas, span0)

        # 时间口径切换后范围不变、绝对标签来自会话真实边界。
        ws.apply_time_format("absolute")
        assert canvas._full == pytest.approx([0.0, span0], abs=1e-3)
        abs_info = snapshot_session_range(session, "absolute")["info"]
        assert canvas._t_min_str == abs_info["t_min_str"]
        assert canvas._t_max_str == abs_info["t_max_str"]
        ws.apply_time_format("relative_s")
        assert canvas._view == pytest.approx([0.0, span0], abs=1e-3)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


def test_mixed_blf_excel_matrix(app, tmp_path, blf_bundle):
    """BLF + Excel（绝对时间戳，对齐 BLF 墙钟原点），随后删除 Excel 并重新适配。"""
    ws = None
    session = None
    try:
        session, cfg, keys = _blf_session(blf_bundle, tmp_path / "cache")
        session.add_signals(keys)
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        blf_span = float(session.time_bounds()["t_max"])
        assert canvas._full == pytest.approx([0.0, blf_span], abs=1e-4)

        xlsx = _write_xlsx(
            tmp_path / "mix.xlsx",
            [_iso(BLF_BASE, 1.0 + 0.5 * i) for i in range(5)],
            [1.0, 2.0, 3.0, 2.0, 1.0],
        )
        mgr = external_data_panel.ExternalSourceManager()
        rec = _add_external(mgr, session, xlsx, "mix", "iso")
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 3.0], abs=1e-4)
        canvas.fit_x()  # 点击「适配」后视口正确覆盖新的完整范围
        assert canvas._view == pytest.approx([0.0, 3.0], abs=1e-4)
        assert set(canvas.keys()) == set(keys)  # BLF 信号仍保留
        _assert_canvas_interactions(canvas, 3.0)

        # 删除外部源：范围收缩回 BLF 原始时长，不残留 3.0s 旧边界。
        session.remove_external_source(rec.source_id)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, blf_span], abs=1e-4)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, blf_span], abs=1e-4)
        _assert_canvas_interactions(canvas, blf_span)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


def test_mixed_mdf_csv_matrix(app, tmp_path):
    """MDF + CSV（相对时间、非零起始 100s），验证偏移、删除后重新适配。"""
    ws = None
    session = None
    try:
        mf4 = _build_mf4(tmp_path / "base.mf4", samples=8)
        session, cfg, keys = _mdf_session(tmp_path / "cache", mf4)
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        assert canvas._full == pytest.approx([0.0, 0.07], abs=1e-4)

        csv = _write_csv(tmp_path / "ext.csv", [100 + 2 * i for i in range(6)],
                         [1.0 + 0.1 * i for i in range(6)])
        mgr = external_data_panel.ExternalSourceManager()
        rec = _add_external(mgr, session, csv, "ext", "relative_s")
        assert ws.refresh_session_range() is True
        # CSV 相对时间 100..110s 落在同一会话时间轴上；MDF 范围仍保留。
        assert canvas._full == pytest.approx([0.0, 110.0], abs=1e-3)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 110.0], abs=1e-3)
        _assert_canvas_interactions(canvas, 110.0)

        # 时间偏移 -50s：外部源移到 50..60s，边界收缩到 60s。
        session.set_external_offset("ext", -50.0)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 60.0], abs=1e-3)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 60.0], abs=1e-3)
        _assert_canvas_interactions(canvas, 60.0)

        # 删除外部源：回到 MDF 自身 0.07s，不残留 60s。
        session.remove_external_source(rec.source_id)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 0.07], abs=1e-4)
        _assert_canvas_interactions(canvas, 0.07)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


def test_mixed_mdf_excel_matrix(app, tmp_path):
    """MDF + Excel（相对时间），验证偏移、删除后的范围与交互。"""
    ws = None
    session = None
    try:
        mf4 = _build_mf4(tmp_path / "base.mf4", samples=8)
        session, cfg, keys = _mdf_session(tmp_path / "cache", mf4)
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        assert canvas._full == pytest.approx([0.0, 0.07], abs=1e-4)

        xlsx = _write_xlsx(tmp_path / "ext.xlsx", [100 + i for i in range(6)],
                           [1.0 + 0.1 * i for i in range(6)])
        mgr = external_data_panel.ExternalSourceManager()
        rec = _add_external(mgr, session, xlsx, "ext", "relative_s")
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 105.0], abs=1e-3)
        _assert_canvas_interactions(canvas, 105.0)

        session.set_external_offset("ext", -95.0)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 10.0], abs=1e-3)
        _assert_canvas_interactions(canvas, 10.0)

        session.remove_external_source(rec.source_id)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 0.07], abs=1e-4)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 0.07], abs=1e-4)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


def test_multiple_mf4_sources_matrix(app, tmp_path):
    """多个同类型数据源：两个 MF4（不同消息、不同时长、不同起始时间）。"""
    ws = None
    session = None
    try:
        mf4_a = _build_mf4(tmp_path / "a.mf4", samples=8, start_s=BLF_EPOCH_S,
                           group="Inverter_10ms")
        mf4_b = _build_mf4(tmp_path / "b.mf4", samples=13, start_s=BLF_EPOCH_S + 50.0,
                           group="Charger_10ms")
        groups = ("Inverter_10ms", "Charger_10ms")
        session, cfg, keys = _mdf_session(tmp_path / "cache", mf4_a, mf4_b, groups=groups)
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        assert set(canvas.keys()) == set(keys)
        # 第二个文件从 +50s 开始、13 个采样 => 会话范围 0..50.12s。
        assert canvas._full == pytest.approx([0.0, 50.12], abs=1e-3)
        _assert_canvas_interactions(canvas, 50.12)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()


@pytest.mark.parametrize("kind", ["xlsx", "csv"])
def test_multiple_external_sources_matrix(kind, app, tmp_path):
    """多个同类型数据源：两个 Excel / 两个 CSV，验证增删后的范围同步。"""
    ws = None
    session = None
    try:
        writer = _write_xlsx if kind == "xlsx" else _write_csv
        path_a = writer(tmp_path / f"a.{kind}", [0 + i for i in range(6)],
                        [1.0 + 0.1 * i for i in range(6)])
        path_b = writer(tmp_path / f"b.{kind}", [10 + i for i in range(4)],
                        [2.0 + 0.1 * i for i in range(4)])
        session, cfg = _external_session(tmp_path / "cache")
        mgr = external_data_panel.ExternalSourceManager()
        rec_a = _add_external(mgr, session, path_a, "a", "relative_s")
        rec_b = _add_external(mgr, session, path_b, "b", "relative_s")
        keys = _voltage_keys(rec_a) + _voltage_keys(rec_b)
        ws = _open_ws(session, keys, cfg)
        app.processEvents()
        canvas = ws.canvas
        assert set(canvas.keys()) == set(keys)
        assert canvas._full == pytest.approx([0.0, 13.0], abs=1e-4)  # 10..13s 的第二源
        _assert_canvas_interactions(canvas, 13.0)

        # 删除第二个源：收缩到第一个源的 0..5s。
        session.remove_external_source(rec_b.source_id)
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 5.0], abs=1e-4)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 5.0], abs=1e-4)
        _assert_canvas_interactions(canvas, 5.0)

        # 重新导入同一文件：范围恢复扩展，不残留旧边界。
        mgr.add_or_update(rec_b, session=session)
        assert rec_b.status == "ready"
        assert ws.refresh_session_range() is True
        assert canvas._full == pytest.approx([0.0, 13.0], abs=1e-4)
        canvas.fit_x()
        assert canvas._view == pytest.approx([0.0, 13.0], abs=1e-4)
    finally:
        _close_ws(ws)
        if session is not None:
            session.close()
