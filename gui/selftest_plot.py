#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""绘图预览与性能回归离屏自检（``gui/selftest_plot.py``）。

负责 ``--selftest-plot`` 与 ``--selftest-plot-perf`` 命令行自检逻辑，
不依赖 ``MainWindow``，仅通过公开的 :class:`PreviewWindow` 与 :class:`Worker` 接口驱动。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

try:
    import theme_tokens  # type: ignore
    from main_worker import Worker  # type: ignore
    from plot_format import TIME_FORMAT_CHOICES  # type: ignore
    from plot_view import PreviewWindow  # type: ignore
except ImportError:
    from gui import theme_tokens  # type: ignore
    from gui.main_worker import Worker  # type: ignore
    from gui.plot_format import TIME_FORMAT_CHOICES  # type: ignore
    from gui.plot_view import PreviewWindow  # type: ignore

try:
    import fast_blf_core as core  # type: ignore
except Exception:  # noqa: BLE001
    core = None  # type: ignore


def _write_bulk_dbc(path: Path, message_specs: list[tuple[int, str]],
                    per_message: int) -> int:
    """生成一个含 ``len(message_specs) * per_message`` 个 1-bit 信号的临时 DBC。

    ``multi_channel.blf`` 只有 3 个报文 ID；把 96 个信号平铺到 3 个报文上即可
    验证三态复选框的 96/96 口径，不需要新夹具。
    """
    lines = ['VERSION ""', "", "NS_ :", "", "BS_:", "", "BU_: ECU", ""]
    count = 0
    for message_id, message_name in message_specs:
        lines.append(f"BO_ {message_id} {message_name}: 8 ECU")
        prefix = "".join(ch for ch in message_name if ch.isalnum()) or "S"
        for index in range(per_message):
            start_bit = (index * 2) % 64
            lines.append(f' SG_ {prefix}_{index} : {start_bit}|1@1+ (1,0) [0|1] "" ECU')
            count += 1
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return count


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = int(round((len(ordered) - 1) * fraction))
    return float(ordered[max(0, min(len(ordered) - 1, index))])


def _render_canvas_ms(canvas, width: int | None = None, height: int | None = None,
                      *, region: bool = False) -> float:
    """离屏渲染画布一帧，返回毫秒（自检用；不修改任何控件状态）。

    ``region=True`` 时只渲染左上角 ``width×height`` 区域，等价于滚动视口里
    实际会重绘的那一块（车道多行时用它证明绘制量与总行数无关）。
    """
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtGui import QColor, QImage, QPainter

    w = int(width or max(1, canvas.width()))
    h = int(height or max(1, canvas.height()))
    image = QImage(w, h, QImage.Format.Format_ARGB32)
    image.fill(QColor(theme_tokens.current().plot_bg))
    started = time.perf_counter()
    painter = QPainter(image)
    if region:
        canvas.render(painter, QPoint(0, 0), QRect(0, 0, w, h))
    else:
        canvas.render(painter, QPoint(0, 0))
    painter.end()
    return (time.perf_counter() - started) * 1000.0


def _destroy_widget(widget) -> None:
    """显式销毁独立 QWidget（预览窗 / 错误横幅窗），避免关闭顺序导致段错误。"""
    if widget is None:
        return
    try:
        widget.close()
        widget.deleteLater()
        app = QApplication.instance()
        if app is not None:
            for _ in range(2):
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
    except RuntimeError:
        pass


