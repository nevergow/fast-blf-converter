"""Find an existing X-Y sample's time without decoding or copying its arrays."""
from bisect import bisect_left, bisect_right

try:
    from plot_format import _finite
except ImportError:
    from gui.plot_format import _finite


class XyTimeLookup:
    def __init__(self):
        self._rows = []

    def set_data(self, series):
        self._rows = []
        for row in series:
            xs, ys, ts = (row.get(key) or [] for key in ("x", "y", "t"))
            indices = sorted((i for i in range(min(len(xs), len(ys), len(ts)))
                              if _finite(xs[i]) and _finite(ys[i]) and _finite(ts[i])), key=xs.__getitem__)
            self._rows.append((xs, ys, ts, indices))

    def nearest(self, x: float, y: float, x_per_pixel: float, y_per_pixel: float, radius: float = 10.0):
        if x_per_pixel <= 0 or y_per_pixel <= 0:
            return None
        distance = radius * radius
        time = None
        for xs, ys, ts, indices in self._rows:
            start = bisect_left(indices, x - radius * x_per_pixel, key=xs.__getitem__)
            stop = bisect_right(indices, x + radius * x_per_pixel, key=xs.__getitem__)
            for slot in range(start, stop):
                index = indices[slot]
                dx = (xs[index] - x) / x_per_pixel
                dy = (ys[index] - y) / y_per_pixel
                candidate = dx * dx + dy * dy
                if candidate < distance:
                    distance, time = candidate, float(ts[index])
        return time
