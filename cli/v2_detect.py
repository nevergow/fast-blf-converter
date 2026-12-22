"""v2.0 `detect` primitive implementation (Roadmap N5).

Implements docs/AI_INTERFACE_SPEC.md Section 7 and `$defs/DetectRequest` /
`$defs/DetectResponse` in docs/schemas/ai_interface_v2.schema.json.
Zero Qt imports.
"""
from __future__ import annotations

import json
import math
from typing import Any

from cli.schema import ERR_BAD_ARGS, CliError
from cli.v2_context import ResolvedContext
from cli.v2_derive import replay_derived_into_session
from cli.v2_schema import (
    V2_LIST_DEFAULT_LIMIT,
    V2_LIST_MAX_LIMIT,
    enforce_response_budget,
    map_core_error,
    v2_ok_payload,
)
from cli.v2_session import (
    compute_effective_window_rel,
    open_v2_session,
    resolve_v2_signal_key,
)

_ALLOWED_DETECT_PARAMS = {
    "signal",
    "mode",
    "op",
    "threshold",
    "direction",
    "slope_threshold",
    "min_duration",
    "limit",
    "offset",
}
_VALID_MODES = ("threshold", "state_change", "edge")
_VALID_OPS = ("gt", "ge", "lt", "le", "eq", "ne")
_VALID_DIRS = ("rise", "fall", "either")


def _validate_detect_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "detect params must be an object")
    extra = set(params.keys()) - _ALLOWED_DETECT_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected detect params: {sorted(extra)}")

    sig = params.get("signal")
    if not isinstance(sig, str) or not (1 <= len(sig) <= 512):
        raise CliError(ERR_BAD_ARGS, "params.signal must be a non-empty string")
    mode = params.get("mode")
    if mode not in _VALID_MODES:
        raise CliError(ERR_BAD_ARGS, f"params.mode must be one of {_VALID_MODES}")

    out: dict[str, Any] = {"signal": sig, "mode": mode}

    if mode == "threshold":
        op = params.get("op")
        thr = params.get("threshold")
        if op not in _VALID_OPS:
            raise CliError(ERR_BAD_ARGS, f"threshold mode requires op in {_VALID_OPS}")
        if isinstance(thr, bool) or not isinstance(thr, (int, float)) or not math.isfinite(float(thr)):
            raise CliError(ERR_BAD_ARGS, "threshold mode requires finite numeric 'threshold'")
        if "direction" in params or "slope_threshold" in params:
            raise CliError(ERR_BAD_ARGS, "threshold mode does not accept direction/slope_threshold")
        out["op"] = op
        out["threshold"] = float(thr)
    elif mode == "edge":
        direction = params.get("direction")
        sthr = params.get("slope_threshold")
        if direction not in _VALID_DIRS:
            raise CliError(ERR_BAD_ARGS, f"edge mode requires direction in {_VALID_DIRS}")
        if isinstance(sthr, bool) or not isinstance(sthr, (int, float)) or not math.isfinite(float(sthr)) or float(sthr) <= 0.0:
            raise CliError(ERR_BAD_ARGS, "edge mode requires positive finite 'slope_threshold'")
        if "op" in params or "threshold" in params:
            raise CliError(ERR_BAD_ARGS, "edge mode does not accept op/threshold")
        out["direction"] = direction
        out["slope_threshold"] = float(sthr)
    else:  # state_change
        for forbidden in ("op", "threshold", "direction", "slope_threshold"):
            if forbidden in params:
                raise CliError(ERR_BAD_ARGS, f"state_change mode does not accept {forbidden!r}")

    min_dur = params.get("min_duration", 0.0)
    if isinstance(min_dur, bool) or not isinstance(min_dur, (int, float)) or not math.isfinite(float(min_dur)) or float(min_dur) < 0.0:
        raise CliError(ERR_BAD_ARGS, "params.min_duration must be a non-negative finite number")
    out["min_duration"] = float(min_dur)

    raw_limit = params.get("limit", V2_LIST_DEFAULT_LIMIT)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not (1 <= raw_limit <= V2_LIST_MAX_LIMIT):
        raise CliError(ERR_BAD_ARGS, f"params.limit must be integer 1..{V2_LIST_MAX_LIMIT}")
    raw_offset = params.get("offset", 0)
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        raise CliError(ERR_BAD_ARGS, "params.offset must be a non-negative integer")
    out["limit"] = raw_limit
    out["offset"] = raw_offset
    return out


def run_v2_detect(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
    return_all_events: bool = False,
) -> dict[str, Any] | tuple[dict[str, Any], list[dict[str, Any]]]:
    """Execute v2.0 `detect` in Rust and return bounded, paged compact JSON.

    When `return_all_events=True` (used by N7 `run` pipeline `annotations_from`),
    returns `(response_payload, full_unpaged_events)`.
    """
    cfg = _validate_detect_params(params)

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> Any:
        catalog, alias_map = replay_derived_into_session(session, info, resolved, origin)
        sig_key = str(resolve_v2_signal_key(catalog, cfg["signal"], alias_map=alias_map)["key"])

        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        if win_lo is not None and win_hi is not None and win_lo > win_hi:
            all_events: list[dict[str, Any]] = []
        else:
            spec: dict[str, Any] = {
                "signal": sig_key,
                "mode": cfg["mode"],
                "min_duration": cfg["min_duration"],
            }
            if cfg["mode"] == "threshold":
                spec["op"] = cfg["op"]
                spec["threshold"] = cfg["threshold"]
            elif cfg["mode"] == "edge":
                spec["direction"] = cfg["direction"]
                spec["slope_threshold"] = cfg["slope_threshold"]
            if win_lo is not None:
                spec["window_start_rel"] = float(win_lo)
            if win_hi is not None:
                spec["window_end_rel"] = float(win_hi)
            if resolved.segments is not None:
                spec["parent_segments_rel"] = list(resolved.segments)
            try:
                all_events = list(session.v2_detect(json.dumps(spec, separators=(",", ":"))))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="expr") from exc

        total_matched = len(all_events)
        limit = int(cfg["limit"])
        offset = int(cfg["offset"])
        page = all_events[offset : offset + limit]
        truncated = (offset + len(page)) < total_matched

        payload = v2_ok_payload(
            "detect",
            origin,
            {"events": page},
            total_matched=total_matched,
            returned=len(page),
            truncated=truncated,
        )
        enforced = enforce_response_budget(payload, items_path=("data", "events"))
        if return_all_events:
            return enforced, all_events
        return enforced

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["run_v2_detect"]
