"""Packed native waveform buffers preserve legacy values and GUI semantics."""
import struct

import fast_blf_core as core
import pytest

from gui import plot_transport, plot_view
from test_dbc_enum_native import recording
from test_dbc_enum_session import CHANNEL2, EXTENDED, PLAIN, STANDARD
from tests.test_export_formula import app


KEYS = [STANDARD, EXTENDED, CHANNEL2, PLAIN]


def _bytes(values):
    return struct.pack(f"={len(values)}d", *values)


def test_packed_cache_column_preserves_list_comparison_and_buffer_identity():
    raw = _bytes([10., 11., 10.5])
    column = plot_transport.numeric_column(memoryview(raw).cast("d"))
    assert column == [10., 11., 10.5] and [10., 11., 10.5] == column
    assert column[1:] == [11., 10.5] and column[-1] == 10.5
    assert column != [10., 11.] and column != [10., 11., 0.]
    assert column.buffer.obj is raw and column[1:].buffer.obj is raw
    assert column.buffer.readonly
    assert plot_transport.numeric_column(column) is column
    with pytest.raises(TypeError):
        column[0] = 0.


def _assert_same_view(legacy, packed):
    assert packed["_array_encoding"] == "f64-native"
    assert isinstance(packed["t"], bytes) and packed["t"] == _bytes(legacy["t"])
    for name in ("truncated", "t_min_str", "t_max_str", "t_axis"):
        assert packed[name] == legacy[name]
    assert len(packed["series"]) == len(legacy["series"])
    for old, new in zip(legacy["series"], packed["series"], strict=True):
        assert new["key"] == old["key"]
        for name in ("left", "right", "frame_id"):
            assert new.get(name) == old.get(name)
        for name in ("min", "max", "mean"):
            # Byte comparison covers IEEE-754 NaN, signed zero and exact extrema.
            assert isinstance(new[name], bytes) and new[name] == _bytes(old[name])
    view = plot_transport.unpack_view(packed)
    assert view["t"].readonly and view["t"].format == "d"
    assert _bytes(view["t"]) == _bytes(legacy["t"])
    for old, new in zip(legacy["series"], view["series"], strict=True):
        for name in ("min", "max", "mean"):
            assert new[name].readonly and new[name].format == "d"
            assert _bytes(new[name]) == _bytes(old[name])


def test_packed_native_views_are_bit_exact_and_scoped(recording, tmp_path):
    session = core.open_plot_session(dict(recording, cache_dir=str(tmp_path / "cache")))
    try:
        assert session.add_signals(KEYS)["pending"] == 0
        for fmt in ("relative_s", "relative_ms", "absolute", "unix_s"):
            session.set_time_format(fmt)
            bounds = session.time_bounds()
            lo, hi = bounds["t_min"], bounds["t_max"]
            _assert_same_view(session.view(lo, hi, 7), session.view_packed(lo, hi, 7))
            scope = [STANDARD, EXTENDED, STANDARD, "unknown"]
            _assert_same_view(session.view_keys(lo, hi, 31, scope),
                              session.view_keys_packed(lo, hi, 31, scope))
            _assert_same_view(session.view_keys(lo, hi, 31, []),
                              session.view_keys_packed(lo, hi, 31, []))
            _assert_same_view(session.view(lo, hi, 0), session.view_packed(lo, hi, 0))
        assert set(row["key"] for row in session.view(lo, hi, 7)["series"]) == set(KEYS)
    finally:
        session.close()


def test_canvas_shares_readonly_time_axis_and_preserves_unix_readings(app, recording, tmp_path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="unix_s")
    session = core.open_plot_session(cfg)
    assert session.add_signals(KEYS)["pending"] == 0
    canvas = plot_view.PlotCanvas(time_format="unix_s")
    canvas.resize(960, 600)
    try:
        canvas.set_session(session, session.info(), session.stats(KEYS), allowed_keys=KEYS,
                           initial_keys=KEYS, max_initial=None)
        canvas.fit_all()
        caches = [canvas.cache_for(key) for key in KEYS]
        first = caches[0]
        assert isinstance(first.times, plot_transport.PackedColumn) and first.times.buffer.readonly
        assert all(row.times is first.times for row in caches)
        assert all(isinstance(row.mins.buffer.obj, bytes) and row.mins.buffer.readonly for row in caches)
        with pytest.raises(TypeError):
            first.mins[0] = 0.
        legacy = canvas._cache_from_view(session.view(*canvas._display_range(), canvas.waveform_pixel_budget()))
        for key, cache in zip(KEYS, caches, strict=True):
            for name in ("times", "mins", "maxs", "means"):
                assert _bytes(getattr(cache, name)) == _bytes(getattr(legacy[key], name))
            assert cache.left_anchor == legacy[key].left_anchor
            assert cache.right_anchor == legacy[key].right_anchor
        t = .8
        assert canvas._sample_at_time(canvas.cache_for(PLAIN), t) == canvas._sample_at_time(legacy[PLAIN], t)
        assert 0. <= first.times[0] <= canvas._view[1]
        # Pending/missing statistics use the cache's extrema without requiring lists.
        canvas._stats.clear()
        lo, hi = canvas._series_range(STANDARD)
        assert lo < 10. < hi
    finally:
        canvas.close_session()
        canvas.close()
        app.processEvents()
