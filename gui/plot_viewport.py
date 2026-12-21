"""Waveform query scope for a scrolling canvas, plus bounded offscreen readouts.

The canvas supplies public Qt geometry, active keys and the current display
range. No session activation, pyramid ownership or widget state is changed here.
"""
from __future__ import annotations

from math import floor

from PySide6.QtCore import QPoint, QRect, QRectF

try:
    from plot_format import SeriesCache
    from plot_transport import query_view
except ImportError:
    from gui.plot_format import SeriesCache
    from gui.plot_transport import query_view


def viewport_rect(canvas, scroll) -> QRectF:
    if scroll is None:
        return QRectF(canvas.rect())
    viewport = scroll.viewport()
    origin = canvas.mapFrom(viewport, QPoint())
    return QRectF(QRect(origin, viewport.size())).intersected(QRectF(canvas.rect()))


def lane_keys(groups, clip: QRectF) -> list[str]:
    """Retain all members of an intersecting lane or common-unit group."""
    return [key for keys, rect in groups
            if rect.bottom() >= clip.top() - 2 and rect.top() <= clip.bottom() + 2
            for key in keys]


def point_sampler(session, bounds, width, line_styles, sample_at_time):
    """Only query a few display buckets around each requested offscreen readout.

    Use the same bucket width and drawing sampler as the current waveform.
    This is a point readout request, never an offscreen waveform fetch.
    """
    t0, t1 = bounds
    bucket = (t1 - t0) / width
    if bucket <= 0:
        return None

    def sample(keys, times):
        rows = {key: [] for key in keys}
        for time in times:
            index = max(0, min(width - 1, floor((time - t0) / bucket)))
            start, stop = max(0, index - 4), min(width, index + 5)
            result = query_view(session, t0 + start * bucket, t0 + stop * bucket,
                                stop - start, keys)
            axis = result.get("t", [])
            series = {item["key"]: item for item in result.get("series", [])}
            for key in keys:
                item = series.get(key)
                cache = None if item is None else SeriesCache(
                    key, axis, item["min"], item["max"], item["mean"],
                    left_anchor=item.get("left"), right_anchor=item.get("right"),
                )
                rows[key].append(sample_at_time(cache, time, line_style=line_styles.get(key, "line")))
        return rows

    return sample
