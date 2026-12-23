"""Enum metadata, aggregate readouts and shared readout presentation."""
import bisect
from dataclasses import dataclass
from html import escape
import math

try:
    import i18n
    from plot_format import _finite, _fmt_legend_val, _fmt_readout, _lookup_enum_label, _series_key
except ImportError:
    from gui import i18n
    from gui.plot_format import _finite, _fmt_legend_val, _fmt_readout, _lookup_enum_label, _series_key


def has_enum(meta):
    return bool(meta and meta.get("enum_values"))


def series_metadata(key, item):
    fields = ("channel", "message", "signal", "unit")
    optional = ("frame_id", "enum_values", "factor", "offset")
    return {"key": key, "cached": True, **{k: item.get(k) for k in fields},
            **{k: item[k] for k in optional if k in item}}


@dataclass(frozen=True)
class Reading:
    value: float | None = None
    label: str | None = None
    mixed: bool = False

    def legend(self, decimals=None, *, unit="", limit=0):
        text = _fmt_legend_val(self.value, decimals=decimals, enum_label=self.label, max_enum_chars=limit)
        if self.value is None and self.label:
            return self.label
        return f"{text} {unit}" if unit and self.value is not None else text

    def canvas(self, lo, hi, *, decimals=None, unit=""):
        if self.value is None:
            return self.label or "—"
        text = _fmt_readout(self.value, lo, hi, decimals=decimals)
        if unit:
            text = f"{text} {unit}"
        return with_label(text, self.label)


EMPTY = Reading()


def with_label(number, label):
    return f"{number} ({label})" if label else number


def enum_tick_values(meta, lo, hi):
    """返回物理值落在 [lo, hi] 内的 VAL_ 枚举取值（升序、去重）。"""
    if not has_enum(meta):
        return []
    try:
        factor = float(meta.get("factor", 1.0) if meta.get("factor") is not None else 1.0)
        offset = float(meta.get("offset", 0.0) if meta.get("offset") is not None else 0.0)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(factor) or factor == 0.0 or not math.isfinite(offset):
        return []
    values = []
    for raw in (meta.get("enum_values") or {}):
        try:
            raw_i = int(str(raw))
        except (TypeError, ValueError):
            continue
        value = raw_i * factor + offset
        if math.isfinite(value) and lo - 1e-9 <= value <= hi + 1e-9 and value not in values:
            values.append(float(value))
    return sorted(values)


def tick_decimals(values):
    """为枚举刻度值选择足够但不冗余的小数位数。"""
    for digits in (0, 1, 2, 3):
        if all(abs(v - round(v, digits)) < 1e-6 for v in values):
            return digits
    return 3


def real_reading(value, meta):
    return Reading(float(value), _lookup_enum_label(value, meta)) if _finite(value) else EMPTY


class AggregateEnumBuckets:
    """Read a single supplied bucket, never interpolate or fill a gap.

    Static previews expose a fixed grid and its count. Progressive previews
    expose only representative times, not bucket extents: only a direct hit
    on the displayed sample (within half a pixel) is defensible there.
    """

    def __init__(self):
        self._source = None
        self._rows = {}
        self._grid = None

    def set_data(self, data):
        if data is self._source:
            return
        self._source = data
        data = data or {}
        count = data.get("buckets")
        self._grid = None
        if isinstance(count, int) and count > 0 and _finite(data.get("t_min")) and _finite(data.get("t_max")):
            start, end = float(data["t_min"]), float(data["t_max"])
            self._grid = (start, end, count)
        self._rows = {_series_key(row): row for row in (data.get("series") or ()) if has_enum(row)}

    def reading(self, key, t, meta, tolerance):
        row = self._rows.get(key)
        if row is None or not _finite(t):
            return EMPTY
        times = row.get("t") or ()
        if not times:
            return EMPTY
        target = t
        if self._grid is not None:
            start, end, count = self._grid
            if not start <= t <= end:
                return EMPTY
            if end > start:
                width = (end - start) / count
                index = min(count - 1, int((t - start) / (end - start) * count))
                target = start + (index + 0.5) * width
                tolerance = max(math.ulp(target) * 2, width * 1e-9)
            else:
                tolerance = math.ulp(t) * 2
        pos = bisect.bisect_left(times, target)
        candidates = range(max(0, pos - 1), min(len(times), pos + 1))
        i = min(candidates, key=lambda j: abs(times[j] - target))
        if abs(times[i] - target) > tolerance:
            return EMPTY
        # Coincident progressive buckets cannot pick an arbitrary neighbor.
        if ((i > 0 and times[i - 1] == times[i]) or
                (i + 1 < len(times) and times[i + 1] == times[i])):
            return EMPTY
        low, high, mean = (_entry(row.get(field), i) for field in ("min", "max", "mean"))
        if low is None or high is None:
            return EMPTY
        if low != high:
            return Reading(mean, i18n.tr("混合状态"), mixed=True)
        return real_reading(low, meta)


