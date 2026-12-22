"""v2.0 `filter` primitive implementation (Roadmap N3).

Implements docs/AI_INTERFACE_SPEC.md Section 4 and `$defs/FilterRequest` /
`$defs/FilterResponse` in docs/schemas/ai_interface_v2.schema.json.
Zero Qt imports.
"""
from __future__ import annotations

import json
from typing import Any

from cli.schema import (
    ERR_BAD_ARGS,
    CliError,
    clean_float,
)
from cli.v2_context import ResolvedContext, save_context_manifest
from cli.v2_schema import (
    MAX_EXPLICIT_SIGNALS,
    V2_LIST_DEFAULT_LIMIT,
    V2_LIST_MAX_LIMIT,
    enforce_response_budget,
    map_core_error,
    v2_ok_payload,
)
from cli.v2_session import (
    compute_effective_window_rel,
    open_v2_session,
    resolve_v2_ast,
    resolve_v2_signal_key,
    validate_v2_alignment_obj,
)

_ALLOWED_FILTER_PARAMS = {"condition", "signals", "alignment", "limit", "offset"}


def _validate_filter_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "filter params must be an object")
    extra = set(params.keys()) - _ALLOWED_FILTER_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected filter params: {sorted(extra)}")

    signals_raw = params.get("signals")
    signals: list[str] = []
    if signals_raw is not None:
        if not isinstance(signals_raw, list) or not (1 <= len(signals_raw) <= MAX_EXPLICIT_SIGNALS):
            raise CliError(
                ERR_BAD_ARGS,
                f"params.signals must be a non-empty array of <= {MAX_EXPLICIT_SIGNALS} signal identifiers",
            )
        seen: set[str] = set()
        for item in signals_raw:
            if not isinstance(item, str) or not (1 <= len(item) <= 512):
                raise CliError(ERR_BAD_ARGS, "Each entry in params.signals must be a non-empty string")
            if item in seen:
                raise CliError(ERR_BAD_ARGS, f"Duplicate signal in params.signals: {item!r}")
            seen.add(item)
            signals.append(item)

    raw_limit = params.get("limit", V2_LIST_DEFAULT_LIMIT)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not (1 <= raw_limit <= V2_LIST_MAX_LIMIT):
        raise CliError(ERR_BAD_ARGS, f"params.limit must be integer 1..{V2_LIST_MAX_LIMIT}")

    raw_offset = params.get("offset", 0)
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        raise CliError(ERR_BAD_ARGS, "params.offset must be a non-negative integer")

    return {
        "condition": params.get("condition"),
        "signals": signals,
        "alignment": params.get("alignment"),
        "limit": raw_limit,
        "offset": raw_offset,
    }


def run_v2_filter(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    workspace: str | None = None,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute v2.0 `filter` in Rust, persist full selection manifest, and return paged segments."""
    cfg = _validate_filter_params(params)

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> dict[str, Any]:
        catalog = list(info.get("signals") or [])
        alias_map: dict[str, str] = {}
        for item in resolved.derived:
            if isinstance(item, dict):
                defn = item.get("definition") or {}
                dkey = str(item.get("key") or "")
                did = str(defn.get("id") or "")
                if did and dkey:
                    alias_map[did] = dkey

        resolved_signals = [
            str(resolve_v2_signal_key(catalog, s, alias_map=alias_map)["key"])
            for s in cfg["signals"]
        ]
        resolved_cond = None
        if cfg["condition"] is not None:
            resolved_cond, _deps = resolve_v2_ast(cfg["condition"], catalog, alias_map=alias_map)

        resolved_align = validate_v2_alignment_obj(cfg["alignment"], catalog, alias_map=alias_map)

        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        if win_lo is not None and win_hi is not None and win_lo > win_hi:
            # Disjoint windows produce a valid empty selection
            all_segments: list[dict[str, Any]] = []
            matched_rows = 0
        else:
            spec: dict[str, Any] = {
                "signals": resolved_signals,
                "alignment": resolved_align,
            }
            if resolved_cond is not None:
                spec["condition"] = resolved_cond
            if win_lo is not None:
                spec["window_start_rel"] = float(win_lo)
            if win_hi is not None:
                spec["window_end_rel"] = float(win_hi)
            if resolved.segments is not None:
                spec["parent_segments_rel"] = list(resolved.segments)

            try:
                res = session.v2_filter(json.dumps(spec, separators=(",", ":")))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="expr") from exc

            all_segments = []
            for seg in (res.get("segments") or []):
                s0 = clean_float(seg.get("start"), ndigits=9)
                s1 = clean_float(seg.get("end"), ndigits=9)
                dur = clean_float(seg.get("duration"), ndigits=9)
                if s0 is None or s1 is None:
                    continue
                s0 = max(0.0, s0)
                s1 = max(s0, s1)
                all_segments.append(
                    {
                        "start": s0,
                        "end": s1,
                        "duration": max(0.0, dur if dur is not None else (s1 - s0)),
                        "end_inclusive": bool(seg.get("end_inclusive")),
                    }
                )
            matched_rows = max(0, int(res.get("matched_rows") or 0))

        # Always persist full selection (including 0 hits) per spec §4.
        ctx_ref = save_context_manifest(
            prefix="filter",
            blf_paths=resolved.blf_paths,
            dbc_by_channel=resolved.dbc_by_channel,
            source_identity=resolved.source_identity,
            origin=origin,
            workspace=workspace,
            window=None,
            segments=all_segments,
            derived=resolved.derived,
        )

        total_matched = len(all_segments)
        limit = int(cfg["limit"])
        offset = int(cfg["offset"])
        page = all_segments[offset : offset + limit]
        truncated = (offset + len(page)) < total_matched

        payload = v2_ok_payload(
            "filter",
            origin,
            {
                "segments": page,
                "matched_rows": matched_rows,
                "context_ref": ctx_ref,
            },
            total_matched=total_matched,
            returned=len(page),
            truncated=truncated,
        )
        return enforce_response_budget(payload, items_path=("data", "segments"))

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["run_v2_filter"]
