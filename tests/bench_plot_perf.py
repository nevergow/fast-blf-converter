#!/usr/bin/env python3
"""Measure the real MainWindow offscreen, using the deterministic BLF fixture.

Run with the project .venv and a --fixture-dir from make_plot_perf_fixture.py.
The benchmark isolates all GUI configuration and uses a fresh disk cache.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from plot_perf_memory import rss_peak
from plot_perf_stability import stability_probe

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def distribution(ns):
    values = sorted(v / 1e6 for v in ns)
    if not values:
        return None
    return {"count": len(values), "mean_ms": statistics.mean(values),
            **{f"p{p}_ms": values[math.ceil(p * len(values) / 100) - 1]
               for p in (50, 95, 99)}}


class Probe:
    def __init__(self):
        self.queries = []
        self.frames = []
        self.paths = []
        self.gui_thread = threading.get_ident()
        self.refine_gate = None

    def wrap_session(self, native):
        probe = self

        class SessionProxy:
            def __getattr__(self, name):
                return getattr(native, name)

            def view(self, *args, **kwargs):
                return self._timed_view(native.view, *args, **kwargs)

            def view_keys(self, *args, **kwargs):
                return self._timed_view(native.view_keys, *args, **kwargs)

            def view_packed(self, *args, **kwargs):
                return self._timed_view(native.view_packed, *args, **kwargs)

            def view_keys_packed(self, *args, **kwargs):
                return self._timed_view(native.view_keys_packed, *args, **kwargs)

            def _timed_view(self, method, *args, **kwargs):
                if (probe.refine_gate is not None and args[2] > 9
                        and threading.get_ident() != probe.gui_thread):
                    started, release = probe.refine_gate
                    probe.refine_gate = None
                    started.set()
                    assert release.wait(15), "stale refinement probe timed out"
                started = time.perf_counter_ns()
                result = method(*args, **kwargs)
                ended = time.perf_counter_ns()
                timing = result["_perf_ns"]
                encoding = result.get("_array_encoding", "list")
                probe.queries.append({"start": started, "end": ended,
                                      "width": args[2], "range": list(args[:2]),
                                      "requested_keys": len(args[3]) if len(args) > 3 else None,
                                      "array_encoding": encoding,
                                      "series": len(result["series"]),
                                      "buckets": len(result["t"]) // (8 if encoding == "f64-native" else 1),
                                      "truncated": result["truncated"],
                                      "gui_thread": threading.get_ident() == probe.gui_thread, **timing})
                return result

        return SessionProxy()

    def wrap_paint(self, original):
        def paint(canvas, event):
            started = time.perf_counter_ns()
            try:
                return original(canvas, event)
            finally:
                self.frames.append((started, time.perf_counter_ns()))
        return paint

    def wrap_geometry(self, original):
        def geometry(canvas, key):
            prior = canvas._geometry.get(key)
            started = time.perf_counter_ns()
            result = original(canvas, key)
            state = "empty" if result is None else "hit" if result is prior else "built"
            self.paths.append((started, time.perf_counter_ns(), state))
            return result
        return geometry

    def mark(self):
        return (len(self.queries), len(self.frames), len(self.paths))

    def since(self, mark):
        return self.queries[mark[0]:], self.frames[mark[1]:], self.paths[mark[2]:]


def wait_for(app, predicate, label, timeout=90):
    from PySide6.QtTest import QTest
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(5)
    raise AssertionError(f"timeout waiting for {label}")


def settle(app, probe, canvas, mark, require_query=False):
    # The quiet interval is only a completion guard. It is excluded from the
    # measured interaction time by using the last actual paint/query timestamp.
    def done():
        queries, frames, _ = probe.since(mark)
        if not frames or (require_query and not queries):
            return False
        if (canvas.refinement_pending() or canvas._pan_timer.isActive()
                or canvas._viewport_timer.isActive() or canvas._point_readouts._running
                or canvas._point_readouts._timer.isActive()):
            return False
        last = max(frames[-1][1], *(q["end"] for q in queries)) if queries else frames[-1][1]
        return time.perf_counter_ns() - last >= 250_000_000
    wait_for(app, done, "paint and settled refinement")


def summarize(samples):
    queries = [q for sample in samples for q in sample["queries"]]
    frames = [f for sample in samples for f in sample["frames"]]
    paths = [p for sample in samples for p in sample["paths"]]
    render = distribution(end - start for start, end in frames)
    return {"samples": len(samples), "view_calls": len(queries), "paint_count": len(frames),
            "rust_query": distribution(q["rust_query"] for q in queries),
            "pyo3_transfer": distribution(q["pyo3_transfer"] for q in queries),
            "view_wall": distribution(q["end"] - q["start"] for q in queries),
            "qt_paint_including_path_build": render,
            "path_build": distribution(end - start for start, end, state in paths if state == "built"),
            "geometry_cache_hits": sum(state == "hit" for _, _, state in paths),
            "geometry_empty": sum(state == "empty" for _, _, state in paths),
            "backing_builds": sum(s.get("backing_builds", 0) for s in samples),
            "backing_hits": sum(s.get("backing_hits", 0) for s in samples),
            "background_view_calls": sum(not q["gui_thread"] for q in queries),
            "rust_query_per_interaction": distribution(sum(q["rust_query"] for q in s["queries"])
                                                       for s in samples if s["queries"]),
            "pyo3_transfer_per_interaction": distribution(sum(q["pyo3_transfer"] for q in s["queries"])
                                                          for s in samples if s["queries"]),
            "qt_paint_per_interaction": distribution(sum(end - start for start, end in s["frames"])
                                                     for s in samples),
            "event_dispatch": distribution(s["dispatch_end"] - s["start"] for s in samples if "dispatch_end" in s),
            "geometry_calls": len(paths),
            "first_paint_latency": distribution(s["frames"][0][1] - s["start"] for s in samples),
            "settled_latency": distribution(s["end"] - s["start"] for s in samples),
            "fps_estimate_from_mean_paint": 1000 / render["mean_ms"] if render else None,
            "rss_peak_bytes": max(s["rss_peak_bytes"] for s in samples),
            "queries": [{k: v for k, v in q.items() if k not in ("start", "end")} for q in queries]}


def verify_spikes(session, manifest, bounds, width):
    """Check every independent spike in the overview and its exact local window."""
    from gui.plot_transport import query_view
    full = query_view(session, *bounds, width)
    series = {row["key"]: row for row in full["series"]}
    assert len(series) == 24 and not full["truncated"]
    checked = []
    for spike in manifest["spikes"]:
        key, kind, expected = spike["key"], spike["kind"], spike["value"]
        reducer = min if kind == "min" else max
        def extrema(row):
            return reducer(v for v in row[kind] if v is not None and math.isfinite(v))
        assert math.isclose(extrema(series[key]), expected, abs_tol=1e-8), spike
        center = bounds[0] + spike["relative_us"] / 1e6
        narrow = query_view(session, center - .015, center + .015, width)
        local = next(row for row in narrow["series"] if row["key"] == key)
        assert not narrow["truncated"] and math.isclose(extrema(local), expected, abs_tol=1e-8), spike
        checked.append({"key": key, "kind": kind, "value": expected})
    return checked


def run(args, manifest, workdir):
    for key, subdir in (("HOME", "home"), ("CFFIXED_USER_HOME", "home"), ("TMPDIR", "tmp"),
                        ("FBLF_CONFIG_DIR", "config"), ("FAST_BLF_LOG_DIR", "logs"),
                        ("XDG_CONFIG_HOME", "xdg")):
        path = workdir / subdir
        path.mkdir(exist_ok=True)
        os.environ[key] = str(path)
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=str(args.scale),
                      FBLF_PLOT_PERF="1", FBLF_NO_AUTO_UPDATE="1", FBLF_NO_RESTORE_WORKSPACE="1")
    tempfile.tempdir = str(workdir / "tmp")
    from PySide6 import __version__ as qt_version
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from gui import main, plot_view, theme_tokens
    import fast_blf_core as core

    probe = Probe()
    original_open = core.open_plot_session
    keys = {f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"] for s in m["signals"]}
    app = QApplication(["bench_plot_perf"])
    main.load_theme(app, theme_tokens.LIGHT_MODE)
    theme_tokens.set_reduce_motion(True)
    with patch.object(core, "open_plot_session", lambda *a, **kw: probe.wrap_session(original_open(*a, **kw))), \
         patch.object(plot_view.PlotCanvas, "paintEvent", probe.wrap_paint(plot_view.PlotCanvas.paintEvent)), \
         patch.object(plot_view.PlotCanvas, "_ensure_geometry", probe.wrap_geometry(plot_view.PlotCanvas._ensure_geometry)):
        win = main.MainWindow()
        win.quiet_dialogs = True
        win.preview_cache_dir = str(workdir / "cache")
        win.preview_cache_budget_mb = 512
        win.switch_workspace("preview", animate=False, persist=False)
        win.resize(args.width, args.height)
        win.show()
        app.processEvents()
        ws = win.preview_workspace
        canvas = ws.canvas
        try:
            start = time.perf_counter_ns()
            cold_mark = probe.mark()
            win.add_blf_paths([str(args.fixture_dir / "plot_perf.blf")])
            win.bind_dbc_to_channel(1, str(args.fixture_dir / "plot_perf.dbc"))
            win.preview_btn_rescan.click()
            wait_for(app, lambda: win.dbc_worker is None, "DBC catalog")
            if win.chk_select_all.checkState() != Qt.CheckState.Checked:
                win.chk_select_all.click()
            assert ws.btn_start_preview.isEnabled(), "preview not available after selecting DBC signals"
            ws.btn_start_preview.click()
            wait_for(app, lambda: canvas.session is not None and win.plot_worker is None, "native session")
            ws.set_all_visible(True)
            canvas.set_mode("lanes")
            wait_for(app, lambda: set(canvas.active_keys()) == keys and set(canvas.visible_keys()) == keys
                     and not ws._uncached_keys and ws._add_worker is None, "all 24 active signals")
            settle(app, probe, canvas, cold_mark, require_query=True)
            cold_queries, cold_frames, cold_paths = probe.since(cold_mark)
            cold = summarize([{"start": start, "end": max(cold_frames[-1][1], cold_queries[-1]["end"]),
                               "queries": cold_queries, "frames": cold_frames, "paths": cold_paths,
                               "backing_builds": canvas.backing_counts()[0], "backing_hits": canvas.backing_counts()[1],
                               "rss_peak_bytes": rss_peak()}])
            session = canvas.session
            # Preview opens on the first 2% of the recording. Fit all before
            # the overview oracle and the deterministic interaction sequence.
            mark = probe.mark()
            ws.btn_fit_all.click()
            settle(app, probe, canvas, mark, True)
            bounds = tuple(canvas._display_range())
            assert math.isclose(bounds[1] - bounds[0], manifest["duration_us"] / 1e6, abs_tol=2e-6)
            assert canvas.time_format == "relative_s", canvas.time_format
            checked = verify_spikes(session, manifest, bounds, canvas._actual_width())

            def position(fraction):
                rect = canvas._time_rect()
                visible = canvas.visibleRegion().boundingRect()
                return QPoint(round(rect.left() + rect.width() * fraction), visible.top() + 65)

            def wheel(delta):
                pos = position(.5)
                event = QWheelEvent(QPointF(pos), QPointF(canvas.mapToGlobal(pos)), QPoint(), QPoint(0, delta),
                                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                    Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(canvas, event)

            # Prewarm the zoomed viewport before measuring the repeatable sequence.
            mark = probe.mark()
            wheel(120)
            settle(app, probe, canvas, mark, True)

            def pan(direction):
                pos = position(.5)
                button = Qt.MouseButton.MiddleButton
                QTest.mousePress(canvas, button, pos=pos)
                QTest.mouseMove(canvas, pos + QPoint(direction * 18, 0))
                QTest.mouseRelease(canvas, button, pos=pos + QPoint(direction * 18, 0))

            def drag_cursor(tag, direction):
                lo, hi = canvas._view
                value = getattr(canvas, f"_cursor_{tag.lower()}")
                pos = position((value - lo) / (hi - lo))
                button = Qt.MouseButton.LeftButton
                QTest.mousePress(canvas, button, pos=pos)
                QTest.mouseMove(canvas, pos + QPoint(direction * 12, 0))
                QTest.mouseRelease(canvas, button, pos=pos + QPoint(direction * 12, 0))
                assert getattr(canvas, f"_cursor_{tag.lower()}") != value, f"cursor {tag} did not move"

            def measure(action, require_query, range_changes=False):
                samples = []
                for i in range(args.repeat):
                    before = tuple(canvas._view)
                    marker = probe.mark()
                    builds, hits = canvas.backing_counts()
                    begin = time.perf_counter_ns()
                    action(i)
                    dispatch_end = time.perf_counter_ns()
                    settle(app, probe, canvas, marker, require_query)
                    queries, frames, paths = probe.since(marker)
                    if range_changes:
                        assert tuple(canvas._view) != before, "interaction did not change time range"
                        assert not queries[-1]["truncated"]
                        assert any(not q["gui_thread"] and q["width"] == canvas.waveform_pixel_budget()
                                   for q in queries), "no async high-resolution view"
                    end_builds, end_hits = canvas.backing_counts()
                    samples.append({"start": begin, "dispatch_end": dispatch_end, "end": max(frames[-1][1], queries[-1]["end"]) if queries else frames[-1][1],
                                    "queries": queries, "frames": frames, "paths": paths, "rss_peak_bytes": rss_peak(),
                                    "backing_builds": end_builds - builds, "backing_hits": end_hits - hits})
                return summarize(samples)

            refinement_before = canvas.refinement_counts()
            operations = {"zoom": measure(lambda i: wheel(120 if i % 2 == 0 else -120), True, True),
                          "pan": measure(lambda i: pan(1 if i % 2 == 0 else -1), True, True),
                          "hover": measure(lambda i: QTest.mouseMove(canvas, position(.35 if i % 2 == 0 else .55)), False)}
            ws.btn_ab.click()
            app.processEvents()
            assert canvas._ab_enabled
            operations["cursor_a"] = measure(lambda i: drag_cursor("A", 1 if i % 2 == 0 else -1), False)
            operations["cursor_b"] = measure(lambda i: drag_cursor("B", -1 if i % 2 == 0 else 1), False)
            refinement_after = canvas.refinement_counts()
            # Force a real older native query to finish after a newer interaction.
            # This correctness probe is outside the measured interaction samples.
            marker = probe.mark()
            started, release = threading.Event(), threading.Event()
            probe.refine_gate = (started, release)
            try:
                wheel(120)
                wait_for(app, started.is_set, "blocked older refinement")
                wheel(-120)
                wait_for(app, lambda: canvas._refiner._pending is not None, "queued latest refinement")
            finally:
                release.set()
            settle(app, probe, canvas, marker, True)
            final_refinement = canvas.refinement_counts()
            assert final_refinement["discarded"] > refinement_after["discarded"]
            assert final_refinement["applied"] == refinement_after["applied"] + 1
            signature = canvas._view_cache_sig(canvas.waveform_pixel_budget())
            assert all(canvas._tab_cache_store[k][0] == signature for k in canvas.waveform_viewport_keys())
            result = {"schema_version": 1, "frame_count": manifest["frame_count"], "signal_count": len(keys),
                    "fixture_sha256": manifest["sha256"], "repeat": args.repeat,
                    "window": {"size": [win.width(), win.height()], "canvas": [canvas.width(), canvas.height()],
                               "viewport": [ws.scroll.viewport().width(), ws.scroll.viewport().height()],
                               "device_pixel_ratio": canvas.devicePixelRatioF(), "mode": canvas.mode},
                    "environment": {"platform": platform.platform(), "python": platform.python_version(),
                                    "pyside": qt_version, "core_version": core.version(), "qt_platform": app.platformName()},
                    "cold_start": cold, "operations": operations, "golden_spikes": checked,
                    "async_refinement": {"background_view_calls": sum(op["background_view_calls"] for op in operations.values()),
                                         "measured_counts": {k: refinement_after[k] - refinement_before[k] for k in refinement_after},
                                         "stale_request_test": {"result": "passed", **{k: final_refinement[k] - refinement_after[k] for k in final_refinement}}},
                    "rss_peak_bytes": rss_peak()}
            if args.stability_cycles:
                def cycle():
                    bar = ws.scroll.verticalScrollBar()
                    assert bar.maximum() > 0
                    actions = (
                        (lambda: wheel(120), True), (lambda: wheel(-120), True),
                        (lambda: pan(1), True), (lambda: pan(-1), True),
                        (lambda: QTest.mouseMove(canvas, position(.35)), False),
                        (lambda: QTest.mouseMove(canvas, position(.55)), False),
                        (lambda: drag_cursor("A", 1), False), (lambda: drag_cursor("A", -1), False),
                        (lambda: drag_cursor("B", -1), False), (lambda: drag_cursor("B", 1), False),
                        (lambda: bar.setValue(bar.maximum()), False), (lambda: bar.setValue(0), False),
                    )
                    for action, query in actions:
                        marker = probe.mark()
                        action()
                        settle(app, probe, canvas, marker, query)

                result["stability"] = stability_probe(
                    app, ws, canvas, session, probe, cycle,
                    lambda: verify_spikes(session, manifest, bounds, canvas.waveform_pixel_budget()),
                    cycles=args.stability_cycles,
                )
            return result
        finally:
            win.close()
            app.processEvents()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--repeat", type=int, default=20)
    parser.add_argument("--stability-cycles", type=int, default=0,
                        help="cycles per stability round (3 rounds after timing, 0 disables)")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    args.fixture_dir = args.fixture_dir.resolve()
    assert args.repeat > 0 and args.scale > 0 and args.stability_cycles >= 0
    manifest = json.loads((args.fixture_dir / "manifest.json").read_text())
    for kind, digest in manifest["sha256"].items():
        with (args.fixture_dir / f"plot_perf.{kind}").open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == digest
    assert manifest["frame_count"] == (384 if args.smoke else 2_400_000) and len(manifest["spikes"]) == 24
    with tempfile.TemporaryDirectory(prefix="blf-perf-") as tmp:
        result = run(args, manifest, Path(tmp))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"output": str(args.output), "frames": result["frame_count"],
                      "signals": result["signal_count"], "spikes": len(result["golden_spikes"])}))


if __name__ == "__main__":
    main()
