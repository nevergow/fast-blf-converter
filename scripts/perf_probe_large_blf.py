#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量计时探针：拆解「打开百 MB 级 BLF」链路上每个阶段的耗时。

用法::

    .venv/bin/python scripts/perf_probe_large_blf.py                 # 默认 fixtures/bench_xl.blf
    .venv/bin/python scripts/perf_probe_large_blf.py --blf fixtures/bench_huge.blf
    .venv/bin/python scripts/perf_probe_large_blf.py --json out.json --no-gui

测什么（每项独立计时，互不包含）::

    1. 文件扫描 / 建索引     core.scan
    2. DBC 解析              core.parse_dbc（长表）
    3. 缓存冷建 / 缓存命中    core.open_plot_session（独立临时 cache_dir，先冷后热）
    4. GUI 信号树构建         MainWindow.add_blf_paths → start_parse_signals → 信号树就绪
    5. 预览会话装配           start_plot_preview → 预览会话就绪（含 _on_plot_ok 装配）
    6. 首帧渲染               canvas.repaint()（离屏）

说明：脚本自带隔离 HOME / 配置目录 / 缓存目录，不会读写用户的真实设置；
需要可用的 ``fast_blf_core``（仓库 .venv）与 ``fixtures/bench.dbc``。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _prepare_env(tmp: Path) -> None:
    """在导入 GUI 之前把 HOME / 配置 / 日志 / 缓存全部指到临时目录。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["HOME"] = str(tmp)
    os.environ["FAST_BLF_CONFIG_DIR"] = str(tmp / "cfg")
    os.environ["FAST_BLF_LOG_DIR"] = str(tmp / "log")
    os.environ["TMPDIR"] = str(tmp / "tmp")
    os.makedirs(tmp / "tmp", exist_ok=True)
    os.environ["FBLF_NO_RESTORE_WORKSPACE"] = "1"
    os.environ["FBLF_NO_AUTO_UPDATE"] = "1"


def _selection_from_scan(scan: dict) -> tuple[dict, list[str]]:
    """把 core.scan() 的通道/消息/信号还原成 selected 结构与信号 key 列表。"""
    selected: dict[str, dict[str, list[str]]] = {}
    keys: list[str] = []
    for ch, info in (scan.get("channels") or {}).items():
        msgs: dict[str, list[str]] = {}
        for msg in info.get("messages") or []:
            names = [str(s.get("name")) for s in (msg.get("signals") or []) if s.get("name")]
            if names:
                msgs[str(msg.get("name"))] = names
                keys.extend(f"ch{ch}/{msg.get('name')}/{name}" for name in names)
        if msgs:
            selected[str(ch)] = msgs
    return selected, keys


def probe_core(blf: Path, dbc: Path, cache_dir: Path) -> dict:
    """核心层：scan / parse_dbc / 缓存冷建 / 缓存命中。"""
    import fast_blf_core as core

    result: dict[str, float] = {}

    dbc_map = {1: str(dbc), 2: str(dbc), 3: str(dbc)}

    t = time.perf_counter()
    scan = core.scan([str(blf)], dbc_map)
    result["scan_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    selected, keys = _selection_from_scan(scan)
    result["signals"] = len(keys)
    print(f"[core] scan              : {result['scan_ms']:8.1f} ms   signals={len(keys)}")

    t = time.perf_counter()
    plans = core.parse_dbc(dbc_map)
    result["parse_dbc_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(
        f"[core] parse_dbc (x3 ch) : {result['parse_dbc_ms']:8.1f} ms   "
        f"channels={len(plans.get('channels') or {})}"
    )

    base_cfg = {
        "blf_paths": [str(blf)],
        "dbc_by_channel": {1: str(dbc), 2: str(dbc), 3: str(dbc)},
        "time_format": "relative_s",
        "cache_dir": str(cache_dir),
        "cache_budget_mb": 1024,
    }

    cfg = {**base_cfg, "selected": selected}

    t = time.perf_counter()
    sess = core.open_plot_session(dict(cfg))
    result["session_cold_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    try:
        t = time.perf_counter()
        sess.add_signals(keys[:1])
        result["add_signals_1_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    finally:
        sess.close()
    print(
        f"[core] open_plot_session : {result['session_cold_ms']:8.1f} ms   (冷建缓存, "
        f"keys={len(keys)}); add_signals(1) {result['add_signals_1_ms']:.1f} ms"
    )

    t = time.perf_counter()
    sess2 = core.open_plot_session(dict(cfg))
    result["session_warm_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    try:
        keys2 = [str(it.get("key")) for it in (sess2.info_for_keys(keys).get("signals") or [])]
    finally:
        sess2.close()
    print(
        f"[core] open_plot_session : {result['session_warm_ms']:8.1f} ms   "
        f"(缓存命中, keys={len(keys2)})"
    )
    return result


def probe_gui(blf: Path, dbc: Path) -> dict:
    """GUI 层：MainWindow 构造 / 信号树 / 预览会话装配 / 首帧。"""
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from gui import i18n, main, theme_tokens

    app = QApplication([])
    i18n.install_on_app(app)
    theme_tokens.set_mode(theme_tokens.LIGHT_MODE)

    result: dict[str, float] = {}

    def pump_until(pred, timeout: float = 240.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            app.processEvents()
            QTest.qWait(5)
            if pred():
                return True
        return False

    t = time.perf_counter()
    win = main.MainWindow()
    result["gui_window_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(f"[gui ] MainWindow()      : {result['gui_window_ms']:8.1f} ms")
    win.quiet_dialogs = True
    win._restore_last_workspace_enabled = False
    win._suppress_workspace_save = True
    win.resize(1360, 840)
    win.show()
    app.processEvents()

    t = time.perf_counter()
    win.add_blf_paths([str(blf)])
    result["gui_add_paths_ms"] = round((time.perf_counter() - t) * 1000.0, 1)

    t = time.perf_counter()
    win.apply_dbc_map({1: str(dbc), 2: str(dbc), 3: str(dbc)})
    result["gui_dbc_bind_ms"] = round((time.perf_counter() - t) * 1000.0, 1)

    t = time.perf_counter()
    win.start_parse_signals()
    ok = pump_until(lambda: win.dbc_worker is None and win.scan_worker is None)
    result["gui_tree_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(
        f"[gui ] add_paths/dbc     : {result['gui_add_paths_ms']:.1f} / "
        f"{result['gui_dbc_bind_ms']:.1f} ms"
    )
    print(f"[gui ] 信号树构建        : {result['gui_tree_ms']:8.1f} ms   ok={ok}")

    t = time.perf_counter()
    sel = win.build_selection()
    restored = win._restore_selection(sel)
    result["gui_restore_sel_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(f"[gui ] 恢复勾选          : {result['gui_restore_sel_ms']:8.1f} ms   keys={restored}")

    t = time.perf_counter()
    win.start_plot_preview()
    ok = pump_until(
        lambda: win.plot_worker is None and win.preview_workspace.canvas.session is not None
    )
    result["gui_preview_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(f"[gui ] 预览会话就绪      : {result['gui_preview_ms']:8.1f} ms   ok={ok}")

    ws = win.preview_workspace
    canvas = ws.canvas
    ok = pump_until(lambda: bool(canvas.active_keys()) and getattr(ws, "_add_worker", None) is None, 120)
    t = time.perf_counter()
    canvas.repaint()
    app.processEvents()
    result["gui_first_frame_ms"] = round((time.perf_counter() - t) * 1000.0, 1)
    print(f"[gui ] 首帧 repaint      : {result['gui_first_frame_ms']:8.1f} ms   ok={ok}")

    time.sleep(0.2)
    app.processEvents()
    win.close()
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--blf", default=str(ROOT / "fixtures" / "bench_xl.blf"))
    ap.add_argument("--dbc", default=str(ROOT / "fixtures" / "bench.dbc"))
    ap.add_argument("--json", default="", help="把结果写成 JSON 文件")
    ap.add_argument("--no-gui", action="store_true", help="只跑核心层（快）")
    args = ap.parse_args()

    blf = Path(args.blf).expanduser().resolve()
    dbc = Path(args.dbc).expanduser().resolve()
    if not blf.exists():
        print(f"BLF not found: {blf}", file=sys.stderr)
        return 2
    if not dbc.exists():
        print(f"DBC not found: {dbc}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))

    tmp = Path(tempfile.mkdtemp(prefix="fblf_probe_"))
    try:
        _prepare_env(tmp)
        print(f"probe: blf={blf.name} ({blf.stat().st_size / 1048576:.0f} MB) dbc={dbc.name}")
        print("=" * 78)
        out: dict = {"blf": str(blf), "size_bytes": blf.stat().st_size}
        out.update(probe_core(blf, dbc, tmp / "cache"))
        if not args.no_gui:
            print("-" * 78)
            out.update(probe_gui(blf, dbc))
        print("=" * 78)
        if args.json:
            Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"json → {args.json}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
