"""Pixel-bounded waveform envelopes for native and cached preview data."""
from __future__ import annotations

import math

try:
    from plot_format import MAX_FETCH_WIDTH, _finite
    from plot_transport import PackedColumn
except ImportError:
    from gui.plot_format import MAX_FETCH_WIDTH, _finite
    from gui.plot_transport import PackedColumn


def pixel_budget(width: float, device_pixel_ratio: float = 1.0) -> int:
    """At most one time bucket per physical waveform pixel."""
    return max(1, min(MAX_FETCH_WIDTH, math.floor(width * device_pixel_ratio)))


def envelope_points(times, mins, maxs, means, t0: float, t1: float, pixels: int):
    """Merge cached samples sharing a pixel while retaining both extrema.

    Native views already have a pixel-aligned grid. Static previews and cached
    views used after a layout/size change can be denser. Keep the nearest sample
    on either side for line/step boundary clipping; those are not visible bins.
    The optional mean stroke is derived from source bucket means, and the
    original cache remains available for readouts and exports.
    """
    span = max(1e-12, t1 - t0)
    points = []
    before = None
    bucket = -1
    current = None
    count = 0
    total = 0.0
    packed = all(isinstance(column, (PackedColumn, memoryview)) for column in (times, mins, maxs, means))
    finite = math.isfinite if packed else _finite
    for t, vmin, vmax, vmean in zip(times, mins, maxs, means):
        if not (finite(t) and finite(vmin) and finite(vmax)):
            continue
        t, low, high = float(t), float(vmin), float(vmax)
        mean = float(vmean) if finite(vmean) else (low + high) * 0.5
        point = (t, low, high, mean)
        if t < t0:
            before = point
            continue
        if t > t1:
            if current is not None:
                points.append(current)
                current = None
            points.append(point)
            break
        index = min(pixels - 1, int((t - t0) / span * pixels))
        if index != bucket:
            if current is not None:
                points.append(current)
            bucket = index
            current = point
            count = 1
            total = mean
        else:
            count += 1
            total += mean
            center = t0 + (bucket + 0.5) * span / pixels
            current = (center, min(current[1], low), max(current[2], high), total / count)
    if current is not None:
        points.append(current)
    if before is not None:
        points.insert(0, before)
    return points
