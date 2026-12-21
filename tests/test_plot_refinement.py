"""Viewport-sized backing cache and superseded native refinement tests."""
from threading import Event, get_ident

import fast_blf_core as core
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtTest import QTest

from gui import plot_render_buffer, plot_view
from make_plot_perf_fixture import generate
from tests.test_export_formula import app, _wait


def test_solid_envelope_raster_retains_extrema_and_disconnected_segments(app):
    path = QPainterPath()
    path.moveTo(10, 50)
    path.lineTo(20, 5)
    path.lineTo(20, 95)
    path.moveTo(40, 50)
    path.lineTo(50, 50)
    image = QImage(64, 104, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    pen = QPen(QColor("red"))
    pen.setWidthF(1.5)
    pen.setCosmetic(True)
    painter.setPen(pen)
    plot_render_buffer.draw_envelope(painter, path)
    painter.end()
    assert image.pixelColor(20, 5) == QColor("red")
    assert image.pixelColor(20, 95) == QColor("red")
    assert image.pixelColor(30, 50) == QColor("white")

    class StrokeRecorder:
        def __init__(self, stroke):
            self.stroke = stroke
            self.paths = []

        def pen(self):
            return self.stroke

        def drawPath(self, value):
            self.paths.append(value)

    for color, style in ((QColor("red"), Qt.PenStyle.DashLine),
                         (QColor(255, 0, 0, 120), Qt.PenStyle.SolidLine)):
        stroke = QPen(color)
        stroke.setStyle(style)
        recorder = StrokeRecorder(stroke)
        plot_render_buffer.draw_envelope(recorder, path)
        assert recorder.paths == [path]


def test_cursor_motion_reuses_static_viewport_layer(app, monkeypatch):
    scroll = plot_view.PlotScrollArea()
    canvas = plot_view.PlotCanvas()
    scroll.setWidgetResizable(True)
    scroll.setWidget(canvas)
    scroll.resize(900, 460)
    scroll.show()
    keys = [f"ch1/M/S{i}" for i in range(24)]
    data = {"t_min": 0., "t_max": 1., "series": [
        {"key": key, "signal": key, "unit": "V", "t": [0., .5, 1.],
         "min": [0., 3., 0.], "max": [0., 5., 0.], "mean": [0., 4., 0.]}
        for key in keys
    ]}
    try:
        canvas.set_static_data(data, max_initial=None)
        canvas.fit_all()
        _wait(app, lambda: canvas._backing_pixmap is not None, 5, "viewport backing")
        assert canvas.height() > scroll.viewport().height()
        assert canvas._backing_pixmap.deviceIndependentSize().height() <= scroll.viewport().height() + 1
        initial_key = canvas._backing_pixmap.cacheKey()
        builds, hits = canvas.backing_counts()
        painted = []
        original = canvas._draw_series
        monkeypatch.setattr(canvas, "_draw_series", lambda painter, key: (painted.append(key), original(painter, key))[1])
        x = round(canvas._time_rect().center().x())
        QTest.mouseMove(canvas, QPoint(x, 75))
        _wait(app, lambda: canvas.backing_counts()[1] > hits, 5, "hover blit")
        canvas.set_ab_mode(True)
        app.processEvents()
        a = canvas._cursor_a
        pos = QPoint(round(canvas._time_rect().left() + .25 * canvas._time_rect().width()), 75)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=pos)
        QTest.mouseMove(canvas, pos + QPoint(15, 0))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=pos + QPoint(15, 0))
        app.processEvents()
        assert canvas._cursor_a != a
        assert canvas.backing_counts()[0] == builds
        assert canvas._backing_pixmap.cacheKey() == initial_key and not painted

        canvas.set_series_color(keys[0], "#ab1234")
        _wait(app, lambda: canvas.backing_counts()[0] > builds, 5, "style invalidation")
        assert painted and set(painted).issubset(canvas.waveform_viewport_keys())
        builds = canvas.backing_counts()[0]
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        _wait(app, lambda: canvas.backing_counts()[0] > builds, 5, "scroll invalidation")
        assert canvas._backing_pixmap.deviceIndependentSize().height() <= scroll.viewport().height() + 1
        painted.clear()
        assert not canvas.grab_full_waveform().isNull()
        assert set(painted) == set(keys)
    finally:
        scroll.close()
        app.processEvents()


class DelayedSession:
    def __init__(self, session):
        self.session = session
        self.gui_thread = get_ident()
        self.block = False
        self.started = Event()
        self.release = Event()
        self.background_ranges = []

    def __getattr__(self, name):
        return getattr(self.session, name)

    def view(self, t0, t1, width):
        return self._view(self.session.view, t0, t1, width)

    def view_packed(self, t0, t1, width):
        return self._view(self.session.view_packed, t0, t1, width)

    def _view(self, method, t0, t1, width):
        if get_ident() != self.gui_thread:
            self.background_ranges.append((t0, t1, width))
            if self.block:
                self.block = False
                self.started.set()
                assert self.release.wait(10)
        return method(t0, t1, width)


def test_native_refinement_is_nonblocking_and_only_latest_applies(app, tmp_path):
    manifest = generate(tmp_path / "fixture", 2048)
    msg = manifest["catalog"][0]
    signal = msg["signals"][0]
    key = f"ch1/{msg['name']}/{signal['name']}"
    cfg = {"blf_paths": [str(tmp_path / "fixture/plot_perf.blf")],
           "dbc_by_channel": {1: str(tmp_path / "fixture/plot_perf.dbc")},
           "selected": {"1": {msg["name"]: [signal["name"]]}},
           "time_format": "relative_s", "cache_dir": str(tmp_path / "cache")}
    session = DelayedSession(core.open_plot_session(cfg))
    session.add_signals([key])
    canvas = plot_view.PlotCanvas()
    canvas.resize(900, 460)
    canvas.show()
    try:
        canvas.set_session(session, session.info(), session.stats([key]), allowed_keys=[key], initial_keys=[key])
        canvas.fit_all()
        _wait(app, lambda: not canvas.refinement_pending(), 5, "initial views")
        original = canvas.refinement_counts()
        session.block = True
        canvas.wheel_at(canvas._time_rect().center(), 120)
        assert 60 <= canvas._refine_timer.interval() <= 100
        assert canvas._last_fetch_width == canvas._coarse_width()
        _wait(app, session.started.is_set, 5, "first native background query")
        first = tuple(canvas._display_range())

        # The GUI event loop and second coarse preview work while the first
        # real native high-resolution query is held in its worker.
        tick = []
        QTimer.singleShot(0, lambda: tick.append(True))
        canvas.wheel_at(canvas._time_rect().center(), 120)
        latest = tuple(canvas._display_range())
        assert latest != first
        _wait(app, lambda: tick and canvas._refiner._pending is not None, 5, "latest request queued")
        assert canvas.refinement_counts()["applied"] == original["applied"]
        session.release.set()
        _wait(app, lambda: not canvas.refinement_pending(), 5, "latest high-resolution result")
        result = canvas.refinement_counts()
        assert result["discarded"] == original["discarded"] + 1
        assert result["applied"] == original["applied"] + 1
        assert result["failed"] == original["failed"]
        assert session.background_ranges[-2:] == [(*first, canvas.waveform_pixel_budget()),
                                                  (*latest, canvas.waveform_pixel_budget())]
        assert canvas._tab_cache_store[key][0] == canvas._view_cache_sig(canvas.waveform_pixel_budget())
        assert canvas._last_fetch_width == canvas.waveform_pixel_budget()
    finally:
        session.release.set()
        canvas.close_session()
        canvas.close()
        app.processEvents()
