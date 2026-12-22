"""v2.0 `inspect` primitive implementation (Roadmap N2).

Implements docs/AI_INTERFACE_SPEC.md Section 3 and `$defs/InspectRequest` /
`$defs/InspectResponse` in docs/schemas/ai_interface_v2.schema.json.
Zero Qt imports.
"""
from __future__ import annotations

import re
from typing import Any

import fast_blf_core as core

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_DBC_ERROR,
    ERR_FILE_NOT_FOUND,
    CliError,
    clean_float,
)
from cli.v2_context import ResolvedContext
from cli.v2_schema import (
    DEFAULT_INSPECT_FIELDS,
    MAX_COMMENT_CHARS,
    MAX_ENUM_ENTRIES,
    MAX_ENUM_LABEL_CHARS,
    V2_INSPECT_DEFAULT_LIMIT,
    V2_INSPECT_MAX_LIMIT,
    VALID_INSPECT_FIELDS,
    enforce_response_budget,
    make_origin,
    map_core_error,
    v2_ok_payload,
)
from gui.signal_search import SignalQuery

_DIGITS_RE = re.compile(r"[0-9]+")
_ALLOWED_INSPECT_PARAMS = {
    "has_data",
    "regex",
    "glob",
    "query",
    "message",
    "fields",
    "limit",
    "offset",
}


def _validate_inspect_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "inspect params must be an object")
    extra = set(params.keys()) - _ALLOWED_INSPECT_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected inspect params: {sorted(extra)}")

    has_data = params.get("has_data", False)
    if not isinstance(has_data, bool):
        raise CliError(ERR_BAD_ARGS, "params.has_data must be a boolean")

    out: dict[str, Any] = {"has_data": has_data}
    for key in ("regex", "glob", "query", "message"):
        if key in params and params[key] is not None:
            val = params[key]
            if not isinstance(val, str) or not (1 <= len(val) <= 256):
                raise CliError(ERR_BAD_ARGS, f"params.{key} must be a non-empty string (<= 256 chars)")
            out[key] = val
        else:
            out[key] = None

    raw_fields = params.get("fields")
    if raw_fields is None:
        fields = list(DEFAULT_INSPECT_FIELDS)
    else:
        if not isinstance(raw_fields, list) or not (1 <= len(raw_fields) <= len(VALID_INSPECT_FIELDS)):
            raise CliError(
                ERR_BAD_ARGS,
                f"params.fields must be an array of 1..{len(VALID_INSPECT_FIELDS)} field names",
            )
        seen_f: set[str] = set()
        fields = []
        for f in raw_fields:
            if not isinstance(f, str) or f not in VALID_INSPECT_FIELDS:
                raise CliError(
                    ERR_BAD_ARGS,
                    f"Invalid inspect field {f!r}; expected one of {VALID_INSPECT_FIELDS}",
                )
            if f in seen_f:
                raise CliError(ERR_BAD_ARGS, f"Duplicate field in params.fields: {f!r}")
            seen_f.add(f)
            fields.append(f)
    out["fields"] = fields

    raw_limit = params.get("limit", V2_INSPECT_DEFAULT_LIMIT)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise CliError(ERR_BAD_ARGS, "params.limit must be an integer")
    if not (1 <= raw_limit <= V2_INSPECT_MAX_LIMIT):
        raise CliError(
            ERR_BAD_ARGS,
            f"params.limit must be between 1 and {V2_INSPECT_MAX_LIMIT} (got {raw_limit})",
            details={"limit": raw_limit, "max_limit": V2_INSPECT_MAX_LIMIT},
        )
    out["limit"] = raw_limit

    raw_offset = params.get("offset", 0)
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        raise CliError(ERR_BAD_ARGS, "params.offset must be a non-negative integer")
    out["offset"] = raw_offset
    return out


