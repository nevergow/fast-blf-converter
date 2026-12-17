#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出填充策略与进度条单调性离屏自检（``gui/selftest_convert.py``）。

负责 ``--selftest-fill``、``--selftest-progress`` 与 ``--selftest-progress-monotonic``。
通过惰性解析主窗口类与公开转换接口驱动，避免模块导入期循环依赖。
"""

from __future__ import annotations

import bisect
import csv
import os
import re
import shutil
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication

try:
    from plot_format import TIME_FORMAT_CHOICES  # type: ignore
    from selftest_core import (  # type: ignore
        FORMAT_CHOICES,
        _destroy_window,
        _main_window_cls,
        _pump_convert,
    )
except ImportError:
    from gui.plot_format import TIME_FORMAT_CHOICES  # type: ignore
    from gui.selftest_core import (  # type: ignore
        FORMAT_CHOICES,
        _destroy_window,
        _main_window_cls,
        _pump_convert,
    )

try:
    import fast_blf_core as core  # type: ignore
except Exception:  # noqa: BLE001
    core = None  # type: ignore

ABSOLUTE_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6}$")


def _read_fill_csv(report: dict) -> dict[str, list[float | None]]:
    """把 `convert` 报告里的第一张 CSV 表读成 ``{列名: [值或 None]}``。"""
    path = str(report["tables"][0]["path"])
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        rows = list(reader)
    data: dict[str, list[float | None]] = {name: [] for name in header}
    for row in rows:
        for name, cell in zip(header, row):
            data[name].append(float(cell) if cell != "" else None)
    return data


def _linear_expected(times: list[float], values: list[float],
                     grid: list[float]) -> list[float]:
    """复刻 Rust `resample_linear` 的语义（命中 / 两点插值 / 首末 clamp）。"""
    out: list[float] = []
    for point in grid:
        idx = bisect.bisect_right(times, point)  # 时间 <= point 的样本数
        if idx == 0:
            out.append(values[0])
        elif idx >= len(times):
            out.append(values[-1])
        else:
            t_left, v_left = times[idx - 1], values[idx - 1]
            t_right, v_right = times[idx], values[idx]
            span = t_right - t_left
            if abs(span) <= 1e-15:
                out.append(v_left)
            else:
                out.append(v_left + (v_right - v_left) * (point - t_left) / span)
    return out


def run_selftest_fill() -> int:
    """``--selftest-fill``：填充策略（hold / linear / max_gap / none）端到端验证。

    * 成功：打印 ``FILL_OK hold_distinct=.. linear_distinct=.. gapped_nulls=.. none_nulls=..``；
    * 断言失败：打印 ``FILL_FAIL <原因>`` 并返回 2；
    * 内核缺失 / 夹具缺失：分别打印 ``FILL_SKIP no_kernel`` / ``FILL_SKIP no_fixture ..`` 并返回 0。

    说明：任务书写的 ``timefmt.blf`` 是 10ms 单报文、而 ``demo.dbc`` 里没有 `TimeMsg`，
    两者无法解出任何信号；这里改用同一套合成夹具里**真正多周期**的
    ``fixtures/multi_channel.blf`` + ``fixtures/demo.dbc``（Ch1 `VehSpd`/`BattTemp`、
    Ch2 `Insulation`），并把网格设成 10Hz，才能让 1Hz 的 `Res` 暴露出
    “超过最大保持时长”的空值（这正是用户场景）。
    """
    if core is None:
        print("FILL_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    blf_path = (root / "fixtures" / "multi_channel.blf").resolve()
    dbc_path = (root / "fixtures" / "demo.dbc").resolve()
    absent = [str(p) for p in (blf_path, dbc_path) if not p.is_file()]
    if absent:
        print(f"FILL_SKIP no_fixture {' '.join(absent)}")
        return 0

    temp_root = Path(tempfile.mkdtemp(prefix="fblf_fill_selftest_"))
    dbc_map = {1: str(dbc_path), 2: str(dbc_path)}

    def run(label: str, resample_hz, fill_policy: str,
            gap_ms: float | None = None,
            time_format: str = "relative_s") -> dict[str, list[float | None]]:
        out_dir = temp_root / label
        config = {
            "blf_paths": [str(blf_path)],
            "dbc_by_channel": dbc_map,
            "selected": {},
            "split_by_message": False,
            "resample_hz": resample_hz,
            "export_format": "csv",
            "out_dir": str(out_dir),
            "temp_dir": str(out_dir / ".tmp"),
            "excel_row_limit": 1_000_000,
            "memory_budget_mb": 512,
            "time_format": time_format,
            "fill_policy": fill_policy,
        }
        if gap_ms is not None:
            config["ffill_max_gap_ms"] = float(gap_ms)
        report = core.convert(config)
        if not report or not report.get("ok"):
            raise AssertionError(f"{label} 转换未成功：{report!r}")
        return _read_fill_csv(report)

    try:
        # 原始采样来源：用 `unix_s` 保留 epoch 级完整 f64 精度，便于复刻 Rust 内部
        # 「先减 global_min 再做线性插值」的时间轴（避免 CSV 相对时间取整带来的 1e-7 噪声）。
        raw = run("raw_none", None, "none", time_format="unix_s")
        hold = run("grid_hold", 10.0, "hold")
        linear = run("grid_linear", 10.0, "linear")
        gapped = run("grid_hold_gap", 10.0, "hold", gap_ms=50.0)

        signals = [name for name in raw if name != "timestamp"]
        if not signals:
            raise AssertionError("原始宽表没有任何信号列")
        if len(raw["timestamp"]) <= len(hold["timestamp"]):
            raise AssertionError("原始时序行数应多于 10Hz 网格行数")
        global_min = float(raw["timestamp"][0])  # 宽表按时间升序，首行即全局最小
        internal_times = [t - global_min for t in raw["timestamp"]]

        # 1) hold：所有非空取值必须来自该信号的真实采样值集合。
        for name in signals:
            original = {value for value in raw[name] if value is not None}
            if not original:
                continue
            for value in hold[name]:
                if value is not None and value not in original:
                    raise AssertionError(
                        f"hold 在 {name} 造出原始采样集合之外的值：{value}")

        # 2) linear：网格点数量与 hold 相同，且取值与线性插值期望一致（1e-9）。
        if len(linear["timestamp"]) != len(hold["timestamp"]):
            raise AssertionError("linear 与 hold 的网格点数量不一致")
        step = 1.0 / 10.0
        grid = [i * step for i in range(len(linear["timestamp"]))]
        for name in signals:
            pairs = [(t, v) for t, v in zip(internal_times, raw[name]) if v is not None]
            if not pairs:
                continue
            times = [t for t, _v in pairs]
            values = [v for _t, v in pairs]
            expected = _linear_expected(times, values, grid)
            for idx, (actual, want) in enumerate(zip(linear[name], expected)):
                if actual is None:
                    raise AssertionError(f"linear 的 {name} 第 {idx} 行不应为空")
                if abs(actual - want) > 1e-9:
                    raise AssertionError(
                        f"linear 的 {name} 第 {idx} 行={actual}，期望 {want}")

        # 3) hold + gap=50ms：1Hz 的 Res 必须出现超限空值。
        gapped_nulls = sum(1 for row in gapped["Res"] if row is None)
        if gapped_nulls <= 0:
            raise AssertionError("hold + ffill_max_gap_ms=50 未出现任何超限空值")

        # 4) none（原时序宽表）：仍有空值。
        none_nulls = sum(1 for row in raw["Res"] if row is None)
        if none_nulls <= 0:
            raise AssertionError("原时序宽表 none 模式不应完全无空值")

        hold_distinct = len({v for name in signals for v in hold[name] if v is not None})
        linear_distinct = len({v for name in signals for v in linear[name] if v is not None})
    except Exception as exc:  # noqa: BLE001 - 自检要把异常变成可 grep 的失败行
        print(f"FILL_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)

    print(f"FILL_OK hold_distinct={hold_distinct} linear_distinct={linear_distinct} "
          f"gapped_nulls={gapped_nulls} none_nulls={none_nulls}")
    return 0


def _setup_scan_tree(window: MainWindow, blf_path: str, dbc_map: dict) -> None:
    """把一份 BLF + 通道 DBC 灌进真实 UI、扫描并勾选全部信号。"""
    window.clear_files()
    window.dbc_by_channel.clear()
    window._remove_dbc_nodes()
    window.add_blf_paths([blf_path])
    window.dbc_by_channel = {int(ch): str(p) for ch, p in dbc_map.items()}
    window._refresh_dbc_label()
    report = core.scan([blf_path], dict(window.dbc_by_channel))
    window.channel_summary = report.get("channels") or {}
    window._populate_signal_tree()
    window.check_visible_items()  # 保证"选中全部信号"


def _csv_first_cells(report: dict) -> list[tuple[str, str]]:
    """返回每张输出 CSV/表的 ``(路径, 首列首个数据值)``。"""
    cells: list[tuple[str, str]] = []
    for table in report.get("tables") or []:
        path = str(table.get("path") or "")
        if not path.lower().endswith(".csv"):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                handle.readline()  # 表头
                row = handle.readline()
        except OSError:
            continue
        cells.append((path, row.split(",", 1)[0].strip()))
    return cells


def _run_gui_convert(app: QApplication, window: MainWindow, out_dir: str,
                     time_format: str, recorder: list) -> tuple[dict | None, str | None]:
    """把时间格式写进下拉 → 真跑一次 GUI 转换，返回 ``(report, error)``。"""
    index = next((i for i, (_label, value) in enumerate(TIME_FORMAT_CHOICES)
                  if value == time_format), 0)
    window.combo_time_format.setCurrentIndex(index)
    window.progress_hook = lambda payload: recorder.append(payload)
    window.start_convert(out_dir)
    if not _pump_convert(app, window):
        raise AssertionError(f"转换超时（time_format={time_format}）")
    return window.last_report, window.last_error


def run_selftest_progress() -> int:
    """``--selftest-progress``：进度回调 + 时间格式的无人值守端到端验证。

    * 成功：打印 ``PROGRESS_OK phase1=.. phase2=.. frames_max=.. timefmt_relative=ok
      timefmt_absolute=ok bench=..``，返回 0；
    * 断言失败：打印 ``PROGRESS_FAIL <原因>`` 并返回 2；
    * 内核缺失：打印 ``PROGRESS_SKIP no_kernel`` 并返回 0。

    ``absolute`` 需要 BLF 文件头带有效墙钟时间：``fixtures/multi_channel.blf`` 的头
    没有，因此先断言它触发 ``BAD_TIME_HEADER`` 红字，再用专为该口径准备的
    ``fixtures/timefmt.blf`` 验证绝对时间输出格式。``bench_large.blf`` 的宽表模式会
    命中内核里与本次任务无关的 Polars 列名 panic，故 bench 用默认的拆表模式跑。
    """
    if core is None:
        print("PROGRESS_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    blf_path = (root / "fixtures" / "multi_channel.blf").resolve()
    dbc_path = (root / "fixtures" / "demo.dbc").resolve()
    absent = [str(p) for p in (blf_path, dbc_path) if not p.is_file()]
    if absent:
        # 打包后 fixtures/ 不随包发布，这时应优雅跳过而不是报失败（与 no_kernel 同一约定）。
        print(f"PROGRESS_SKIP no_fixture {' '.join(absent)}")
        return 0
    app = QApplication.instance()
    assert app is not None, "QApplication 未构造"
    window: MainWindow | None = None
    frames_max = 0

    def _frames_peak(events: list) -> int:
        return max((int(e.get("frames_done", 0) or 0) for e in events), default=0)

    try:
        window = _main_window_cls()()
        window.quiet_dialogs = True  # 无人值守：任何模态弹窗都会挂死自检
        dbc_map = {1: str(dbc_path), 2: str(dbc_path)}
        _setup_scan_tree(window, str(blf_path), dbc_map)

        # 1) relative_s：phase 计数 + frames_done 单调不减 + 首列首行 = 0。
        relative_dir = tempfile.mkdtemp(prefix="fblf_progress_relative_")
        events: list = []
        report, error = _run_gui_convert(app, window, relative_dir, "relative_s", events)
        if error is not None:
            raise AssertionError(f"relative_s 转换失败：{error}")
        if not report or not report.get("ok"):
            raise AssertionError("relative_s 未返回 ok=True 的报告")
        phase1 = [e for e in events if int(e.get("phase", 0) or 0) == 1]
        phase2 = [e for e in events if int(e.get("phase", 0) or 0) == 2]
        if len(phase1) < 2:
            raise AssertionError(f"phase1 回调={len(phase1)} < 2")
        if len(phase2) < 1:
            raise AssertionError(f"phase2 回调={len(phase2)} < 1")
        frames_seq = [int(e.get("frames_done", 0) or 0) for e in phase1]
        for previous, current in zip(frames_seq, frames_seq[1:]):
            if current < previous:
                raise AssertionError(f"frames_done 非单调：{frames_seq}")
        cells = _csv_first_cells(report)
        if not cells:
            raise AssertionError("relative_s 没有 CSV 输出")
        numeric = [float(value) for _path, value in cells]
        if min(numeric) != 0.0:
            raise AssertionError(f"relative_s 首列最小值={min(numeric)}（应为 0）")
        frames_max = max(frames_max, _frames_peak(events))
        relative_ok = True

        # 2) absolute：multi_channel 头缺墙钟 → BAD_TIME_HEADER 红字（不弹窗）；
        #    再用带有效头的 timefmt.blf 断言绝对时间输出格式。
        absolute_dir = tempfile.mkdtemp(prefix="fblf_progress_absolute_")
        events_abs: list = []
        _report, error = _run_gui_convert(app, window, absolute_dir, "absolute", events_abs)
        if error is not None:
            if "BAD_TIME_HEADER" not in error:
                raise AssertionError(f"absolute 意外错误：{error}")
            if window.lbl_progress_status.property("state") != "error":
                raise AssertionError("BAD_TIME_HEADER 未让进度区进入 error 红字态")
            if "时间" not in window.lbl_progress_status.text():
                raise AssertionError("BAD_TIME_HEADER 未提示改用其它时间格式")
            timefmt_blf = (root / "fixtures" / "timefmt.blf").resolve()
            timefmt_dbc = (root / "fixtures" / "timefmt.dbc").resolve()
            if not (timefmt_blf.is_file() and timefmt_dbc.is_file()):
                raise AssertionError("缺少 fixtures/timefmt.blf 或 timefmt.dbc")
            _setup_scan_tree(window, str(timefmt_blf), {1: str(timefmt_dbc)})
            absolute_dir = tempfile.mkdtemp(prefix="fblf_progress_absolute_tf_")
            report, error = _run_gui_convert(app, window, absolute_dir, "absolute", events_abs)
        if error is not None:
            raise AssertionError(f"absolute 转换失败：{error}")
        if not report or not report.get("ok"):
            raise AssertionError("absolute 未返回 ok=True 的报告")
        cells = _csv_first_cells(report)
        if not cells:
            raise AssertionError("absolute 没有 CSV 输出")
        for path, value in cells:
            if not ABSOLUTE_TIME_RE.match(value):
                raise AssertionError(f"absolute 首列首行不符：{value}（{os.path.basename(path)}）")
        frames_max = max(frames_max, _frames_peak(events_abs))
        absolute_ok = True

        # 3) bench_large：单文件 relative_s，解码期间应持续报进度（phase1 ≥ 5）。
        bench_path = (root / "fixtures" / "bench_large.blf").resolve()
        bench_dbc = (root / "fixtures" / "bench.dbc").resolve()
        if bench_path.is_file() and bench_dbc.is_file():
            _setup_scan_tree(window, str(bench_path), {1: str(bench_dbc), 2: str(bench_dbc),
                                                       3: str(bench_dbc)})
            bench_dir = tempfile.mkdtemp(prefix="fblf_progress_bench_")
            bench_events: list = []
            bench_count = 0
            report, error = _run_gui_convert(app, window, bench_dir, "relative_s", bench_events)
            if error is not None:
                raise AssertionError(f"bench 转换失败：{error}")
            if not report or not report.get("ok"):
                raise AssertionError("bench 未返回 ok=True 的报告")
            bench_count = sum(1 for e in bench_events if int(e.get("phase", 0) or 0) == 1)
            bench_frames_max = _frames_peak(bench_events)
            if bench_count < 5:
                raise AssertionError(f"bench phase1 回调={bench_count} < 5")
            frames_max = max(frames_max, bench_frames_max)
            print(f"BENCH_PROGRESS phase1={bench_count} frames_max={bench_frames_max}")
        else:
            bench_count = 0
            print("SKIP bench")
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"PROGRESS_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        if window is not None:
            _destroy_window(window)
    bench_text = str(bench_count) if bench_count else "SKIP"
    print(f"PROGRESS_OK phase1={len(phase1)} phase2={len(phase2)} frames_max={frames_max} "
          f"timefmt_relative={'ok' if relative_ok else 'fail'} "
          f"timefmt_absolute={'ok' if absolute_ok else 'fail'} bench={bench_text}")
    return 0


def run_selftest_progress_monotonic() -> int:
    """``--selftest-progress-monotonic``：真实转换的进度条单调性验收（Step 19 A2）。

    对 ``multi_channel.blf`` + ``demo.dbc`` 真跑 CSV / Parquet 两次转换，在
    ``progress_hook`` 里记录每次回调后的 ``progress_bar.value()``，断言：

    * 整条进度序列单调不减（phase 1 → phase 2 切换处也不回退）；
    * 终值 100 且 100 只在序列末尾出现一次；
    * phase 2 的起点不低于 phase 1 的峰值（加权映射：70% 交界）。

    成功打印 ``MONO_OK phase1_max=.. phase2_start=.. final=100 seq_len=..``，返回 0。
    """
    if core is None:
        print("MONO_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    blf_path = (root / "fixtures" / "multi_channel.blf").resolve()
    dbc_path = (root / "fixtures" / "demo.dbc").resolve()
    absent = [str(p) for p in (blf_path, dbc_path) if not p.is_file()]
    if absent:
        print(f"MONO_SKIP no_fixture {' '.join(absent)}")
        return 0
    app = QApplication.instance()
    if app is None:
        print("MONO_FAIL no_qapplication")
        return 2
    window: MainWindow | None = None
    temp_dirs: list[Path] = []
    phase1_max = 0
    phase2_start = 100
    seq_len = 0

    def _run(export_format: str) -> tuple[list[tuple[int, int]], dict | None, str | None]:
        out_dir = Path(tempfile.mkdtemp(prefix=f"fblf_mono_{export_format}_"))
        temp_dirs.append(out_dir)
        index = next((i for i, (_label, value) in enumerate(FORMAT_CHOICES)
                      if value == export_format), 0)
        window.combo_format.setCurrentIndex(index)
        sequence: list[tuple[int, int]] = []  # (进度条值, payload.phase)

        def hook(payload: dict) -> None:
            sequence.append((int(window.progress_bar.value()),
                             int(payload.get("phase", 1) or 1)))

        window.progress_hook = hook
        try:
            window.start_convert(str(out_dir))
            if not _pump_convert(app, window):
                raise AssertionError(f"{export_format} 转换超时")
        finally:
            window.progress_hook = None
        # 成功终态由 _finish_progress_ok 写入 100；补记最后一格（不属于 progress_cb）。
        sequence.append((int(window.progress_bar.value()), 2))
        return sequence, window.last_report, window.last_error

    try:
        window = _main_window_cls()()
        window.quiet_dialogs = True
        _setup_scan_tree(window, str(blf_path), {1: str(dbc_path), 2: str(dbc_path)})
        for export_format in ("csv", "parquet"):
            sequence, report, error = _run(export_format)
            if error is not None:
                raise AssertionError(f"{export_format} 转换失败：{error}")
            if not report or not report.get("ok"):
                raise AssertionError(f"{export_format} 未返回 ok=True 的报告")
            values = [value for value, _phase in sequence]
            for previous, current in zip(values, values[1:]):
                if current < previous:
                    raise AssertionError(
                        f"{export_format} 进度回退：{values}")
            if not values or values[-1] != 100:
                raise AssertionError(f"{export_format} 终值不是 100：{values}")
            if values.count(100) != 1 or values.index(100) != len(values) - 1:
                raise AssertionError(f"{export_format} 100 出现在结束前：{values}")
            run_phase1 = [value for value, phase in sequence if phase == 1]
            run_phase2 = [value for value, phase in sequence if phase == 2]
            if not run_phase1:
                raise AssertionError(f"{export_format} 没收到 phase 1 回调")
            if not run_phase2:
                raise AssertionError(f"{export_format} 没收到 phase 2 回调")
            run_phase1_max = max(run_phase1)
            run_phase2_start = run_phase2[0]
            if run_phase2_start < run_phase1_max:
                raise AssertionError(
                    f"{export_format} phase 切换回退：phase1_max={run_phase1_max} "
                    f"phase2_start={run_phase2_start} seq={values}")
            phase1_max = max(phase1_max, run_phase1_max)
            phase2_start = min(phase2_start, run_phase2_start)
            seq_len += len(values)
            print(f"MONO_RUN export={export_format} phase1_max={run_phase1_max} "
                  f"phase2_start={run_phase2_start} final={values[-1]} "
                  f"seq_len={len(values)}", flush=True)
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"MONO_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        if window is not None:
            _destroy_window(window)
        for path in temp_dirs:
            shutil.rmtree(path, ignore_errors=True)
    print(f"MONO_OK phase1_max={phase1_max} phase2_start={phase2_start} "
          f"final=100 seq_len={seq_len}")
    return 0
