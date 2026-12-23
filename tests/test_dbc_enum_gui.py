"""Real BLF/DBC, native PlotSession and offscreen Qt readout regressions."""
from contextlib import contextmanager
from pathlib import Path
from threading import Event, get_ident
from time import monotonic

import fast_blf_core as core
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui import i18n, plot_view, theme_tokens
from test_dbc_enum_native import EXT, SAMPLES, STD, STATES, recording, write_blf
from test_dbc_enum_session import CHANNEL2, EXTENDED, PLAIN, STANDARD


KEYS = [STANDARD, EXTENDED, CHANNEL2, PLAIN]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _until(app, predicate, seconds=3):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(5)
    assert predicate(), "Qt readout did not settle before the deadline"


@contextmanager
def _workspace(app):
    ws = plot_view.PreviewWorkspace()
    try:
        ws.resize(1460, 850)
        yield ws
    finally:
        ws.shutdown()
        ws.close()
        app.processEvents()


def _rows(payload):
    return {row["key"]: row for row in payload.get("rows", [])}


def _item(ws, key=STANDARD):
    return ws.selected_panel._items_by_key[key]


def _mount(ws, app, *, session=None, cfg=None, keys=KEYS, static=None, partial=None):
    if session is not None:
        assert cfg is not None
        assert session.add_signals(keys)["pending"] == 0
        info = session.info()
        ws.set_session(session, info, config=cfg, initial_keys=keys, active_tab_keys=keys,
                       time_format=cfg["time_format"], settings={"mode": "lanes", "visible": keys})
        rows = [item for item in info["signals"] if item["key"] in keys]
    elif static is not None:
        ws.set_static_data(static, time_format="relative_s", settings={"mode": "lanes"})
        rows = static["series"]
    else:
        assert partial is not None
        ws.update_streaming_preview(partial)
        rows = partial["series"]
    ws.selected_panel.set_items(rows, session_active=True)
    ws.show()
    ws.set_legend_visible(True)
    ws.canvas.reset_view()
    app.processEvents()
    assert ws.selected_panel.isVisible()


def _point(canvas, t):
    rect = canvas._time_rect()
    lo, hi = canvas._view
    return QPoint(round(rect.left() + (t - lo) * rect.width() / (hi - lo)), round(rect.top() + 75))


def _hover(canvas, t):
    QTest.mouseMove(canvas, _point(canvas, t))


def _drag(canvas, marker, t):
    start = _point(canvas, getattr(canvas, f"_cursor_{marker}"))
    finish = _point(canvas, t)
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas, finish)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=finish)


def _wait_row(app, events, field, expect, key=STANDARD):
    _until(app, lambda: bool(events) and _rows(events[-1]).get(key, {}).get(field, object()) == expect)
    return _rows(events[-1])[key]


def test_real_hover_uses_frames_not_view_mean(app, recording, tmp_path):
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"), time_format="relative_ms")
    with _workspace(app) as ws:
        session = core.open_plot_session(cfg)
        _mount(ws, app, session=session, cfg=cfg)
        assert set(plot_view._allowed_keys_from_selection({"1": {"Twin": ["State"]}}, session.info())) == {STANDARD, EXTENDED}
        events, texts = [], []
        ws.canvas.cursor_data_changed.connect(events.append)
        ws.canvas.readout_changed.connect(texts.append)
        ws.canvas.set_view_window(0, .3, coarse=False)
        app.processEvents()
        # Keep the real resized Qt canvas interactive while explicitly requesting
        # a one-pixel native view (0 and 2 give the misleading physical mean 10.5).
        ws.canvas._request_view(1, force=True)
        bucket = ws.canvas._cache[STANDARD]
        assert (bucket.mins, bucket.maxs, bucket.means) == ([10], [11], [10.5])
        _hover(ws.canvas, .125)
        row = _wait_row(app, events, "hover_enum", "Zero")
        assert events[-1]["hover_t"] == pytest.approx(.125, abs=.001)
        assert (row["hover_val"], row["unit"]) == (10, "V")
        assert "Zero" in texts[-1] and "RealOne" not in texts[-1]
        assert "Zero" in _item(ws).data(plot_view._SEL_VAL_ROLE)
        assert "10" in _item(ws).toolTip() and "RealOne" not in _item(ws).toolTip()
        _hover(ws.canvas, .065)
        _wait_row(app, events, "hover_val", None, EXTENDED)
        assert "ExtendedZero" not in _item(ws, EXTENDED).toolTip()
        _hover(ws.canvas, .135)
        _wait_row(app, events, "hover_enum", "ExtendedZero", EXTENDED)
        assert _rows(events[-1])[CHANNEL2]["hover_enum"] == "ChannelTwoZero"
        assert _rows(events[-1])[PLAIN]["hover_val"] == 42
        assert _rows(events[-1])[PLAIN]["hover_enum"] is None
        ws.canvas.reset_view()
        app.processEvents()
        _hover(ws.canvas, .8)
        assert _wait_row(app, events, "hover_enum", "Neg")["hover_val"] == 9.5
        _hover(ws.canvas, 1.1)
        assert _wait_row(app, events, "hover_val", 11.5)["hover_enum"] is None
        assert "11.5" in _item(ws).data(plot_view._SEL_VAL_ROLE)
        assert "Neg" not in _item(ws).toolTip()
        _hover(ws.canvas, 1.25)
        assert _wait_row(app, events, "hover_enum", "RealOne")["hover_val"] == 10.5
        assert events[-1]["hover_t"] == pytest.approx(1.25)
        _hover(ws.canvas, .8)
        _wait_row(app, events, "hover_enum", "Neg")
        assert ws.canvas.set_signal_outlier_filter(STANDARD, {"mode": "range", "min": 9.75, "max": 11})["removed"] == 2
        assert _wait_row(app, events, "hover_enum", "ExtendedZero", EXTENDED)
        assert _rows(events[-1])[STANDARD]["hover_val"] is None
        assert _item(ws).data(plot_view._SEL_VAL_ROLE) == "—" and "Neg" not in _item(ws).toolTip()
        ws.canvas.set_signal_outlier_filter(STANDARD, None)
        _wait_row(app, events, "hover_enum", "Neg")


