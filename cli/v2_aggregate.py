"""v2.0 `aggregate` primitive implementation (Roadmap N5).

Implements docs/AI_INTERFACE_SPEC.md Section 6 and `$defs/AggregateRequest` /
`$defs/AggregateResponse` in docs/schemas/ai_interface_v2.schema.json.
Zero Qt imports.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from cli.schema import ERR_BAD_ARGS, CliError
from cli.v2_context import ResolvedContext
from cli.v2_derive import replay_derived_into_session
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

_ALLOWED_AGG_PARAMS = {"signals", "metrics", "group_by", "alignment", "limit", "offset"}
_ALLOWED_METRIC_OPS = {
    "min",
    "max",
    "mean",
    "std",
    "quantile",
    "trapz",
    "duration_where",
    "argmin",
    "argmax",
}
_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WIDTH_RE = re.compile(r"^[1-9][0-9]*(?:ms|s|m|h)$")
MAX_METRICS = 12


def _validate_aggregate_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "aggregate params must be an object")
    extra = set(params.keys()) - _ALLOWED_AGG_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected aggregate params: {sorted(extra)}")

    raw_sigs = params.get("signals")
    if not isinstance(raw_sigs, list) or not (1 <= len(raw_sigs) <= MAX_EXPLICIT_SIGNALS):
        raise CliError(
            ERR_BAD_ARGS,
            f"params.signals must be an array of 1..{MAX_EXPLICIT_SIGNALS} signal identifiers",
        )
    seen_s: set[str] = set()
    signals: list[str] = []
    for s in raw_sigs:
        if not isinstance(s, str) or not (1 <= len(s) <= 512):
            raise CliError(ERR_BAD_ARGS, "Each signal must be a non-empty string")
        if s in seen_s:
            raise CliError(ERR_BAD_ARGS, f"Duplicate signal in params.signals: {s!r}")
        seen_s.add(s)
        signals.append(s)

    raw_metrics = params.get("metrics")
    if not isinstance(raw_metrics, list) or not (1 <= len(raw_metrics) <= MAX_METRICS):
        raise CliError(ERR_BAD_ARGS, f"params.metrics must be an array of 1..{MAX_METRICS} metrics")
    seen_m: set[str] = set()
    metrics: list[dict[str, Any]] = []
    for m in raw_metrics:
        if not isinstance(m, dict):
            raise CliError(ERR_BAD_ARGS, "Each metric must be an object")
        m_extra = set(m.keys()) - {"id", "op", "q", "condition"}
        if m_extra:
            raise CliError(ERR_BAD_ARGS, f"Unexpected metric keys: {sorted(m_extra)}")
        mid = m.get("id")
        op = m.get("op")
        if not isinstance(mid, str) or not (1 <= len(mid) <= 64) or not _ID_RE.match(mid):
            raise CliError(ERR_BAD_ARGS, f"Invalid metric id: {mid!r}")
        if mid in seen_m:
            raise CliError(ERR_BAD_ARGS, f"Duplicate metric id: {mid!r}")
        seen_m.add(mid)
        if op not in _ALLOWED_METRIC_OPS:
            raise CliError(ERR_BAD_ARGS, f"Invalid metric op: {op!r}")
        item: dict[str, Any] = {"id": mid, "op": op}
        if op == "quantile":
            q = m.get("q")
            if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(float(q)) or not (0.0 <= float(q) <= 1.0):
                raise CliError(ERR_BAD_ARGS, f"quantile metric {mid!r} requires q in [0, 1]")
            if "condition" in m:
                raise CliError(ERR_BAD_ARGS, f"quantile metric {mid!r} does not accept 'condition'")
            item["q"] = float(q)
        elif op == "duration_where":
            if not isinstance(m.get("condition"), dict):
                raise CliError(ERR_BAD_ARGS, f"duration_where metric {mid!r} requires AST 'condition'")
            if "q" in m:
                raise CliError(ERR_BAD_ARGS, f"duration_where metric {mid!r} does not accept 'q'")
            item["condition"] = m["condition"]
        else:
            if "q" in m or "condition" in m:
                raise CliError(ERR_BAD_ARGS, f"metric {mid!r} ({op}) does not accept 'q' or 'condition'")
        metrics.append(item)

    raw_gb = params.get("group_by")
    group_by: dict[str, Any] | None = None
    if raw_gb is not None:
        if not isinstance(raw_gb, dict):
            raise CliError(ERR_BAD_ARGS, "params.group_by must be an object")
        mode = raw_gb.get("mode")
        if mode == "time_bucket":
            extra_gb = set(raw_gb.keys()) - {"mode", "width"}
            w = raw_gb.get("width")
            if extra_gb or not isinstance(w, str) or not _WIDTH_RE.match(w):
                raise CliError(ERR_BAD_ARGS, "time_bucket group_by requires width like '60s' or '500ms'")
            group_by = {"mode": "time_bucket", "width": w}
        elif mode == "enum":
            extra_gb = set(raw_gb.keys()) - {"mode", "signal"}
            sig = raw_gb.get("signal")
            if extra_gb or not isinstance(sig, str) or not (1 <= len(sig) <= 512):
                raise CliError(ERR_BAD_ARGS, "enum group_by requires non-empty string 'signal'")
            group_by = {"mode": "enum", "signal": sig}
        else:
            raise CliError(ERR_BAD_ARGS, f"Invalid group_by.mode: {mode!r}")

    raw_limit = params.get("limit", V2_LIST_DEFAULT_LIMIT)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not (1 <= raw_limit <= V2_LIST_MAX_LIMIT):
        raise CliError(ERR_BAD_ARGS, f"params.limit must be integer 1..{V2_LIST_MAX_LIMIT}")
    raw_offset = params.get("offset", 0)
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        raise CliError(ERR_BAD_ARGS, "params.offset must be a non-negative integer")

    return {
        "signals": signals,
        "metrics": metrics,
        "group_by": group_by,
        "alignment": params.get("alignment"),
        "limit": raw_limit,
        "offset": raw_offset,
    }


def run_v2_aggregate(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute v2.0 `aggregate` on exact raw/derived samples in Rust and return paged compact JSON."""
    cfg = _validate_aggregate_params(params)

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> dict[str, Any]:
        catalog, alias_map = replay_derived_into_session(session, info, resolved, origin)

        resolved_signals = [
            str(resolve_v2_signal_key(catalog, s, alias_map=alias_map)["key"])
            for s in cfg["signals"]
        ]
        resolved_metrics: list[dict[str, Any]] = []
        for m in cfg["metrics"]:
            rm = dict(m)
            if rm["op"] == "duration_where":
                rm["condition"], _ = resolve_v2_ast(rm["condition"], catalog, alias_map=alias_map)
            resolved_metrics.append(rm)

        resolved_gb = None
        if cfg["group_by"] is not None:
            if cfg["group_by"]["mode"] == "enum":
                ek = str(resolve_v2_signal_key(catalog, cfg["group_by"]["signal"], alias_map=alias_map)["key"])
                resolved_gb = {"mode": "enum", "signal": ek}
            else:
                resolved_gb = dict(cfg["group_by"])

        resolved_align = validate_v2_alignment_obj(cfg["alignment"], catalog, alias_map=alias_map)

        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        if win_lo is not None and win_hi is not None and win_lo > win_hi:
            all_rows: list[dict[str, Any]] = []
        else:
            spec: dict[str, Any] = {
                "signals": resolved_signals,
                "metrics": resolved_metrics,
                "alignment": resolved_align,
            }
            if resolved_gb is not None:
                spec["group_by"] = resolved_gb
            if win_lo is not None:
                spec["window_start_rel"] = float(win_lo)
            if win_hi is not None:
                spec["window_end_rel"] = float(win_hi)
            if resolved.segments is not None:
                spec["parent_segments_rel"] = list(resolved.segments)
            try:
                all_rows = list(session.v2_aggregate(json.dumps(spec, separators=(",", ":"))))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="expr") from exc

        total_matched = len(all_rows)
        limit = int(cfg["limit"])
        offset = int(cfg["offset"])
        page = all_rows[offset : offset + limit]
        truncated = (offset + len(page)) < total_matched

        payload = v2_ok_payload(
            "aggregate",
            origin,
            {"rows": page},
            total_matched=total_matched,
            returned=len(page),
            truncated=truncated,
        )
        return enforce_response_budget(payload, items_path=("data", "rows"))

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["run_v2_aggregate"]
