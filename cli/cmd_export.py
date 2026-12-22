"""Implementation of headless CLI subcommand: `export-report` (Roadmap 4.5)."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import fast_blf_core as core

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_EXPORT_ERROR,
    CliError,
    clean_float,
    dumps_compact,
    loads_bounded,
    ok_payload,
)
from cli.session_core import open_native_session, parse_cli_sources, resolve_signal_key
from gui import report_html


def parse_annotations(
    annotation_specs: list[str] | None = None,
    annotations_json: str | None = None,
) -> list[dict[str, Any]]:
    """Parse event annotations from repeatable strings or a JSON string/file."""
    out: list[dict[str, Any]] = []
    if annotations_json and str(annotations_json).strip():
        raw_txt = str(annotations_json).strip()
        p = Path(raw_txt)
        if p.is_file():
            raw_txt = p.read_text(encoding="utf-8")
        try:
            parsed = loads_bounded(raw_txt)
        except CliError as exc:
            raise CliError(exc.code, f"Invalid --annotations-json: {exc.message}", details=exc.details) from exc
        if isinstance(parsed, dict) and isinstance(parsed.get("events"), list):
            parsed = parsed["events"]
        if not isinstance(parsed, list):
            raise CliError(ERR_BAD_ARGS, "--annotations-json must be a JSON array (or find-events output)")
        for item in parsed:
            if isinstance(item, dict):
                out.append({
                    "start": clean_float(item.get("start"), ndigits=6),
                    "end": clean_float(item.get("end"), ndigits=6),
                    "label": str(item.get("label") or item.get("peak_label") or item.get("to_label") or "Event"),
                    "peak": clean_float(item.get("peak"), ndigits=6),
                    "note": str(item.get("note") or ""),
                })

    for raw in annotation_specs or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.startswith("{"):
            try:
                item = loads_bounded(text)
                if isinstance(item, dict):
                    out.append({
                        "start": clean_float(item.get("start"), ndigits=6),
                        "end": clean_float(item.get("end"), ndigits=6),
                        "label": str(item.get("label") or "Event"),
                        "peak": clean_float(item.get("peak"), ndigits=6),
                        "note": str(item.get("note") or ""),
                    })
                    continue
            except CliError as exc:
                raise CliError(exc.code, f"Invalid JSON --annotation: {exc.message}", details=exc.details) from exc
        parts = text.split(":", 3)
        if len(parts) < 2:
            raise CliError(
                ERR_BAD_ARGS,
                f"Invalid --annotation {text!r}; expected JSON or 'start:end:label[:note]'",
            )
        try:
            start_v = float(parts[0])
            end_v = float(parts[1]) if parts[1].strip() else start_v
        except ValueError as exc:
            raise CliError(ERR_BAD_ARGS, f"Invalid numeric timestamp in --annotation {text!r}") from exc
        label = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else "Event"
        note = parts[3].strip() if len(parts) >= 4 else ""
        out.append({"start": start_v, "end": end_v, "label": label, "peak": None, "note": note})
    return out


def _build_selected_map(info: dict[str, Any], signals: list[str] | None) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    if not signals:
        return {}, [str(s["key"]) for s in (info.get("signals") or []) if s.get("key")]
    selected: dict[str, dict[str, list[str]]] = {}
    keys: list[str] = []
    for ref in signals:
        meta = resolve_signal_key(info, ref)
        ch = str(int(meta.get("channel") or 1))
        msg = str(meta.get("message") or "")
        sig = str(meta.get("signal") or "")
        selected.setdefault(ch, {}).setdefault(msg, [])
        if sig not in selected[ch][msg]:
            selected[ch][msg].append(sig)
        k = str(meta["key"])
        if k not in keys:
            keys.append(k)
    return selected, keys


def run_export_report(
    *,
    blf_paths: list[str],
    dbc_specs: list[str],
    output: str,
    fmt: str = "html",
    signals: list[str] | None = None,
    title: str | None = None,
    conclusion: str | None = None,
    annotations: list[dict[str, Any]] | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    time_format: str = "relative_s",
    buckets: int = 1200,
    resample_hz: float | None = None,
    split_by_message: bool = True,
    decode_enum_text: bool = True,
) -> dict[str, Any]:
    """Export an offline interactive HTML report or Parquet/CSV dataset with AI title/conclusion/annotations."""
    paths, dbc_map = parse_cli_sources(blf_paths, dbc_specs)
    fmt_clean = str(fmt or "html").strip().lower()
    if fmt_clean not in ("html", "csv", "parquet"):
        raise CliError(ERR_BAD_ARGS, f"Unsupported export format {fmt!r}; choose html, csv, or parquet")
    if not output or not str(output).strip():
        raise CliError(ERR_BAD_ARGS, "--output path is required")

    ann_list = list(annotations or [])
    out_path = Path(output).expanduser().resolve()

    # Resolve signal selection cleanly against session metadata
    selected_map: dict[str, dict[str, list[str]]] = {}
    if signals:
        with open_native_session(paths, dbc_map, time_format=time_format) as (_session, info):
            selected_map, _keys = _build_selected_map(info, signals)

    if fmt_clean == "html":
        if out_path.suffix.lower() != ".html":
            out_path = out_path / "report.html" if out_path.is_dir() else out_path.with_suffix(".html")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cfg: dict[str, Any] = {
            "blf_paths": paths,
            "dbc_by_channel": {int(k): str(v) for k, v in dbc_map.items()},
            "selected": selected_map,
            "time_format": time_format,
            "buckets": max(100, min(4000, int(buckets or 1200))),
        }
        if start_s is not None:
            cfg["time_start_s"] = float(start_s)
        if end_s is not None:
            cfg["time_end_s"] = float(end_s)

        plot_data = core.series_for_plot(cfg)
        if not plot_data.get("ok"):
            raise CliError(
                ERR_EXPORT_ERROR,
                f"Failed to prepare report data: {plot_data.get('errors') or plot_data.get('dbc_errors')}",
            )
        file_entries = []
        for p_str in paths:
            p_obj = Path(p_str)
            file_entries.append({
                "path": p_str,
                "size": p_obj.stat().st_size if p_obj.is_file() else None,
                "ok": p_obj.is_file(),
            })
        channel_summary = {
            str(k): {"dbc": str(v)}
            for k, v in dbc_map.items()
        }
        meta = {
            "title": str(title or "Fast BLF Converter · AI Analysis Report"),
            "conclusion": str(conclusion or ""),
            "annotations": ann_list,
            "files": file_entries,
            "dbc_by_channel": dbc_map,
            "channel_summary": channel_summary,
            "time_format": time_format,
            "version": core.version(),
        }
        res = report_html.generate_report(plot_data, meta, out_path)
        if not res.get("ok"):
            raise CliError(ERR_EXPORT_ERROR, str(res.get("error") or "HTML report generation failed"))
        return ok_payload(
            "export-report",
            {
                "format": "html",
                "output_path": str(out_path),
                "bytes": int(res.get("bytes") or 0),
                "buckets": int(res.get("buckets") or 0),
                "shrunk": bool(res.get("shrunk")),
                "signal_count": len(plot_data.get("series") or []),
                "title": meta["title"],
                "has_conclusion": bool(meta["conclusion"]),
                "annotations_count": len(ann_list),
            },
        )

    # CSV or Parquet via native Rust core.convert()
    out_dir = out_path if out_path.suffix == "" else out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fblf_cli_exp_") as tmp_dir:
        conv_cfg: dict[str, Any] = {
            "blf_paths": paths,
            "dbc_by_channel": {int(k): str(v) for k, v in dbc_map.items()},
            "selected": selected_map,
            "split_by_message": bool(split_by_message),
            "resample_hz": float(resample_hz) if resample_hz is not None else None,
            "export_format": fmt_clean,
            "time_format": time_format,
            "decode_enum_text": bool(decode_enum_text),
            "out_dir": str(out_dir),
            "temp_dir": str(tmp_dir),
        }
        if start_s is not None:
            conv_cfg["time_start_s"] = float(start_s)
        if end_s is not None:
            conv_cfg["time_end_s"] = float(end_s)
        res = core.convert(conv_cfg, None)
        if not res.get("ok"):
            raise CliError(
                ERR_EXPORT_ERROR,
                f"Native export failed: {res.get('errors') or res.get('dbc_errors')}",
            )
        tables = [
            {
                "path": str(t.get("path") or ""),
                "rows": int(t.get("rows") or 0),
                "bytes": Path(str(t.get("path"))).stat().st_size if t.get("path") and Path(str(t.get("path"))).is_file() else 0,
            }
            for t in (res.get("tables") or [])
        ]

    summary_path: str | None = None
    if title or conclusion or ann_list:
        sp = out_dir / "report_summary.json"
        sp.write_text(
            dumps_compact(
                {
                    "title": str(title or ""),
                    "conclusion": str(conclusion or ""),
                    "annotations": ann_list,
                    "format": fmt_clean,
                    "tables": tables,
                },
                pretty=True,
            ),
            encoding="utf-8",
        )
        summary_path = str(sp)

    data: dict[str, Any] = {
        "format": fmt_clean,
        "output_dir": str(out_dir),
        "tables": tables,
        "annotations_count": len(ann_list),
    }
    if summary_path:
        data["summary_path"] = summary_path
    return ok_payload("export-report", data)