def test_drag_c_and_ab_updates_actual_panels_and_chips(app, recording, tmp_path, monkeypatch):
    monkeypatch.setattr(theme_tokens, "_REDUCE_MOTION_CACHE", True)
    cfg = dict(recording, cache_dir=str(tmp_path / "cache"))
    with _workspace(app) as ws:
        _mount(ws, app, session=core.open_plot_session(cfg), cfg=cfg)
        ws.apply_mode("multi_axis")
        ws.drawer.open_page("cursor")
        _until(app, lambda: ws.cursor_drawer.isVisible() and not ws.drawer.is_animating())
        events = []
        ws.canvas.cursor_data_changed.connect(events.append)
        QTest.mouseClick(ws.btn_single_cursor, Qt.MouseButton.LeftButton)
        _drag(ws.canvas, "c", .8)
        assert _wait_row(app, events, "enum_c", "Neg")["val_c"] == 9.5
        labels = ws.cursor_drawer._rows[STANDARD]
        chip = ws.signal_chip_strip._val_labels[STANDARD]
        assert all("Neg" in text for text in (labels._val_c.text(), labels._val_c.toolTip(), chip.text(),
                                               ws.cursor_float_strip.lbl_summary.text(), _item(ws).toolTip()))
        assert chip.isVisible() and labels._val_c.isVisible()
        QTest.mouseClick(ws.btn_ab, Qt.MouseButton.LeftButton)
        _drag(ws.canvas, "a", .13)
        _drag(ws.canvas, "b", 1.25)
        row = _wait_row(app, events, "enum_b", "RealOne")
        assert (row["val_a"], row["enum_a"], row["val_b"], row["delta"]) == (10, "Zero", 10.5, .5)
        assert "Zero" in labels._val_a.text() and "RealOne" in labels._val_b.text()
        assert float(labels._val_d.text()) == .5 and not labels._val_d.toolTip()
        for text in (_item(ws).data(plot_view._SEL_VAL_ROLE), _item(ws).toolTip(), chip.text(),
                     ws.cursor_float_strip.lbl_summary.text()):
            assert all(label in text for label in ("Zero", "RealOne", "ΔY")), text
        QTest.mouseClick(ws.btn_ab, Qt.MouseButton.LeftButton)
        assert "RealOne" not in labels._val_b.toolTip()
        assert "RealOne" not in ws.cursor_float_strip.lbl_summary.toolTip()


