"""v2.0 `export` primitive implementation (Roadmap N6).

Supports five delivery formats per docs/AI_INTERFACE_SPEC.md Section 9:
- `summary`: inline compact summary rows (min/max/mean or pipeline `summary_from`)
- `envelope`: inline min/max/mean envelope buckets (default 80, max 200, preserves spikes)
- `parquet` / `csv`: exact raw & derived subsets via Rust Polars (`PlotSession.v2_export_table`)
- `html`: self-contained offline interactive HTML report (`gui/report_html.py`)
Zero Qt imports.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_EXPORT_ERROR, CliError, clean_float
from cli.v2_aggregate import run_v2_aggregate
from cli.v2_context import ResolvedContext
from cli.v2_derive import replay_derived_into_session
from cli.v2_schema import (
    MAX_EXPLICIT_SIGNALS,
    enforce_response_budget,
    map_core_error,
    v2_ok_payload,
)
from cli.v2_session import (
    compute_effective_window_rel,
    open_v2_session,
    resolve_v2_signal_key,
)
from gui import report_html

_ALLOWED_EXPORT_PARAMS = {
    "format",
    "signals",
    "max_points",
    "output",
    "max_rows",
    "resample_hz",
    "split_by_message",
    "title",
    "conclusion",
    "annotations",
}
_VALID_FORMATS = ("summary", "envelope", "parquet", "csv", "html")
_FILE_FORMATS = ("parquet", "csv", "html")


def _validate_export_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "export params must be an object")
    extra = set(params.keys()) - _ALLOWED_EXPORT_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected export params: {sorted(extra)}")

    fmt = params.get("format")
    if fmt not in _VALID_FORMATS:
        raise CliError(ERR_BAD_ARGS, f"export.format must be one of {_VALID_FORMATS}")

    sigs = params.get("signals")
    if not isinstance(sigs, list) or not (1 <= len(sigs) <= MAX_EXPLICIT_SIGNALS):
        raise CliError(ERR_BAD_ARGS, f"export.signals must contain 1..{MAX_EXPLICIT_SIGNALS} signals")
    seen: set[str] = set()
    clean_sigs: list[str] = []
    for s in sigs:
        if not isinstance(s, str) or not (1 <= len(s) <= 512):
            raise CliError(ERR_BAD_ARGS, "Each signal must be a non-empty string")
        if s in seen:
            raise CliError(ERR_BAD_ARGS, f"Duplicate signal in export.signals: {s!r}")
        seen.add(s)
        clean_sigs.append(s)

    output = params.get("output")
    if fmt in _FILE_FORMATS:
        if not isinstance(output, str) or not output.strip() or len(output) > 4096:
            raise CliError(ERR_BAD_ARGS, f"export format {fmt!r} requires non-empty 'output' path")
    else:
        if output is not None:
            raise CliError(ERR_BAD_ARGS, f"export format {fmt!r} does not accept 'output'")

    max_points = params.get("max_points", 80)
    if isinstance(max_points, bool) or not isinstance(max_points, int) or not (1 <= max_points <= 200):
        raise CliError(ERR_BAD_ARGS, "export.max_points must be integer 1..200")

    max_rows = params.get("max_rows", 1_000_000)
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not (1 <= max_rows <= 20_000_000):
        raise CliError(ERR_BAD_ARGS, "export.max_rows must be integer 1..20000000")

    resample_hz = params.get("resample_hz")
    if resample_hz is not None:
        if isinstance(resample_hz, bool) or not isinstance(resample_hz, (int, float)) or not (0.0 < float(resample_hz) <= 10000.0):
            raise CliError(ERR_BAD_ARGS, "export.resample_hz must be in (0, 10000]")
        resample_hz = float(resample_hz)

    split_by_message = params.get("split_by_message", True)
    if not isinstance(split_by_message, bool):
        raise CliError(ERR_BAD_ARGS, "export.split_by_message must be boolean")

    title = params.get("title")
    if title is not None and (not isinstance(title, str) or not (1 <= len(title) <= 256)):
        raise CliError(ERR_BAD_ARGS, "export.title must be string (1..256 chars)")

    conclusion = params.get("conclusion")
    if conclusion is not None and (not isinstance(conclusion, str) or len(conclusion) > 4096):
        raise CliError(ERR_BAD_ARGS, "export.conclusion must be string (<= 4096 chars)")

    raw_anns = params.get("annotations") or []
    if not isinstance(raw_anns, list) or len(raw_anns) > 100:
        raise CliError(ERR_BAD_ARGS, "export.annotations must be array of <= 100 items")
    anns: list[dict[str, Any]] = []
    for a in raw_anns:
        if not isinstance(a, dict) or not isinstance(a.get("label"), str):
            raise CliError(ERR_BAD_ARGS, "Invalid annotation object")
        anns.append({
            "start": float(a["start"]),
            "end": float(a["end"]),
            "label": str(a["label"])[:128],
            "note": str(a.get("note") or "")[:512],
        })

    return {
        "format": fmt,
        "signals": clean_sigs,
        "max_points": max_points,
        "output": output,
        "max_rows": max_rows,
        "resample_hz": resample_hz,
        "split_by_message": split_by_message,
        "title": title,
        "conclusion": conclusion,
        "annotations": anns,
    }


def run_v2_export(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
    summary_override_rows: list[dict[str, Any]] | None = None,
    annotations_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute v2.0 `export` across summary/envelope/parquet/csv/html formats."""
    cfg = _validate_export_params(params)
    fmt = cfg["format"]

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> dict[str, Any]:
        catalog, alias_map = replay_derived_into_session(session, info, resolved, origin)
        resolved_sigs = [resolve_v2_signal_key(catalog, s, alias_map=alias_map) for s in cfg["signals"]]
        resolved_keys = [str(s["key"]) for s in resolved_sigs]
        unit_by_key = {str(s["key"]): str(s.get("unit") or "") for s in resolved_sigs}
        name_by_key = {str(s["key"]): str(s.get("signal") or s.get("name") or s["key"]) for s in resolved_sigs}

        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        info_t0 = clean_float(info.get("t_min")) or 0.0
        info_t1 = clean_float(info.get("t_max")) or info_t0
        eff_t0 = info_t0 if win_lo is None else win_lo
        eff_t1 = info_t1 if win_hi is None else win_hi
        if resolved.segments:
            eff_t0 = max(eff_t0, min(float(s["start"]) for s in resolved.segments))
            eff_t1 = min(eff_t1, max(float(s["end"]) for s in resolved.segments))
        if eff_t1 < eff_t0:
            eff_t1 = eff_t0

        # ---- 1. summary ----
        if fmt == "summary":
            if summary_override_rows is not None:
                rows = list(summary_override_rows)[:32]
            else:
                agg = run_v2_aggregate(
                    resolved,
                    {
                        "signals": resolved_keys,
                        "metrics": [
                            {"id": "min", "op": "min"},
                            {"id": "max", "op": "max"},
                            {"id": "mean", "op": "mean"},
                        ],
                        "limit": min(200, max(len(resolved_keys), 1)),
                    },
                    session_tuple=(session, info, origin),
                )
                rows = list((agg.get("data") or {}).get("rows") or [])[:32]
            payload = v2_ok_payload(
                "export",
                origin,
                {"format": "summary", "rows": rows},
                total_matched=len(rows),
                returned=len(rows),
                truncated=False,
            )
            return enforce_response_budget(payload, items_path=("data", "rows"))

        # ---- 2. envelope ----
        if fmt == "envelope":
            max_pts = int(cfg["max_points"])
            orig_keys = [k for k in resolved_keys if not k.startswith("calc/")]
            try:
                if orig_keys:
                    session.add_signals(orig_keys)
                view = session.view_keys(float(eff_t0), float(eff_t1), max_pts, resolved_keys)
                wstats = session.window_stats(resolved_keys, float(eff_t0), float(eff_t1))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="general") from exc

            count_by_key = {str(r.get("key") or ""): int(r.get("count") or 0) for r in (wstats or [])}
            shared_t = list(view.get("t") or [])
            series_by_key = {str(it.get("key") or ""): it for it in (view.get("series") or [])}
            series_out: list[dict[str, Any]] = []
            for key in resolved_keys:
                item = series_by_key.get(key) or {}
                ts = list(item.get("t") or shared_t)
                mins = list(item.get("min") or [])
                maxs = list(item.get("max") or [])
                means = list(item.get("mean") or [])
                buckets_out: list[dict[str, float]] = []
                for t_v, mn_v, mx_v, mu_v in zip(ts, mins, maxs, means):
                    if (
                        t_v is None
                        or mn_v is None
                        or mx_v is None
                        or not (math.isfinite(t_v) and math.isfinite(mn_v) and math.isfinite(mx_v))
                    ):
                        continue
                    mean_f = float(mu_v) if (mu_v is not None and math.isfinite(mu_v)) else 0.5 * (float(mn_v) + float(mx_v))
                    buckets_out.append({
                        "t": clean_float(t_v, ndigits=6) or 0.0,
                        "min": clean_float(mn_v, ndigits=6) or 0.0,
                        "max": clean_float(mx_v, ndigits=6) or 0.0,
                        "mean": clean_float(mean_f, ndigits=6) or 0.0,
                    })
                series_out.append({
                    "key": key,
                    "unit": unit_by_key[key],
                    "count": max(0, count_by_key.get(key, len(buckets_out))),
                    "buckets": buckets_out[:max_pts],
                })
            payload = v2_ok_payload(
                "export",
                origin,
                {
                    "format": "envelope",
                    "series": series_out,
                    "max_points": max_pts,
                    "start": clean_float(eff_t0, ndigits=6) or 0.0,
                    "end": clean_float(eff_t1, ndigits=6) or 0.0,
                },
                total_matched=len(series_out),
                returned=len(series_out),
                truncated=False,
            )
            return enforce_response_budget(payload, items_path=("data", "series"))

        # ---- 3. parquet / csv ----
        if fmt in ("parquet", "csv"):
            spec: dict[str, Any] = {
                "format": fmt,
                "signals": resolved_keys,
                "output": str(Path(cfg["output"]).expanduser()),
                "max_rows": int(cfg["max_rows"]),
                "split_by_message": bool(cfg["split_by_message"]),
            }
            if cfg["resample_hz"] is not None:
                spec["resample_hz"] = float(cfg["resample_hz"])
            if win_lo is not None:
                spec["window_start_rel"] = float(win_lo)
            if win_hi is not None:
                spec["window_end_rel"] = float(win_hi)
            if resolved.segments is not None:
                spec["parent_segments_rel"] = list(resolved.segments)
            try:
                res = session.v2_export_table(json.dumps(spec, separators=(",", ":")))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="general") from exc
            artifacts = list(res.get("artifacts") or [])
            payload = v2_ok_payload(
                "export",
                origin,
                {
                    "format": fmt,
                    "artifacts": artifacts,
                    "total_rows": max(0, int(res.get("total_rows") or 0)),
                    "total_bytes": max(0, int(res.get("total_bytes") or 0)),
                },
                total_matched=len(artifacts),
                returned=len(artifacts),
                truncated=False,
            )
            return enforce_response_budget(payload, items_path=None)

        # ---- 4. html ----
        out_path = Path(cfg["output"]).expanduser()
        if out_path.is_dir() or out_path.suffix.lower() != ".html":
            out_path.mkdir(parents=True, exist_ok=True)
            html_target = out_path / "report.html"
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            html_target = out_path

        orig_keys = [k for k in resolved_keys if not k.startswith("calc/")]
        try:
            if orig_keys:
                session.add_signals(orig_keys)
            view = session.view_keys(float(eff_t0), float(eff_t1), 1200, resolved_keys)
        except Exception as exc:  # noqa: BLE001
            raise map_core_error(exc, stage="general") from exc

        shared_t = list(view.get("t") or [])
        series_by_key = {str(it.get("key") or ""): it for it in (view.get("series") or [])}
        plot_series: list[dict[str, Any]] = []
        total_pts = 0
        for key in resolved_keys:
            item = series_by_key.get(key) or {}
            ts = list(item.get("t") or shared_t)
            mins = list(item.get("min") or [])
            maxs = list(item.get("max") or [])
            means = list(item.get("mean") or [])
            stats = dict(item.get("stats") or {})
            total_pts += len(ts)
            plot_series.append({
                "key": key,
                "name": name_by_key[key],
                "unit": unit_by_key[key],
                "t": ts,
                "min": mins,
                "max": maxs,
                "mean": means,
                "count": int(stats.get("count") or len(ts)),
                "vmin": stats.get("vmin"),
                "vmax": stats.get("vmax"),
            })

        plot_data = {
            "t_min": eff_t0,
            "t_max": eff_t1,
            "time_format": "relative_s",
            "series": plot_series,
        }
        anns = list(annotations_override) if annotations_override is not None else list(cfg["annotations"])
        meta = {
            "files": [{"path": p} for p in resolved.blf_paths],
            "dbc_by_channel": {str(k): v for k, v in resolved.dbc_by_channel.items()},
            "title": cfg["title"] or "Fast BLF Analysis Report",
            "conclusion": cfg["conclusion"] or "",
            "annotations": anns,
        }
        try:
            rep = report_html.generate_report(plot_data, meta, str(html_target))
        except Exception as exc:  # noqa: BLE001
            raise CliError(ERR_EXPORT_ERROR, f"HTML report generation failed: {exc}") from exc

        if isinstance(rep, dict):
            if rep.get("ok") is False:
                raise CliError(ERR_EXPORT_ERROR, f"HTML report generation failed: {rep.get('error')}")
            written = Path(str(rep.get("path") or html_target)).resolve()
            size_bytes = int(rep.get("bytes") or (written.stat().st_size if written.is_file() else 0))
        else:
            written = Path(str(rep or html_target)).resolve()
            size_bytes = written.stat().st_size if written.is_file() else 0
        art = {
            "path": str(written),
            "media_type": "text/html",
            "bytes": int(size_bytes),
        }
        payload = v2_ok_payload(
            "export",
            origin,
            {
                "format": "html",
                "artifacts": [art],
                "total_rows": total_pts,
                "total_bytes": int(size_bytes),
            },
            total_matched=1,
            returned=1,
            truncated=False,
        )
        return enforce_response_budget(payload, items_path=None)

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["run_v2_export"]