def _compile_glob_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a strict `*` / `?` glob pattern (no regex metacharacter injection)."""
    parts: list[str] = ["^"]
    for ch in pattern:
        if ch == "*":
            parts.append(".*")
        elif ch == "?":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    parts.append("$")
    return re.compile("".join(parts))


def _scan_and_merge_catalog(
    resolved: ResolvedContext,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, list[int]]:
    """Run native core.scan() + core.parse_dbc() to obtain full DBC catalog and observed counts."""
    try:
        scan_res = core.scan(
            list(resolved.blf_paths),
            {int(k): str(v) for k, v in resolved.dbc_by_channel.items()},
        )
    except Exception as exc:  # noqa: BLE001
        raise map_core_error(exc, stage="source") from exc

    files = list(scan_res.get("files") or [])
    bad_files = [f for f in files if not f.get("ok")]
    if bad_files:
        first = bad_files[0]
        raise CliError(
            ERR_FILE_NOT_FOUND,
            f"Failed to scan log file {first.get('path')}: {first.get('error') or 'unknown error'}",
            details={"path": str(first.get("path") or "")},
        )

    scan_channels: dict[str, Any] = dict(scan_res.get("channels") or {})
    dbc_errors = {
        str(ch): str(info.get("dbc_error"))
        for ch, info in scan_channels.items()
        if isinstance(info, dict) and info.get("dbc_error")
    }
    if dbc_errors:
        raise CliError(
            ERR_DBC_ERROR,
            f"DBC parse error: {next(iter(dbc_errors.values()))}",
            details={"dbc_errors": dbc_errors},
        )

    # Supplement zero-frame DBC messages so full DBC catalog is always present.
    dbc_channels: dict[str, Any] = {}
    if resolved.dbc_by_channel:
        try:
            parsed = core.parse_dbc({int(k): str(v) for k, v in resolved.dbc_by_channel.items()})
        except Exception as exc:  # noqa: BLE001
            raise map_core_error(exc, stage="source") from exc
        dbc_channels = dict(parsed.get("channels") or {})
        parse_errors = {
            str(ch): str(info.get("dbc_error"))
            for ch, info in dbc_channels.items()
            if isinstance(info, dict) and info.get("dbc_error")
        }
        if parse_errors:
            raise CliError(
                ERR_DBC_ERROR,
                f"DBC parse error: {next(iter(parse_errors.values()))}",
                details={"dbc_errors": parse_errors},
            )

    all_channel_ids: set[int] = set()
    for ch_key in scan_channels:
        try:
            ch_int = int(ch_key)
            if ch_int >= 1:
                all_channel_ids.add(ch_int)
        except (TypeError, ValueError):
            pass
    for ch_int in resolved.dbc_by_channel:
        if int(ch_int) >= 1:
            all_channel_ids.add(int(ch_int))

    # Merge observed messages (from scan_res) with full DBC plan messages (from parse_dbc).
    total_frames = 0
    # Keyed by (channel, full_frame_id, is_mdf_msg_name_key) -> merged message record
    merged_msgs: list[tuple[int, int, str, str, int, list[dict[str, Any]]]] = []
    for ch in sorted(all_channel_ids):
        ch_str = str(ch)
        scan_info = scan_channels.get(ch_str) or {}
        is_mdf_ch = scan_info.get("source_type") == "mdf"
        obs_by_full_id: dict[int, dict[str, Any]] = {}
        for msg in (scan_info.get("messages") or []):
            raw_id = int(msg.get("id") or 0)
            is_ext = bool(msg.get("is_extended"))
            full_id = (raw_id | 0x80000000) if (is_ext and not (raw_id & 0x80000000)) else raw_id
            fc = int(msg.get("frame_count") or 0)
            total_frames += fc
            if is_mdf_ch:
                id_hex = str(msg.get("id_hex") or "MDF")
                mname = str(msg.get("name") or "")
                merged_msgs.append((ch, full_id, id_hex, mname, fc, list(msg.get("signals") or [])))
            else:
                obs_by_full_id[full_id] = msg

        if is_mdf_ch:
            continue

        seen_full_ids: set[int] = set()
        for full_id in sorted(obs_by_full_id.keys()):
            msg = obs_by_full_id[full_id]
            seen_full_ids.add(full_id)
            raw_id = int(msg.get("id") or 0)
            id_hex = str(msg.get("id_hex") or f"0x{raw_id & 0x1FFFFFFF:X}")
            mname = str(msg.get("name") or "")
            fc = int(msg.get("frame_count") or 0)
            merged_msgs.append((ch, full_id, id_hex, mname, fc, list(msg.get("signals") or [])))

        dbc_info = dbc_channels.get(ch_str) or {}
        for msg in (dbc_info.get("messages") or []):
            raw_id = int(msg.get("id") or 0)
            is_ext = bool(msg.get("is_extended"))
            full_id = (raw_id | 0x80000000) if (is_ext and not (raw_id & 0x80000000)) else raw_id
            if full_id in seen_full_ids:
                continue
            seen_full_ids.add(full_id)
            id_hex = str(msg.get("id_hex") or f"0x{raw_id & 0x1FFFFFFF:X}")
            mname = str(msg.get("name") or "")
            merged_msgs.append((ch, full_id, id_hex, mname, 0, list(msg.get("signals") or [])))

    # Match crates/fast_blf_core/src/plot_session/signal_keys.rs disambiguation rule.
    first_id: dict[tuple[int, str, str], int] = {}
    for ch, full_id, _id_hex, mname, _fc, sigs in merged_msgs:
        for sig in sigs:
            sname = str(sig.get("name") or "")
            k = (ch, mname, sname)
            if k not in first_id or full_id < first_id[k]:
                first_id[k] = full_id

    by_key: dict[str, dict[str, Any]] = {}
    for ch, full_id, id_hex, mname, fc, sigs in merged_msgs:
        for sig in sigs:
            sname = str(sig.get("name") or "")
            if not sname:
                continue
            if first_id.get((ch, mname, sname)) != full_id:
                key = f"ch{ch}/{mname}@{full_id:08X}/{sname}"
            else:
                key = f"ch{ch}/{mname}/{sname}"
            if key in by_key:
                continue
            raw_ev = sig.get("enum_values")
            ev_dict = (
                {str(ek): str(ev) for ek, ev in raw_ev.items()}
                if isinstance(raw_ev, dict) and raw_ev
                else None
            )
            raw_comment = sig.get("comment")
            comment_val = str(raw_comment).strip() if isinstance(raw_comment, str) and raw_comment.strip() else None
            by_key[key] = {
                "key": key,
                "name": sname,
                "unit": str(sig.get("unit") or ""),
                "message": mname,
                "channel": ch,
                "frame_id": id_hex,
                "full_frame_id": full_id,
                "has_data": fc > 0,
                "comment": comment_val,
                "enum_values": ev_dict,
            }

    # Include any derived signals registered in a persisted ContextManifest.
    for item in resolved.derived:
        if not isinstance(item, dict):
            continue
        dkey = str(item.get("key") or "").strip()
        defn = item.get("definition") or {}
        if not dkey or dkey in by_key:
            continue
        dname = str(defn.get("name") or defn.get("id") or dkey)
        dunit = str(defn.get("unit") or "")
        by_key[dkey] = {
            "key": dkey,
            "name": dname,
            "unit": dunit,
            "message": "Computed",
            "channel": None,
            "frame_id": None,
            "full_frame_id": None,
            "has_data": True,
            "comment": None,
            "enum_values": None,
        }

    catalog = [by_key[k] for k in sorted(by_key.keys())]
    return scan_res, catalog, total_frames, sorted(all_channel_ids)


def _fold_directory(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply spec §3 digit-skeleton directory folding (count >= 3, same stripped case-sensitive unit)."""
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    standalones: list[dict[str, Any]] = []

    for row in catalog:
        name = row["name"]
        unit_norm = row["unit"].strip()
        nums = _DIGITS_RE.findall(name)
        if nums and len(nums) <= 32:
            template = _DIGITS_RE.sub("{N}", name)
            bucket = groups.setdefault((template, unit_norm), {})
            bucket.setdefault(row["key"], row)
        else:
            standalones.append(row)

    entries: list[dict[str, Any]] = []
    for (template, unit_norm), members_map in groups.items():
        members = list(members_map.values())
        if len(members) >= 3:
            members.sort(
                key=lambda m: (
                    tuple(int(d) for d in _DIGITS_RE.findall(m["name"])),
                    m["key"],
                )
            )
            msg_ids = {
                (m["channel"], m["full_frame_id"], m["message"])
                for m in members
            }
            num_seqs = [_DIGITS_RE.findall(m["name"]) for m in members]
            seg_count = len(num_seqs[0])
            number_ranges: list[dict[str, Any]] = []
            for idx in range(seg_count):
                vals = [int(seq[idx]) for seq in num_seqs]
                number_ranges.append(
                    {
                        "position": idx + 1,
                        "min": str(min(vals)),
                        "max": str(max(vals)),
                    }
                )
            first = members[0]
            entries.append(
                {
                    "kind": "group",
                    "template": template,
                    "count": len(members),
                    "unit": unit_norm,
                    "message_count": max(1, len(msg_ids)),
                    "number_ranges": number_ranges,
                    "example": first["name"],
                    "example_key": first["key"],
                }
            )
        else:
            standalones.extend(members)

    for row in standalones:
        entries.append(
            {
                "kind": "signal",
                "key": row["key"],
                "name": row["name"],
                "message": row["message"],
                "unit": row["unit"],
            }
        )

    entries.sort(
        key=lambda e: (
            e["template"] if e["kind"] == "group" else e["name"],
            e["unit"],
            e.get("example_key") or e.get("key") or "",
        )
    )
    return entries