def test_static_and_progressive_only_report_bucket_evidence(app, recording, tmp_path):
    blf = tmp_path / "buckets.blf"
    write_blf(blf, [*((t, 1, STD, raw) for t, raw in SAMPLES),
                    *((10 + i * .01, 1, STD, 2 * (i % 2)) for i in range(27)),
                    (30, 1, STD, 1), (.125, 1, EXT, 0), (.375, 1, EXT, 0), (0, 2, STD, 0)])
    cfg = dict(recording, blf_paths=[str(blf)], cache_dir=str(tmp_path / "partial"), preview_keys=KEYS)
    static = core.series_for_plot(dict(cfg, buckets=100))
    first = next(row for row in static["series"] if row["key"] == STANDARD)
    assert (first["min"][0], first["max"][0], first["mean"][0]) == (10, 11, 10.5)
    messages = []
    session = core.open_plot_session(cfg, messages.append)
    session.close()
    partial = [m["partial_preview"] for m in messages if m.get("stage") == "preview_chunk"][-1]
    for name, data in (("static", static), ("partial", partial)):
        with _workspace(app) as ws:
            _mount(ws, app, **{name: data})
            events = []
            ws.canvas.cursor_data_changed.connect(events.append)
            meta = ws.canvas._signal_meta
            assert set(KEYS) <= set(meta)
            assert (meta[STANDARD]["enum_values"], meta[STANDARD]["factor"], meta[STANDARD]["offset"]) == (STATES, .5, 10)
            assert meta[STANDARD]["frame_id"] == STD and meta[EXTENDED]["frame_id"] == EXT
            enum_row = next(row for row in data["series"] if row["key"] == STANDARD)
            mixed = next(t for t, lo, hi, mean in zip(enum_row["t"], enum_row["min"], enum_row["max"], enum_row["mean"])
                         if (lo, hi, mean) == (10, 11, 10.5))
            ws.canvas.set_view_window(0, 2, coarse=False)
            _hover(ws.canvas, mixed)
            assert _wait_row(app, events, "hover_enum", i18n.tr("混合状态"))["hover_val"] == 10.5
            assert i18n.tr("混合状态") in _item(ws).toolTip() and "RealOne" not in _item(ws).toolTip()
            # Empty gap: do not inherit the nearest occupied bucket.
            _hover(ws.canvas, 1.8)
            _wait_row(app, events, "hover_val", None)
            assert _item(ws).data(plot_view._SEL_VAL_ROLE) == "—"
            ext = next(row for row in data["series"] if row["key"] == EXTENDED)
            _hover(ws.canvas, ext["t"][0])
            assert _wait_row(app, events, "hover_enum", "ExtendedZero", EXTENDED)["hover_val"] == 10


class _ObservedSession:
    """Instrument only the scheduling boundary; answers always come from Rust."""

    def __init__(self, native):
        self.native = native
        self.calls = []
        self.entered = Event()
        self.release = Event()
        self.hold_next = False

    def __getattr__(self, name):
        return getattr(self.native, name)

    def enum_samples(self, keys, times):
        self.calls.append((keys, times, get_ident()))
        result = self.native.enum_samples(keys, times)
        if self.hold_next:
            self.hold_next = False
            self.entered.set()
            if not self.release.wait(8):
                raise RuntimeError("test did not release enum worker")
        return result


def test_latest_only_and_source_replacement_do_not_publish_stale_labels(app, recording, tmp_path):
    cfg = dict(recording, cache_dir=str(tmp_path / "old"))
    dbc = tmp_path / "new.dbc"
    dbc.write_text(Path(recording["dbc_by_channel"][1]).read_text().replace('"RealOne"', '"New<&>"'))
    new_cfg = dict(recording, dbc_by_channel={**recording["dbc_by_channel"], 1: str(dbc)},
                   cache_dir=str(tmp_path / "new"))
    old = _ObservedSession(core.open_plot_session(cfg))
    new = _ObservedSession(core.open_plot_session(new_cfg))
    try:
        with _workspace(app) as ws:
            _mount(ws, app, session=old, cfg=cfg)
            events = []
            ws.canvas.cursor_data_changed.connect(events.append)
            old.hold_next = True
            _hover(ws.canvas, .8)
            _until(app, old.entered.is_set)
            baseline = len(old.calls)
            for t in (.15, .4, 1.1, 1.25):
                _hover(ws.canvas, t)
                app.processEvents()
            assert len(old.calls) == baseline
            assert _rows(events[-1])[STANDARD]["hover_val"] is None
            old.release.set()
            _wait_row(app, events, "hover_enum", "RealOne")
            assert len(old.calls) == baseline + 1
            assert all(thread != get_ident() and PLAIN not in keys for keys, _times, thread in old.calls)
            old.entered.clear()
            old.release.clear()
            old.hold_next = True
            _hover(ws.canvas, .8)
            _until(app, old.entered.is_set)
            _mount(ws, app, session=new, cfg=new_cfg)
            start = len(events)
            _hover(ws.canvas, 1.25)
            app.processEvents()
            assert not new.calls
            old.release.set()
            _wait_row(app, events, "hover_enum", "New<&>")
            assert all(_rows(p).get(STANDARD, {}).get("hover_enum") in (None, "New<&>") for p in events[start:])
            assert "New&lt;&amp;&gt;" in _item(ws).toolTip()
            assert "New<&>" in _item(ws).data(plot_view._SEL_VAL_ROLE)
            ws.clear_session()
            assert not _rows(events[-1])
            assert all("New" not in item.toolTip() for item in ws.selected_panel._items_by_key.values())
    finally:
        old.release.set()
        old.close()
        new.close()


