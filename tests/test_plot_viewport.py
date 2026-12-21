"""Real cache/Qt viewport regressions for scoped waveform queries."""
import csv
import fast_blf_core as core
import pytest
from gui import plot_view
from make_plot_perf_fixture import generate
from tests.test_export_formula import app, _wait


class QueryRecorder:
    def __init__(self, session):
        self.session = session
        self.scopes = []

    def __getattr__(self, name):
        return getattr(self.session, name)

    def view_keys(self, t0, t1, width, keys):
        self.scopes.append((width, set(keys)))
        return self.session.view_keys(t0, t1, width, keys)

    def view(self, t0, t1, width):
        self.scopes.append((width, None))
        return self.session.view(t0, t1, width)

    def view_keys_packed(self, t0, t1, width, keys):
        self.scopes.append((width, set(keys)))
        return self.session.view_keys_packed(t0, t1, width, keys)

    def view_packed(self, t0, t1, width):
        self.scopes.append((width, None))
        return self.session.view_packed(t0, t1, width)


def test_scoped_native_views_preserve_extrema_and_active_signals(tmp_path):
    manifest = generate(tmp_path / "fixture", 64)
    keys = [f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"] for s in m["signals"]]
    cfg = {"blf_paths": [str(tmp_path / "fixture/plot_perf.blf")],
           "dbc_by_channel": {1: str(tmp_path / "fixture/plot_perf.dbc")},
           "selected": {"1": {m["name"]: [s["name"] for s in m["signals"]] for m in manifest["catalog"]}},
           "time_format": "relative_s", "cache_dir": str(tmp_path / "cache")}
    session = core.open_plot_session(cfg)
    try:
        session.add_signals(keys)
        bounds = session.time_bounds()
        t0, t1 = bounds["t_min"], bounds["t_max"]
        subset = keys[::4]
        small = session.view_keys(t0, t1, 32, subset + ["unknown", subset[0]])
        assert not small["truncated"]
        assert {row["key"] for row in small["series"]} == set(subset)
        assert len(small["t"]) <= 32
        for row in small["series"]:
            assert min(row["min"]) == -300 and max(row["max"]) == 300
        assert session.view_keys(t0, t1, 32, [])["series"] == []
        full = session.view(t0, t1, 32)
        assert {row["key"] for row in full["series"]} == set(keys)
    finally:
        session.close()


def test_scrolling_queries_and_paints_only_exposed_lanes_and_exports_all(app, tmp_path):
    manifest = generate(tmp_path / "fixture", 2048)
    keys = [f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"] for s in m["signals"]]
    cfg = {"blf_paths": [str(tmp_path / "fixture/plot_perf.blf")],
           "dbc_by_channel": {1: str(tmp_path / "fixture/plot_perf.dbc")},
           "selected": {"1": {m["name"]: [s["name"] for s in m["signals"]] for m in manifest["catalog"]}},
           "time_format": "relative_s", "cache_dir": str(tmp_path / "cache")}
    session = QueryRecorder(core.open_plot_session(cfg))
    session.add_signals(keys)
    ws = plot_view.PreviewWorkspace()
    ws.resize(1000, 510)
    ws.show()
    app.processEvents()
    canvas = ws.canvas
    try:
        ws.set_session(session, session.info(), session.stats(keys), cfg, keys, settings={"mode": "lanes"})
        canvas.fit_all()
        _wait(app, lambda: 0 < len(canvas.waveform_viewport_keys()) < len(keys)
              and set(canvas.waveform_viewport_keys()).issubset(canvas._cache), 5, "initial viewport")
        initial = set(canvas.waveform_viewport_keys())
        assert session.scopes[-1][1] == initial
        assert set(canvas._cache) == initial
        assert set(canvas.active_keys()) == set(keys)

        painted = []
        draw = canvas._draw_series
        canvas._draw_series = lambda painter, key: (painted.append(key), draw(painter, key))[1]
        canvas._backing_pixmap = None  # inspect the static rebuild, not a cached blit
        canvas.update()
        _wait(app, lambda: bool(painted), 5, "paint")
        assert set(painted).issubset(initial)

        # Numeric readouts for unexposed lanes are bounded point queries,
        # and the covered waveforms remain limited to the actual viewport.
        offscreen = next(key for key in keys if key not in initial)
        canvas.set_ab_mode(True)
        _wait(app, lambda: canvas._cursor_a is not None and canvas._reading(offscreen, canvas._cursor_a).value is not None,
              5, "offscreen point readout")
        assert any(width <= 9 and offscreen in scope for width, scope in session.scopes if scope is not None)
        complete = canvas.full_window_caches()[offscreen]
        for time in (canvas._cursor_a, canvas._cursor_b):
            expected = canvas._sample_at_time(complete, time, line_style=canvas.style(offscreen).line_style)
            assert canvas._reading(offscreen, time).value == pytest.approx(expected)
        canvas.set_ab_mode(False)

        painted.clear()
        bar = ws.scroll.verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(bar.maximum())
        _wait(app, lambda: not set(canvas.waveform_viewport_keys()).intersection(initial)
              and set(canvas.waveform_viewport_keys()).issubset(canvas._cache), 5, "scrolled viewport")
        scrolled = set(canvas.waveform_viewport_keys())
        assert scrolled and set(canvas._cache) == scrolled
        assert any(scope == scrolled and width > 9 for width, scope in session.scopes)
        app.processEvents()
        painted.clear()
        canvas._backing_pixmap = None
        canvas.update()
        _wait(app, lambda: bool(painted), 5, "scrolled paint")
        assert set(painted).issubset(scrolled)

        target = tmp_path / "window.csv"
        ws.export_window_csv(str(target))
        with target.open(encoding="utf-8-sig") as stream:
            header = next(csv.reader(stream))
        assert all(f"{key}_min" in header for key in keys)
        painted.clear()
        assert not canvas.grab_full_waveform().isNull()
        assert set(painted) == set(keys)
        assert set(canvas._cache) == scrolled

        # Overlay and common-unit layouts must refill any newly exposed keys.
        ws.apply_mode("multi_axis")
        _wait(app, lambda: set(canvas._cache) == set(keys), 5, "overlay scope")
        ws.apply_mode("unit_lanes")
        _wait(app, lambda: set(canvas.waveform_viewport_keys()).issubset(canvas._cache), 5, "unit lanes scope")
        assert set(canvas.active_keys()) == set(keys)
    finally:
        ws.close()
        app.processEvents()


def test_late_numeric_readouts_do_not_reposition_floating_controls(app, monkeypatch):
    ws = plot_view.PreviewWorkspace()
    ws.resize(1000, 510)
    ws.show()
    app.processEvents()
    try:
        payload = {"ab_enabled": True, "cursor_a": 1.0, "cursor_b": 2.0,
                   "dt": 1.0, "freq_hz": 1.0,
                   "rows": [{"key": "offscreen", "val_a": None, "val_b": None}]}
        positioned = []
        original = ws._position_floating_overlays
        monkeypatch.setattr(ws, "_position_floating_overlays", lambda: (positioned.append(True), original())[1])
        ws._on_cursor_float_updated(payload)
        assert ws.cursor_float_strip.isVisible()
        assert positioned == [True]
        geometry = ws.cursor_float_strip.geometry()

        # Async results arrive with the same times and new numeric values.
        # They must still update the panels, but need no float geometry work.
        payload["rows"] = [{"key": "offscreen", "val_a": 3.0, "val_b": 6.0, "delta": 3.0}]
        ws._on_cursor_float_updated(payload)
        assert positioned == [True]
        assert ws.cursor_float_strip.geometry() == geometry
        payload["cursor_b"] = 2.5
        ws._on_cursor_float_updated(payload)
        assert positioned == [True, True]
    finally:
        ws.close()
        app.processEvents()