def _enum_sort_key(raw_key: str) -> tuple[int, int, str]:
    try:
        return (0, int(raw_key), raw_key)
    except ValueError:
        return (1, 0, raw_key)


def _project_signal_row(row: dict[str, Any], fields: list[str]) -> tuple[dict[str, Any], bool]:
    """Project a catalog entry to a schema-compliant `$defs/SignalRow`."""
    item: dict[str, Any] = {"key": row["key"]}
    item_truncated = False

    for field in fields:
        if field == "name":
            item["name"] = row["name"]
        elif field == "unit":
            item["unit"] = row["unit"]
        elif field == "message":
            item["message"] = row["message"]
        elif field == "channel":
            if row["channel"] is not None:
                item["channel"] = int(row["channel"])
        elif field == "frame_id":
            if row["frame_id"]:
                item["frame_id"] = str(row["frame_id"])
        elif field == "has_data":
            item["has_data"] = bool(row["has_data"])
        elif field == "comment":
            comment = row["comment"]
            if comment is not None and len(comment) > MAX_COMMENT_CHARS:
                comment = comment[: MAX_COMMENT_CHARS - 1] + "…"
                item_truncated = True
            item["comment"] = comment
        elif field == "enum_values":
            ev = row["enum_values"]
            if ev:
                sorted_keys = sorted(ev.keys(), key=_enum_sort_key)
                enum_trunc = len(sorted_keys) > MAX_ENUM_ENTRIES
                out_ev: dict[str, str] = {}
                for ek in sorted_keys[:MAX_ENUM_ENTRIES]:
                    label = str(ev[ek])
                    if len(label) > MAX_ENUM_LABEL_CHARS:
                        label = label[: MAX_ENUM_LABEL_CHARS - 1] + "…"
                        enum_trunc = True
                    out_ev[str(ek)] = label
                item["enum_values"] = out_ev
                if enum_trunc:
                    item["enum_truncated"] = True
                    item_truncated = True
    return item, item_truncated


