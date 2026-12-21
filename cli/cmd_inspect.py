"""Implementation of headless CLI subcommand: `inspect` (Roadmap 4.1)."""
from __future__ import annotations

from typing import Any

from cli.schema import (
    DEFAULT_INSPECT_LIMIT,
    MAX_INSPECT_LIMIT,
    clean_float,
    ok_payload,
)
from cli.session_core import (
    build_signal_catalog,
    filter_catalog,
    format_epoch_utc,
    parse_cli_sources,
    scan_logs,
)


def run_inspect(
    *,
    blf_paths: list[str],
    dbc_specs: list[str] | None = None,
    keyword: str | None = None,
    only_active: bool = False,
    limit: int = DEFAULT_INSPECT_LIMIT,
) -> dict[str, Any]:
    """Return compact file/channel/DBC metadata and optionally filtered signals."""
    paths, dbc_map = parse_cli_sources(blf_paths, dbc_specs)
    scan_res = scan_logs(paths, dbc_map)

    tb = scan_res.get("time_bounds") or {}
    has_wall = bool(tb.get("has_wall_clock"))

    files_out: list[dict[str, Any]] = []
    for item in (scan_res.get("files") or []):
        t0 = clean_float(item.get("t_min"))
        t1 = clean_float(item.get("t_max"))
        dur = clean_float(item.get("duration_s"), ndigits=6)
        if dur is None and t0 is not None and t1 is not None:
            dur = clean_float(t1 - t0, ndigits=6)
        files_out.append({
            "path": str(item.get("path") or ""),
            "size_bytes": int(item.get("size") or 0),
            "t_min_s": clean_float(t0, ndigits=6),
            "t_max_s": clean_float(t1, ndigits=6),
            "t_min_str": format_epoch_utc(t0) if has_wall else "",
            "t_max_str": format_epoch_utc(t1) if has_wall else "",
            "duration_s": dur,
        })

    channels_map = scan_res.get("channels") or {}
    channels_out: list[dict[str, Any]] = []
    total_frames = 0
    total_messages = 0
    for ch_key in sorted(channels_map.keys(), key=lambda c: int(c)):
        ch = int(ch_key)
        ch_info = channels_map[ch_key] or {}
        msgs = list(ch_info.get("messages") or [])
        ch_frames = sum(int(m.get("frame_count") or 0) for m in msgs)
        active_msgs = sum(1 for m in msgs if int(m.get("frame_count") or 0) > 0)
        total_frames += ch_frames
        total_messages += len(msgs)
        entry: dict[str, Any] = {
            "channel": ch,
            "frames": ch_frames,
            "messages_active": active_msgs,
            "messages_total": len(msgs),
        }
        if ch_info.get("dbc"):
            entry["dbc"] = str(ch_info["dbc"])
        channels_out.append(entry)

    overall_t0 = clean_float(tb.get("t_min"))
    overall_t1 = clean_float(tb.get("t_max"))
    overall_dur = clean_float(tb.get("duration_s"), ndigits=6)
    if overall_dur is None and overall_t0 is not None and overall_t1 is not None:
        overall_dur = clean_float(overall_t1 - overall_t0, ndigits=6)

    catalog = build_signal_catalog(scan_res)
    filtered = filter_catalog(catalog, keyword=keyword, only_active=only_active)
    cap = max(1, min(MAX_INSPECT_LIMIT, int(limit or DEFAULT_INSPECT_LIMIT)))
    returned = filtered[:cap]
    truncated = len(filtered) > cap

    return ok_payload(
        "inspect",
        {
            "summary": {
                "file_count": len(files_out),
                "total_frames": total_frames,
                "t_min_s": clean_float(overall_t0, ndigits=6),
                "t_max_s": clean_float(overall_t1, ndigits=6),
                "t_min_str": format_epoch_utc(overall_t0) if has_wall else "",
                "t_max_str": format_epoch_utc(overall_t1) if has_wall else "",
                "duration_s": overall_dur,
                "channels": [int(c["channel"]) for c in channels_out],
                "total_messages": total_messages,
                "total_signals": len(catalog),
                "matched_signals": len(filtered),
                "returned_signals": len(returned),
                "truncated": truncated,
            },
            "files": files_out,
            "channels": channels_out,
            "signals": returned,
        },
    )