def _entry(values, i):
    return float(values[i]) if values is not None and i < len(values) and _finite(values[i]) else None


def difference(a, b):
    if a.value is not None and b.value is not None and not (a.mixed or b.mixed):
        return float(b.value - a.value)
    return None


def lane_values(read, a, b, c, hover, *, lo, hi, decimals, unit, primary, success, warning):
    if a is None and b is None:
        sample = read(c if c is not None else hover)
        if sample.value is None and not sample.label:
            return []
        prefix = "C " if c is not None else ""
        return [(prefix + sample.canvas(lo, hi, decimals=decimals, unit=unit), primary)]
    left, right = read(a), read(b)
    values = [(f"{tag} {sample.canvas(lo, hi, decimals=decimals, unit=unit)}", primary)
              for tag, sample in (("A", left), ("B", right)) if sample.value is not None or sample.label]
    delta = difference(left, right)
    if delta is not None:
        number = _fmt_readout(delta, lo, hi, decimals=decimals)
        values.append((f"Δ {'+' if delta > 0 else ''}{number}", success if delta >= 0 else warning))
    return values


def payload_values(hover, c, a, b, *, enumerated):
    return {"hover_val": hover.value, "val_c": c.value, "val_a": a.value, "val_b": b.value,
            "delta": difference(a, b), "has_enum": enumerated,
            "hover_enum": hover.label, "enum_c": c.label, "enum_a": a.label, "enum_b": b.label}


def payload_reading(row, tag):
    if tag == "hover":
        return Reading(row.get("hover_val"), row.get("hover_enum"))
    return Reading(row.get(f"val_{tag}"), row.get(f"enum_{tag}"))


def cursor_parts(row, tags, *, unit="", limit=0, compact=False):
    dec = row.get("decimals")
    parts = [f"{tag.upper()} {payload_reading(row, tag).legend(dec, unit=unit, limit=limit)}" for tag in tags]
    delta = row.get("delta")
    if "a" in tags and "b" in tags and delta is not None:
        text = _fmt_legend_val(delta, signed=True, decimals=dec)
        part = f"ΔY {text} {unit}".rstrip()
        if compact:
            # The selected-list delegate elides from the left. Leave a known
            # endpoint state at the visible end rather than only the delta.
            parts.insert(0, part)
        else:
            parts.append(part)
    if compact:
        parts.sort(key=lambda text: text[:1] in "CAB" and bool(payload_reading(row, text[0].lower()).label))
    return parts


def active_tags(payload):
    return tuple(tag for tag, enabled in (("c", "single_enabled"), ("a", "ab_enabled"), ("b", "ab_enabled"))
                 if payload.get(enabled) and payload.get(f"cursor_{tag}") is not None)


def chip_readouts(payload):
    tags = active_tags(payload)
    values = {}
    for row in payload.get("rows") or ():
        key = row.get("key")
        if not key:
            continue
        dec = row.get("decimals")
        if row.get("has_enum"):
            unit = row.get("unit") or ""
            hover = payload_reading(row, "hover")
            if tags:
                values[key] = " · ".join(cursor_parts(row, tags, unit=unit, limit=16))
            elif hover.value is not None or hover.label:
                values[key] = hover.legend(dec, unit=unit, limit=16)
        elif payload.get("ab_enabled") and _finite(row.get("delta")):
            values[key] = f"Δ {_fmt_legend_val(row['delta'], signed=True, decimals=dec)}"
        elif payload.get("single_enabled") and _finite(row.get("val_c")):
            values[key] = _fmt_legend_val(row["val_c"], decimals=dec)
        elif _finite(row.get("hover_val")):
            values[key] = _fmt_legend_val(row["hover_val"], decimals=dec)
    return values


def float_cursor_values(payload, selected_key=None):
    tags = active_tags(payload)
    rows = [row for row in payload.get("rows") or () if row.get("has_enum")]
    if not (tags and rows):
        return "", ""
    lines = [f"{row['name']}: " + " · ".join(cursor_parts(row, tags, unit=row.get("unit") or "")) for row in rows]
    i = next((i for i, row in enumerate(rows) if row["key"] == selected_key), 0)
    row = rows[i]
    short = f"{row['name']}: " + " · ".join(cursor_parts(row, tags, unit=row.get("unit") or "", limit=12))
    return short, tooltip_text("\n".join(lines))


def tooltip_text(text):
    """Qt tooltips autodetect rich text; explicitly escape all DBC content."""
    return '<div style="white-space:pre-wrap">' + escape(text) + '</div>' if text else ""