def run_selftest_plot() -> int:
    """``--selftest-plot``：Step 18 预览重写的无人值守验收。

    断言（全部真跑，失败打印 ``PLOT_FAIL`` 并返回 2）：

    * ``multi_channel.blf`` + ``demo.dbc`` 开的 PlotSession 能构造预览窗口（offscreen）；
    * 三种显示模式各切一次 + 时间口径 4 种各切一次，``view()`` 调用次数不增加；
    * 三态复选框：96/96 → Checked；0/96 → Unchecked；1/96 → PartiallyChecked；
    * 每信号可见点数 ≤ 2 × 画布宽度；
    * 离屏渲染一帧 ≤ 30 ms（打印实测）；
    * ``CACHE_BUDGET_EXCEEDED`` 错误窗有内联横幅 + 三个动作按钮（无模态弹窗）。
    """
    if core is None:
        print("PLOT_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    blf_path = (root / "fixtures" / "multi_channel.blf").resolve()
    dbc_path = (root / "fixtures" / "demo.dbc").resolve()
    absent = [str(p) for p in (blf_path, dbc_path) if not p.is_file()]
    if absent:
        print(f"PLOT_SKIP no_fixture {' '.join(absent)}")
        return 0
    app = QApplication.instance()
    if app is None:
        print("PLOT_FAIL no_qapplication")
        return 2

    temp_root = Path(tempfile.mkdtemp(prefix="fblf_plot_selftest_"))
    os.environ["FBLF_CONFIG_DIR"] = str(temp_root / "configs")
    session = bulk_session = None
    preview = bulk_preview = error_window = None
    try:
        config = {
            "blf_paths": [str(blf_path)],
            "dbc_by_channel": {1: str(dbc_path), 2: str(dbc_path)},
            "selected": {"1": {"VehSpd": ["Spd", "SpdValid"],
                               "BattTemp": ["Temp1", "Temp2"]},
                         "2": {"Insulation": ["Res"]}},
            "time_format": "relative_s",
            "temp_dir": str(temp_root),
            "cache_dir": str(temp_root / "cache"),
            "cache_budget_mb": 200,
        }
        # 0) A4：打开会话必须在 Worker 线程里带确定进度（progress_cb）。
        progress_config = dict(config)
        progress_config["cache_dir"] = str(temp_root / "progress_cache")
        progress_config["selected"] = {"1": {"VehSpd": ["Spd"]}}
        progress_events: list[dict] = []
        progress_result: dict = {}
        progress_worker = Worker("session", config=progress_config,
                                 initial_keys=["ch1/VehSpd/Spd"])
        progress_worker.progress.connect(lambda p: progress_events.append(dict(p)))
        progress_worker.finished_ok.connect(lambda r: progress_result.update(r))
        progress_worker.failed.connect(lambda m: progress_result.update({"failed": m}))
        progress_worker.start()
        deadline = time.time() + 20
        while time.time() < deadline and not progress_result:
            app.processEvents()
            time.sleep(0.01)
        if not progress_worker.wait(5000):
            raise AssertionError("会话进度 Worker 未在 5s 内结束")
        progress_worker.deleteLater()
        if progress_result.get("failed"):
            raise AssertionError(f"会话进度自检失败：{progress_result['failed']}")
        if progress_result.get("session") is not None:
            progress_result["session"].close()
        if not progress_events:
            raise AssertionError("open_plot_session 没有发出 progress_cb")
        if not all(int(item.get("done") or 0) <= int(item.get("total") or 0)
                   for item in progress_events):
            raise AssertionError(f"进度非确定：{progress_events!r}")
        if int(progress_events[-1].get("done") or 0) != int(
                progress_events[-1].get("total") or 0):
            raise AssertionError(f"进度未停在 100%：{progress_events[-1]!r}")
        progress_frames = max(int(item.get("frames_done") or 0)
                              for item in progress_events)

        session = core.open_plot_session(config)
        info = session.info()
        # 只看本次 selected 里已缓存的 5 条真实信号（ch1 四条 + ch2 Insulation）。
        keys = [str(item.get("key")) for item in (info.get("signals") or [])
                if item.get("cached")]
        if len(keys) < 3:
            raise AssertionError(f"夹具信号不足：{keys}")
        keys = keys[:5]
        session.add_signals(keys)
        stats = session.stats(keys)

        preview = PreviewWindow(
            session, info=info, stats=stats, config=config, initial_keys=keys,
            time_format="relative_s", time_format_choices=TIME_FORMAT_CHOICES,
            cache_budget_mb=200)
        preview.resize(1200, 700)
        preview.show()
        app.processEvents()
        # 让「窗口变化 → 实际宽度精化」那一拍落地，再开始统计 view() 次数。
        deadline = time.monotonic() + 5.0
        while preview.canvas.refinement_pending() and time.monotonic() < deadline:
            time.sleep(0.01)
            app.processEvents()
        if preview.canvas.refinement_pending():
            raise AssertionError("初始高清视图精化超时")
        if preview.canvas.visible_count() > 3:
            raise AssertionError(f"首屏可见 {preview.canvas.visible_count()} 条 > 3")

        # 1) 三种模式 + 4 种时间口径：不得取数。
        calls_before = preview.canvas.view_call_count
        for mode in ("multi_axis", "single_axis", "lanes"):
            preview.apply_mode(mode)
            app.processEvents()
        for fmt in ("relative_ms", "absolute", "unix_s", "relative_s"):
            preview.apply_time_format(fmt)
            app.processEvents()
        calls_after = preview.canvas.view_call_count
        if calls_after != calls_before:
            raise AssertionError(
                f"切模式/口径触发了 view()：{calls_before} → {calls_after}")

        # 1b) 十字线移动只重绘，不得取数（A2）。
        from PySide6.QtCore import QPointF

        preview.canvas._hover_t = preview.canvas._view[0] + 0.01  # noqa: SLF001
        preview.canvas._hover_pos = QPointF(200, 200)  # noqa: SLF001
        preview.canvas.update()
        app.processEvents()
        if preview.canvas.view_call_count != calls_after:
            raise AssertionError("十字线移动触发了 view()")

        # 2) 三态：全选 / 全不选 / 只勾 1 条（96/96 用临时 96 信号 DBC 验证）。
        preview.select_all()
        app.processEvents()
        if preview.canvas.visible_count() != len(keys):
            raise AssertionError("全选后可见数不匹配")
        preview.select_none()
        app.processEvents()
        if preview.panel.check_state() != Qt.CheckState.Unchecked:
            raise AssertionError("全不选后复选框不是 Unchecked")

        # 3) 可见点数 ≤ 2 × width_px 每信号。
        preview.select_all()
        app.processEvents()
        width = max(1, preview.canvas.width())
        for key, points in preview.visible_points().items():
            if points > 2 * width:
                raise AssertionError(f"{key} 可见点数 {points} > 2×{width}")
        max_points = max(preview.visible_points().values() or [0])

        # 4) 离屏渲染一帧 ≤ 30 ms。
        render_ms = _render_canvas_ms(preview.canvas)
        if render_ms > 30.0:
            raise AssertionError(f"离屏渲染 {render_ms:.2f} ms > 30 ms")

        # 5) 96/96：临时 DBC 把 96 个信号平铺到夹具的 3 个报文 ID 上。
        bulk_dbc = temp_root / "bulk96.dbc"
        bulk_count = _write_bulk_dbc(
            bulk_dbc, [(291, "BulkA"), (418, "BulkB"), (512, "BulkC")], 32)
        bulk_config = {
            "blf_paths": [str(blf_path)],
            "dbc_by_channel": {1: str(bulk_dbc), 2: str(bulk_dbc)},
            "selected": {
                "1": {"BulkA": [f"BulkA_{i}" for i in range(32)],
                      "BulkB": [f"BulkB_{i}" for i in range(32)]},
                "2": {"BulkC": [f"BulkC_{i}" for i in range(32)]},
            },
            "time_format": "relative_s",
            "temp_dir": str(temp_root / "bulk_temp"),
            "cache_dir": str(temp_root / "bulk_cache"),
            "cache_budget_mb": 200,
        }
        bulk_session = core.open_plot_session(bulk_config)
        bulk_info = bulk_session.info()
        wanted_bulk: set[str] = set()
        for channel, messages in bulk_config["selected"].items():
            for message, signals in messages.items():
                for signal in signals:
                    wanted_bulk.add(f"ch{channel}/{message}/{signal}")
        bulk_keys = [str(item.get("key")) for item in (bulk_info.get("signals") or [])
                     if str(item.get("key")) in wanted_bulk]
        if len(bulk_keys) != bulk_count:
            raise AssertionError(f"临时 DBC 选中信号数 {len(bulk_keys)} != {bulk_count}")
        bulk_session.add_signals(bulk_keys)
        bulk_stats = bulk_session.stats(bulk_keys)
        bulk_preview = PreviewWindow(
            bulk_session, info=bulk_info, stats=bulk_stats, config=bulk_config,
            initial_keys=bulk_keys, time_format="relative_s",
            time_format_choices=TIME_FORMAT_CHOICES, cache_budget_mb=200)
        bulk_preview.resize(1000, 600)
        bulk_preview.show()
        app.processEvents()
        bulk_preview.select_all()
        app.processEvents()
        if bulk_preview.panel.checked_count() != 96:
            raise AssertionError(f"全选 {bulk_preview.panel.checked_count()}/96")
        if bulk_preview.panel.check_state() != Qt.CheckState.Checked:
            raise AssertionError("全选后复选框不是 Checked")
        if "96/96" not in bulk_preview.panel.chk_all.text():
            raise AssertionError(f"全选文案={bulk_preview.panel.chk_all.text()!r}")
        tri_text = bulk_preview.panel.chk_all.text()
        bulk_preview.select_none()
        app.processEvents()
        if bulk_preview.panel.check_state() != Qt.CheckState.Unchecked:
            raise AssertionError("96 全不选后复选框不是 Unchecked")
        bulk_preview.set_signal_visible(bulk_keys[0], True)
        app.processEvents()
        if bulk_preview.panel.check_state() != Qt.CheckState.PartiallyChecked:
            raise AssertionError("只勾 1 条后复选框不是 PartiallyChecked")
        # 96 条全选后只重绘视口（~13 行）也应该 ≤30ms，绘制量与总行数无关。
        bulk_preview.select_all()
        app.processEvents()
        viewport = bulk_preview.scroll.viewport().size()
        render96_ms = _render_canvas_ms(
            bulk_preview.canvas, viewport.width(), viewport.height(), region=True)
        if render96_ms > 30.0:
            raise AssertionError(f"96 车道视口渲染 {render96_ms:.2f} ms > 30 ms")

        # 6) F1：缓存超额内联横幅 + 三个动作按钮（绝不是 QMessageBox）。
        error_window = PreviewWindow(
            error_message="CACHE_BUDGET_EXCEEDED: 需要 900 MiB，上限 200 MiB；"
                          "可选：①提高上限 ②减少所选报文 ③不建缓存继续",
            error_code="CACHE_BUDGET_EXCEEDED", cache_budget_mb=200,
            time_format="relative_s", time_format_choices=TIME_FORMAT_CHOICES)
        error_window.resize(960, 320)
        error_window.show()
        app.processEvents()
        if not error_window.banner.isVisible():
            raise AssertionError("缓存超额时内联横幅未显示")
        texts = (error_window.btn_raise.text(), error_window.btn_reduce.text(),
                 error_window.btn_nocache.text())
        if texts != ("提高上限并重试", "只预览更少报文", "不建缓存继续（较慢）"):
            raise AssertionError(f"F1 动作按钮文案={texts!r}")

        # 7) 口径切换的 p95（E2 ≤16ms；会话模式不取数）。
        fmt_samples: list[float] = []
        for index in range(20):
            fmt = "relative_ms" if index % 2 == 0 else "relative_s"
            started = time.perf_counter()
            preview.apply_time_format(fmt)
            fmt_samples.append((time.perf_counter() - started) * 1000.0)
        fmt_p95 = _percentile(fmt_samples, 0.95)
        if fmt_p95 > 16.0:
            raise AssertionError(f"set_time_format p95={fmt_p95:.2f} ms > 16 ms")
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"PLOT_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        _destroy_widget(error_window)
        _destroy_widget(bulk_preview)
        _destroy_widget(preview)
        if bulk_session is not None:
            try:
                bulk_session.close()
            except Exception:  # noqa: BLE001
                pass
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
    print(f"PLOT_OK series={len(keys)} modes=3 time_formats=4 "
          f"view_calls_mode_fmt=0 tri=96/96 ({tri_text}) "
          f"progress_events={len(progress_events)} progress_frames={progress_frames} "
          f"max_points_per_signal={max_points} width={width} "
          f"render_ms={render_ms:.2f} render96_viewport_ms={render96_ms:.2f} "
          f"fmt_switch_p95_ms={fmt_p95:.3f} f1_buttons=3")
    return 0


def run_selftest_plot_perf() -> int:
    """``--selftest-plot-perf``：8 个 7MB 切片上的缩放/平移单帧与切口径实测。

    * 单帧耗时 = 粗粒度 ``view(..., 400)`` + 一次离屏 paint（拖拽期间的真实路径）；
    * 打印 p50/p95；``set_time_format`` 20 次的 p95；成功打印 ``PLOT_PERF`` 返回 0。
    """
    if core is None:
        print("PLOT_PERF_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    source = (root / "fixtures" / "bench_large.blf").resolve()
    dbc = (root / "fixtures" / "bench.dbc").resolve()
    if not source.is_file() or not dbc.is_file():
        print("PLOT_PERF_SKIP no_fixture")
        return 0
    app = QApplication.instance()
    if app is None:
        print("PLOT_PERF_FAIL no_qapplication")
        return 2
    temp_root = Path(tempfile.mkdtemp(prefix="fblf_plot_perf_"))
    os.environ["FBLF_CONFIG_DIR"] = str(temp_root / "configs")
    session = preview = None
    try:
        slices: list[str] = []
        for index in range(8):
            target = temp_root / f"slice_{index}.blf"
            shutil.copyfile(source, target)
            slices.append(str(target))
        config = {
            "blf_paths": slices,
            "dbc_by_channel": {1: str(dbc), 2: str(dbc), 3: str(dbc)},
            "selected": {},
            "time_format": "relative_s",
            "temp_dir": str(temp_root / "temp"),
            "cache_dir": str(temp_root / "cache"),
            "cache_budget_mb": 1024,
        }
        opened = time.perf_counter()
        session = core.open_plot_session(config)
        open_ms = (time.perf_counter() - opened) * 1000.0
        info = session.info()
        keys = [str(item.get("key")) for item in (info.get("signals") or [])
                if item.get("cached")][:3]
        if not keys:
            raise AssertionError("性能夹具没有已缓存信号")
        session.add_signals(keys)
        stats = session.stats(keys)
        preview = PreviewWindow(
            session, info=info, stats=stats, config=config, initial_keys=keys,
            time_format="relative_s", time_format_choices=TIME_FORMAT_CHOICES,
            cache_budget_mb=1024)
        preview.resize(1200, 700)
        preview.show()
        app.processEvents()
        canvas = preview.canvas

        frame_samples: list[float] = []
        for index in range(50):
            factor = 0.8 if index % 2 == 0 else 1.25
            started = time.perf_counter()
            canvas.zoom_at(factor, canvas.width() * 0.6, fetch=True, coarse=True)
            _render_canvas_ms(canvas)
            frame_samples.append((time.perf_counter() - started) * 1000.0)
        for index in range(50):
            delta = 12.0 if index % 2 == 0 else -12.0
            started = time.perf_counter()
            canvas.pan_pixels(delta, fetch=True, coarse=True)
            _render_canvas_ms(canvas)
            frame_samples.append((time.perf_counter() - started) * 1000.0)

        fmt_samples: list[float] = []
        for index in range(20):
            fmt = "relative_ms" if index % 2 == 0 else "relative_s"
            started = time.perf_counter()
            preview.apply_time_format(fmt)
            fmt_samples.append((time.perf_counter() - started) * 1000.0)
        p50 = _percentile(frame_samples, 0.50)
        p95 = _percentile(frame_samples, 0.95)
        fmt_p95 = _percentile(fmt_samples, 0.95)
        if fmt_p95 > 16.0:
            raise AssertionError(f"set_time_format p95={fmt_p95:.2f} ms > 16 ms")

        # 关掉首次会话再开一次：同 key 的缓存命中应远低于 300 ms（A4）。
        _destroy_widget(preview)
        preview = None
        if session is not None:
            session.close()
            session = None
        cache_started = time.perf_counter()
        session = core.open_plot_session(config)
        cache_open_ms = (time.perf_counter() - cache_started) * 1000.0
        second_info = session.info()
        cache_hit_second = bool(second_info.get("cache_hit"))
        if not cache_hit_second:
            raise AssertionError("第二次 open_plot_session 未命中磁盘缓存")
        if cache_open_ms > 300.0:
            raise AssertionError(f"缓存命中打开 {cache_open_ms:.1f} ms > 300 ms")
    except Exception as exc:  # noqa: BLE001
        print(f"PLOT_PERF_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        _destroy_widget(preview)
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(temp_root, ignore_errors=True)
    print(f"PLOT_PERF slices=8 frame_n={len(frame_samples)} p50_ms={p50:.3f} "
          f"p95_ms={p95:.3f} fmt_n={len(fmt_samples)} fmt_p95_ms={fmt_p95:.3f} "
          f"signals={len(info.get('signals') or [])} cached_keys={len(keys)} "
          f"open_ms={open_ms:.1f} cache_hit={bool(info.get('cache_hit'))} "
          f"cache_open_ms={cache_open_ms:.1f} cache_hit_second={cache_hit_second}")
    return 0
