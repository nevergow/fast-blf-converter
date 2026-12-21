"""Pixel budget, extrema and real native zoom refinement regressions."""
import math

import fast_blf_core as core
import pytest

from gui import plot_resolution, plot_view
from make_plot_perf_fixture import generate
from tests.test_export_formula import app, _wait
from tests.test_plot_viewport import QueryRecorder


def test_pixel_envelope_preserves_extrema_and_boundary_samples():
    assert plot_resolution.pixel_budget(100.9, 2.0) == 201
    assert plot_resolution.pixel_budget(20) == 20
    assert plot_resolution.pixel_budget(10000) == plot_view.MAX_FETCH_WIDTH
    times = [-1.0, -.1] + [i / 1000 for i in range(1001)] + [1.1, 2.0]
    values = [0.] * len(times)
    values[2 + 113] = -300.
    values[2 + 119] = 250.
    values[2 + 1000] = 350.
    points = plot_resolution.envelope_points(times, values, values, values, 0., 1., 10)
    assert len(points) == 12
    assert (points[0][0], points[-1][0]) == (-.1, 1.1)
    assert min(row[1] for row in points) == -300.
    assert max(row[2] for row in points) == 350.
    assert points[2][1:3] == (-300., 250.)
    assert len({min(9, int(row[0] * 10)) for row in points[1:-1]}) == 10


def test_native_query_uses_actual_plot_width_and_refines_zoom(app, tmp_path):
    manifest = generate(tmp_path / "fixture", 2048)
    keys = [f"ch1/{m['name']}/{s['name']}" for m in manifest["catalog"][:1] for s in m["signals"]]
    cfg = {"blf_paths": [str(tmp_path / "fixture/plot_perf.blf")],
           "dbc_by_channel": {1: str(tmp_path / "fixture/plot_perf.dbc")},
           "selected": {"1": {m["name"]: [s["name"] for s in m["signals"]]
                              for m in manifest["catalog"][:1]}},
           "time_format": "relative_s", "cache_dir": str(tmp_path / "cache")}
    session = QueryRecorder(core.open_plot_session(cfg))
    session.add_signals(keys)
    canvas = plot_view.PlotCanvas()
    canvas.resize(960, 520)
    canvas.show()
    try:
        canvas.set_session(session, session.info(), session.stats(keys), allowed_keys=keys,
                           initial_keys=keys, max_initial=None)
        for mode in ("lanes", "unit_lanes", "multi_axis", "single_axis"):
            canvas.set_mode(mode)
            canvas.fit_all()
            app.processEvents()
            budget = math.floor(canvas._time_rect().width() * canvas.devicePixelRatioF())
            assert budget < canvas.width() * canvas.devicePixelRatioF()
            assert canvas.waveform_pixel_budget() == session.scopes[-1][0] == budget
            assert all(len(canvas.cache_for(key).times) <= budget for key in keys)
            cache = canvas.cache_for(keys[0])
            assert min(cache.mins) == -300. and max(cache.maxs) == 300.

        full_span = canvas._view[1] - canvas._view[0]
        budget = canvas.waveform_pixel_budget()
        start = len(session.scopes)
        canvas.wheel_at(canvas._time_rect().center(), 120)
        assert session.scopes[start][0] == min(plot_view.COARSE_WIDTH, budget)
        _wait(app, lambda: not canvas._refine_timer.isActive() and len(session.scopes) > start + 1,
              5, "native zoom refinement")
        assert session.scopes[-1][0] == budget
        assert canvas._view[1] - canvas._view[0] < full_span
        assert len(canvas.cache_for(keys[0]).times) <= budget
    finally:
        canvas.close_session()
        canvas.close()
        app.processEvents()


def test_dense_static_scatter_draws_both_extrema_within_pixel_budget(app):
    canvas = plot_view.PlotCanvas()
    canvas.resize(460, 300)
    canvas.show()
    count = 5000
    key = "ch1/M/Spike"
    times = [i / (count - 1) for i in range(count)]
    lows, highs, means = [0.] * count, [0.] * count, [0.] * count
    lows[2000], highs[2000] = -300., 350.
    try:
        canvas.set_static_data({"t_min": 0., "t_max": 1., "series": [
            {"key": key, "signal": "Spike", "unit": "V", "t": times,
             "min": lows, "max": highs, "mean": means},
        ]})
        canvas.fit_all()
        canvas.set_series_line_style(key, "scatter")
        app.processEvents()
        points = canvas._ensure_geometry(key)["scatter"]
        assert points.size() <= 2 * canvas.waveform_pixel_budget()
        rect = canvas._rect_for_key(key)
        top, bottom = canvas._lane_plot_bounds(rect)
        lo, hi = canvas.effective_y_range(key)
        ys = [points.at(i).y() for i in range(points.size())]
        assert min(ys) == pytest.approx(bottom - (350. - lo) * (bottom - top) / (hi - lo))
        assert max(ys) == pytest.approx(bottom - (-300. - lo) * (bottom - top) / (hi - lo))
        # Display decimation must not discard the source used by readouts/CSV.
        assert len(canvas.cache_for(key).times) == count
        assert min(canvas.cache_for(key).mins) == -300.
        assert max(canvas.cache_for(key).maxs) == 350.
    finally:
        canvas.close()
        app.processEvents()
