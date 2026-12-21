"""Shared native fast_blf_core bridge for headless AI analysis CLI & MCP tools."""
from __future__ import annotations

import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

import fast_blf_core as core

from cli.schema import (
    ERR_DBC_ERROR,
    ERR_FILE_NOT_FOUND,
    ERR_SIGNAL_NOT_FOUND,
    CliError,
    parse_dbc_specs,
    validate_log_paths,
)
from gui.signal_search import SignalQuery


def format_epoch_utc(epoch: float | None) -> str:
    if epoch is None:
        return ""
    try:
        dt = datetime.fromtimestamp(float(epoch), tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (OSError, OverflowError, ValueError):
        return ""


def scan_logs(blf_paths: list[str], dbc_by_channel: dict[int, str] | None = None) -> dict[str, Any]:
    """Run native Rust scan() on one or more BLF/MDF logs (optionally with DBC metadata)."""
    paths = validate_log_paths(blf_paths)
    dbc_map = {int(k): str(v) for k, v in (dbc_by_channel or {}).items()}
    res = core.scan(paths, dbc_map)
    files = list(res.get("files") or [])
    bad_files = [f for f in files if not f.get("ok")]
    if bad_files:
        first = bad_files[0]
        raise CliError(
            ERR_FILE_NOT_FOUND,
            f"Failed to scan log file {first.get('path')}: {first.get('error') or 'unknown error'}",
            details={"files": bad_files},
        )
    channels = res.get("channels") or {}
    dbc_errors = {
        str(ch): str(info.get("dbc_error"))
        for ch, info in channels.items()
        if info.get("dbc_error")
    }
    if dbc_errors:
        raise CliError(
            ERR_DBC_ERROR,
            f"DBC parse error: {next(iter(dbc_errors.values()))}",
            details={"dbc_errors": dbc_errors},
        )
    return res


def build_signal_catalog(scan_res: dict[str, Any]) -> list[dict[str, Any]]:
    """Build compact unified signal metadata rows matching PlotSession canonical keys."""
    channels = scan_res.get("channels") or {}
    # Match crates/fast_blf_core/src/plot_session/signal_keys.rs:
    # smallest full_frame_id keeps `ch{ch}/{msg}/{sig}`, colliding IDs get `@{full_id:08X}`.
    first_id: dict[tuple[int, str, str], int] = {}
    parsed_msgs: list[tuple[int, int, str, str, int, list[dict[str, Any]]]] = []
    for ch_key in sorted(channels.keys(), key=lambda c: int(c)):
        ch = int(ch_key)
        ch_info = channels[ch_key] or {}
        for msg in (ch_info.get("messages") or []):
            mname = str(msg.get("name") or "")
            raw_id = int(msg.get("id") or 0)
            is_ext = bool(msg.get("is_extended"))
            full_id = (raw_id | 0x80000000) if (is_ext and not (raw_id & 0x80000000)) else raw_id
            id_hex = str(msg.get("id_hex") or f"0x{raw_id:X}")
            frames = int(msg.get("frame_count") or 0)
            sigs = list(msg.get("signals") or [])
            for sig in sigs:
                sname = str(sig.get("name") or "")
                k = (ch, mname, sname)
                if k not in first_id or full_id < first_id[k]:
                    first_id[k] = full_id
            parsed_msgs.append((ch, full_id, id_hex, mname, frames, sigs))

    rows: list[dict[str, Any]] = []
    for ch, full_id, id_hex, mname, frames, sigs in parsed_msgs:
        for sig in sigs:
            sname = str(sig.get("name") or "")
            if first_id.get((ch, mname, sname)) != full_id:
                key = f"ch{ch}/{mname}@{full_id:08X}/{sname}"
            else:
                key = f"ch{ch}/{mname}/{sname}"
            entry: dict[str, Any] = {
                "key": key,
                "channel": ch,
                "frame_id": id_hex,
                "message": mname,
                "signal": sname,
                "unit": str(sig.get("unit") or ""),
                "frames": frames,
            }
            ev = sig.get("enum_values")
            if isinstance(ev, dict) and ev:
                entry["enum_values"] = {str(k): str(v) for k, v in ev.items()}
            rows.append(entry)
    return rows


def filter_catalog(rows: list[dict[str, Any]], *, keyword: str | None = None, only_active: bool = False) -> list[dict[str, Any]]:
    """Filter signal catalog using shared SignalQuery (case-insensitive, unordered, fuzzy, * / ?)."""
    query = SignalQuery(keyword or "")
    out: list[dict[str, Any]] = []
    for row in rows:
        if only_active and int(row.get("frames") or 0) <= 0:
            continue
        if query:
            hay = f"{row['signal']} {row['message']} {row['frame_id']} {row['unit']} {row['key']}"
            if not query.matches(hay):
                continue
        out.append(row)
    return out


def resolve_signal_key(info: dict[str, Any], name_or_key: str) -> dict[str, Any]:
    """Resolve an exact key, exact signal name, or unambiguous suffix against PlotSession.info()."""
    target = str(name_or_key or "").strip()
    signals = list(info.get("signals") or [])
    if not target:
        raise CliError(ERR_SIGNAL_NOT_FOUND, "Empty signal identifier")
    for s in signals:
        if str(s.get("key") or "") == target:
            return s
    by_name = [s for s in signals if str(s.get("signal") or "") == target]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1:
        candidates = [str(s.get("key")) for s in by_name[:8]]
        raise CliError(
            ERR_SIGNAL_NOT_FOUND,
            f"Ambiguous signal name {target!r}; specify full key",
            details={"candidates": candidates},
        )
    by_ci = [s for s in signals if str(s.get("signal") or "").lower() == target.lower()]
    if len(by_ci) == 1:
        return by_ci[0]
    raise CliError(
        ERR_SIGNAL_NOT_FOUND,
        f"Signal not found: {target!r}",
        details={"available_sample": [str(s.get("key")) for s in signals[:10]]},
    )


@contextmanager
def open_native_session(
    blf_paths: list[str],
    dbc_by_channel: dict[int, str],
    *,
    time_format: str = "relative_s",
    cache_dir: str | None = None,
) -> Iterator[tuple[Any, dict[str, Any]]]:
    """Context manager opening a real Rust PlotSession and closing it cleanly."""
    paths = validate_log_paths(blf_paths)
    if not dbc_by_channel:
        raise CliError(ERR_DBC_ERROR, "At least one --dbc file is required for signal decoding")
    tmp_ctx = tempfile.TemporaryDirectory(prefix="fblf_cli_") if not cache_dir else None
    actual_cache = cache_dir or tmp_ctx.name  # type: ignore[union-attr]
    cfg = {
        "blf_paths": paths,
        "dbc_by_channel": {int(k): str(v) for k, v in dbc_by_channel.items()},
        "selected": {},
        "time_format": str(time_format or "relative_s"),
        "cache_dir": str(actual_cache),
    }
    session = None
    try:
        session = core.open_plot_session(cfg)
        info = session.info()
        yield session, info
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def parse_cli_sources(blf: list[str], dbc: list[str] | None) -> tuple[list[str], dict[int, str]]:
    return validate_log_paths(blf), parse_dbc_specs(dbc)