def test_native_batches_include_every_visible_enum_and_skip_plain(app, tmp_path):
    dbc, blf = tmp_path / "many.dbc", tmp_path / "many.blf"
    ids = list(range(1, 261))
    dbc.write_text('VERSION ""\n\n' + "".join(
        f'BO_ {i} M{i}: 8 Vector__XXX\n SG_ S : 0|8@1+ (1,0) [0|255] "" Vector__XXX\n\n'
        for i in ids) + "".join(f'VAL_ {i} S 0 "S{i}" ;\n' for i in ids[:-1]))
    write_blf(blf, [(t, 1, i, 0) for i in ids for t in (0, 1)])
    cfg = dict(blf_paths=[str(blf)], dbc_by_channel={1: str(dbc)}, selected={}, cache_dir=str(tmp_path / "cache"))
    session = _ObservedSession(core.open_plot_session(cfg))
    canvas = plot_view.PlotCanvas()
    try:
        info = session.info()
        keys = [row["key"] for row in info["signals"]]
        assert session.add_signals(keys)["pending"] == 0
        canvas.set_session(session, info, initial_keys=keys, max_initial=None, settings={"mode": "single_axis"})
        canvas.resize(1200, 550)
        canvas.show()
        canvas.reset_view()
        app.processEvents()
        events = []
        canvas.cursor_data_changed.connect(events.append)
        _hover(canvas, .2)
        last = _wait_row(app, events, "hover_enum", "S259", "ch1/M259/S")
        assert last["hover_val"] == 0
        assert len(_rows(events[-1])) == 260
        assert sorted(len(keys) for keys, times, thread in session.calls) == [3, 256]
        assert all(len(times) == 1 and thread != get_ident() for _keys, times, thread in session.calls)
        assert sum(row["hover_enum"] is not None for row in _rows(events[-1]).values()) == 259
        plain = "ch1/M260/S"
        assert _rows(events[-1])[plain]["hover_enum"] is None
        canvas.set_series_visible_bulk({key: key == plain for key in keys})
        _hover(canvas, .4)
        _wait_row(app, events, "hover_val", 0, plain)
        QTest.qWait(30)
        assert len(session.calls) == 2
    finally:
        canvas.close_session()
        canvas.close()


def test_enum_axis_tick_labels_only_for_single_enum_signal(app, recording, tmp_path, monkeypatch):
    from PySide6.QtGui import QImage, QPainter

    from gui import plot_enum

    cfg = dict(recording, cache_dir=str(tmp_path / "cache"))
    with _workspace(app) as ws:
        _mount(ws, app, session=core.open_plot_session(cfg), cfg=cfg)
        canvas = ws.canvas
        meta = canvas._signal_meta[STANDARD]
        assert plot_enum.enum_tick_values(meta, 9.5, 11.0) == pytest.approx([9.5, 10.0, 10.5, 11.0])
        assert plot_enum.enum_tick_values(meta, 0.0, 1.0) == []
        assert plot_enum.tick_decimals([9.5, 10.0, 10.5, 11.0]) == 1
        assert canvas._single_enum_meta([STANDARD]) is not None
        assert canvas._single_enum_meta([STANDARD, PLAIN]) is None
        assert canvas._single_enum_meta([PLAIN]) is None
        assert "Zero" in canvas._axis_tick_label(meta, 10.0, 1)
        assert "…" in canvas._axis_tick_label(meta, 10.0, 1, width=24.0)
        assert canvas._axis_tick_label(meta, 10.0, 1, width=8.0)
        seen = []
        original = canvas._draw_axes

        def capturing(painter, rect, axes, *, axis_keys=None):
            seen.append([list(keys) for keys in (axis_keys or [])])
            return original(painter, rect, axes, axis_keys=axis_keys)

        monkeypatch.setattr(canvas, "_draw_axes", capturing)
        for key in KEYS:
            canvas.set_key_visible(key, key == STANDARD)
        image = QImage(800, 600, QImage.Format.Format_ARGB32_Premultiplied)
        for mode in ("single_axis", "multi_axis", "lanes"):
            seen.clear()
            ws.apply_mode(mode)
            painter = QPainter(image)
            try:
                canvas._paint_overlay(painter)
            finally:
                painter.end()
            if mode in ("single_axis", "multi_axis"):
                assert seen and seen[-1] == [[STANDARD]], (mode, seen)
        # A second visible signal on the same axis withdraws the enum text (not a discrete enum axis).
        canvas.set_key_visible(PLAIN, True)
        seen.clear()
        ws.apply_mode("single_axis")
        painter = QPainter(image)
        try:
            canvas._paint_overlay(painter)
        finally:
            painter.end()
        assert all(len(keys) != 1 for keys in seen[-1]), seen
