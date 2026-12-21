"""Implementation of headless CLI subcommand: `slice` (Roadmap 4.4)."""
from __future__ import annotations

from typing import Any

from cli.schema import (
    DEFAULT_SLICE_POINTS,
    ERR_BAD_ARGS,
    MAX_SLICE_POINTS,
    CliError,
    clean_float,
    ok_payload,
    parse_enum_lookup,
)
from cli.session_core import open_native_session, parse_cli_sources, resolve_signal_key


def run_slice(
    *,
    blf_paths: list[str],
    dbc_specs: list[str],
    signals: list[str],
    start_s: float | None = None,
    end_s: float | None = None,
    max_points: int = DEFAULT_SLICE_POINTS,
    time_format: str = "relative_s",
) -> dict[str, Any]:
    """Return a bounded min/max envelope slice from Rust PlotSession.view_keys (never loses spikes)."""
    paths, dbc_map = parse_cli_sources(blf_paths, dbc_specs)
    sig_inputs = [s for s in (signals or []) if str(s or "").strip()]
    if not sig_inputs:
        raise CliError(ERR_BAD_ARGS, "At least one --signal is required for slice")
    cap = max(2, min(MAX_SLICE_POINTS, int(max_points or DEFAULT_SLICE_POINTS)))

    with open_native_session(paths, dbc_map, time_format=time_format) as (session, info):
        resolved = [resolve_signal_key(info, ref) for ref in sig_inputs]
        keys: list[str] = []
        meta_by_key: dict[str, dict[str, Any]] = {}
        for item in resolved:
            k = str(item["key"])
            if k not in meta_by_key:
                keys.append(k)
                meta_by_key[k] = item

        session.add_signals(keys)
        bounds = session.time_bounds()
        full_t0 = clean_float(bounds.get("t_min"))
        full_t1 = clean_float(bounds.get("t_max"))
        t0 = float(start_s) if start_s is not None else (full_t0 if full_t0 is not None else 0.0)
        t1 = float(end_s) if end_s is not None else (full_t1 if full_t1 is not None else t0)
        if t1 < t0:
            t0, t1 = t1, t0

        view = session.view_keys(t0, t1, cap, keys)
        raw_times = [clean_float(v, ndigits=6) for v in (view.get("t") or [])][:cap]
        n = len(raw_times)

        series_out: list[dict[str, Any]] = []
        for s in (view.get("series") or []):
            k = str(s.get("key") or "")
            meta = meta_by_key.get(k) or {}
            mins = [clean_float(v, ndigits=6) for v in (s.get("min") or [])[:n]]
            maxs = [clean_float(v, ndigits=6) for v in (s.get("max") or [])[:n]]
            means = [clean_float(v, ndigits=6) for v in (s.get("mean") or [])[:n]]
            entry: dict[str, Any] = {
                "key": k,
                "name": str(meta.get("signal") or k),
                "unit": str(meta.get("unit") or ""),
                "buckets": len(mins),
                "min": mins,
                "max": maxs,
                "mean": means,
            }
            enum_vals = meta.get("enum_values") if isinstance(meta.get("enum_values"), dict) else None
            if enum_vals:
                factor = meta.get("factor")
                offset = meta.get("offset")
                labels: list[str | None] = []
                for lo, hi in zip(mins, maxs):
                    # Never guess a label for mixed buckets (lo != hi)
                    if lo is not None and hi is not None and lo == hi:
                        labels.append(parse_enum_lookup(enum_vals, lo, factor=factor, offset=offset))
                    else:
                        labels.append(None)
                entry["enum_labels"] = labels
            series_out.append(entry)

        return ok_payload(
            "slice",
            {
                "window": {
                    "start": clean_float(t0, ndigits=6),
                    "end": clean_float(t1, ndigits=6),
                    "time_format": time_format,
                    "max_points": cap,
                    "returned_points": n,
                },
                "t": raw_times,
                "series": series_out,
            },
        )