def run_v2_inspect(resolved: ResolvedContext, params: dict[str, Any]) -> dict[str, Any]:
    """Execute v2.0 `inspect` and return a schema-compliant, budget-enforced response."""
    cfg = _validate_inspect_params(params)
    scan_res, catalog, total_frames, channels = _scan_and_merge_catalog(resolved)

    tb = scan_res.get("time_bounds") or {}
    has_wall = bool(tb.get("has_wall_clock"))
    t_min_raw = clean_float(tb.get("t_min"))
    t_max_raw = clean_float(tb.get("t_max"))
    origin = make_origin(t_min_raw, has_wall_clock=has_wall)

    if t_min_raw is not None and t_max_raw is not None:
        ov_start: float | None = 0.0
        ov_end: float | None = clean_float(max(0.0, t_max_raw - t_min_raw), ndigits=6)
        ov_dur: float | None = ov_end
    else:
        ov_start = None
        ov_end = None
        ov_dur = None

    files_out: list[dict[str, Any]] = []
    for f_item in (scan_res.get("files") or []):
        ft0 = clean_float(f_item.get("t_min"))
        ft1 = clean_float(f_item.get("t_max"))
        if ft0 is not None and t_min_raw is not None:
            f_start = clean_float(ft0 - t_min_raw, ndigits=6)
            f_end = clean_float(ft1 - t_min_raw, ndigits=6) if ft1 is not None else None
            f_dur = clean_float(max(0.0, ft1 - ft0), ndigits=6) if ft1 is not None else None
        else:
            f_start = None
            f_end = None
            f_dur = None
        files_out.append(
            {
                "path": str(f_item.get("path") or ""),
                "start": f_start,
                "end": f_end,
                "duration_s": f_dur,
                "size_bytes": max(0, int(f_item.get("size") or 0)),
            }
        )

    total_signals = len(catalog)
    active_signals = sum(1 for r in catalog if r["has_data"])
    overview = {
        "file_count": len(files_out),
        "start": ov_start,
        "end": ov_end,
        "duration_s": ov_dur,
        "total_frames": max(0, int(total_frames)),
        "channels": channels,
        "total_signals": total_signals,
        "active_signals": active_signals,
    }

    is_filtered = bool(
        cfg["has_data"]
        or cfg["regex"] is not None
        or cfg["glob"] is not None
        or cfg["query"] is not None
        or cfg["message"] is not None
    )

    limit = int(cfg["limit"])
    offset = int(cfg["offset"])

    if not is_filtered:
        all_entries = _fold_directory(catalog)
        dir_total = len(all_entries)
        page = all_entries[offset : offset + limit]
        truncated = (offset + len(page)) < dir_total
        data = {
            "overview": overview,
            "files": files_out,
            "mode": "directory",
            "directory_total_entries": dir_total,
            "directory": page,
        }
        payload = v2_ok_payload(
            "inspect",
            origin,
            data,
            total_matched=total_signals,
            returned=len(page),
            truncated=truncated,
        )
        return enforce_response_budget(payload, items_path=("data", "directory"))

    # Filtered mode: AND all provided criteria
    filtered = list(catalog)
    if cfg["has_data"]:
        filtered = [r for r in filtered if r["has_data"]]
    if cfg["message"] is not None:
        target_msg = cfg["message"]
        filtered = [r for r in filtered if r["message"] == target_msg]
    if cfg["glob"] is not None:
        glob_re = _compile_glob_pattern(cfg["glob"])
        filtered = [r for r in filtered if glob_re.match(r["name"]) or glob_re.match(r["key"])]
    if cfg["regex"] is not None:
        regex_pat = cfg["regex"]
        if filtered:
            try:
                name_hits = set(core.regex_match_indices(regex_pat, [r["name"] for r in filtered]))
                key_hits = set(core.regex_match_indices(regex_pat, [r["key"] for r in filtered]))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="general") from exc
            hits = name_hits | key_hits
            filtered = [r for i, r in enumerate(filtered) if i in hits]
        else:
            # Always validate regex syntax even when candidate list is empty.
            try:
                core.regex_match_indices(regex_pat, [])
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="general") from exc
    if cfg["query"] is not None:
        q = SignalQuery(cfg["query"])
        filtered = [
            r
            for r in filtered
            if q.matches(f"{r['name']} {r['message']} {r['frame_id'] or ''} {r['unit']} {r['key']}")
        ]

    total_matched = len(filtered)
    page_rows = filtered[offset : offset + limit]
    fields = cfg["fields"]
    projected: list[dict[str, Any]] = []
    any_item_truncated = False
    for row in page_rows:
        proj, item_trunc = _project_signal_row(row, fields)
        if item_trunc:
            any_item_truncated = True
        projected.append(proj)

    truncated = ((offset + len(projected)) < total_matched) or any_item_truncated
    data = {
        "overview": overview,
        "files": files_out,
        "mode": "signals",
        "signals": projected,
    }
    payload = v2_ok_payload(
        "inspect",
        origin,
        data,
        total_matched=total_matched,
        returned=len(projected),
        truncated=truncated,
    )
    return enforce_response_budget(payload, items_path=("data", "signals"))


__all__ = ["run_v2_inspect"]
