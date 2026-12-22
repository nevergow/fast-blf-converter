"""Shared v2.0 PlotSession lifecycle, signal/glob resolution, and origin helpers.

Zero Qt imports. Used by v2 filter (N3), derive (N4), aggregate/detect (N5),
render/export (N6), and pipeline/run (N7).
"""
from __future__ import annotations

import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import fast_blf_core as core

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_DBC_ERROR,
    ERR_EXPR_ERROR,
    ERR_LIMIT_EXCEEDED,
    ERR_SIGNAL_NOT_FOUND,
    CliError,
)
from cli.v2_context import ResolvedContext
from cli.v2_schema import (
    MAX_AST_DEPENDENCIES,
    make_origin,
    map_core_error,
    parse_window_to_relative_s,
)

_MDF_SUFFIXES = {".dat", ".mdf", ".mf4"}
_ROW_AGG_FNS = {"row_min", "row_max", "row_mean", "row_std", "row_sum", "spread"}
_ALLOWED_FNS = {
    "add", "sub", "mul", "div", "mod", "neg",
    "eq", "ne", "lt", "le", "gt", "ge",
    "and", "or", "not",
    "abs", "sqrt", "pow", "log", "exp", "round", "clip", "sign",
    "if", "ifs", "fillna", "is_nan",
    "shift", "diff", "dt", "rate", "cumsum", "cumtrapz",
    "rolling_mean", "rolling_median", "rolling_min", "rolling_max", "rolling_std",
    "row_min", "row_max", "row_mean", "row_std", "row_sum",
    "lowpass", "delay", "log10", "sin", "cos", "tan", "asin", "acos", "atan",
    "floor", "ceil", "atan2", "spread",
}


def _is_mdf_path(path_str: str) -> bool:
    return Path(path_str).suffix.lower() in _MDF_SUFFIXES


def _compile_glob(pattern: str) -> re.Pattern[str]:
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


def extract_origin_from_info(info: dict[str, Any]) -> dict[str, Any]:
    """Build `$defs/TimeOrigin` from `PlotSession.info()`."""
    has_wall = bool(info.get("has_wall_clock"))
    t_min_raw = info.get("t_min_raw")
    if t_min_raw is None:
        t_min_raw = info.get("t_min")
    return make_origin(t_min_raw, has_wall_clock=has_wall)


def compute_effective_window_rel(
    resolved: ResolvedContext,
    origin: dict[str, Any],
) -> tuple[float | None, float | None]:
    """Intersect manifest window (if any) and request window into `(start_rel, end_rel)`."""
    m_lo, m_hi = parse_window_to_relative_s(resolved.manifest_window, origin)
    r_lo, r_hi = parse_window_to_relative_s(resolved.window, origin)

    lo: float | None = m_lo if r_lo is None else (r_lo if m_lo is None else max(m_lo, r_lo))
    hi: float | None = m_hi if r_hi is None else (r_hi if m_hi is None else min(m_hi, r_hi))
    if lo is not None and hi is not None and lo > hi:
        # Disjoint intersection is empty (not an error if both windows were valid separately)
        return lo, hi
    return lo, hi


def resolve_v2_signal_key(
    catalog_signals: list[dict[str, Any]],
    name_or_key: str,
    *,
    alias_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve canonical key, derived alias, or unambiguous short signal name."""
    target = str(name_or_key or "").strip()
    if not target:
        raise CliError(ERR_SIGNAL_NOT_FOUND, "Empty signal identifier")
    if alias_map and target in alias_map:
        target = alias_map[target]

    for s in catalog_signals:
        if str(s.get("key") or "") == target:
            return s

    exact_name = [
        s
        for s in catalog_signals
        if str(s.get("signal") or s.get("name") or "") == target
    ]
    if len(exact_name) == 1:
        return exact_name[0]
    if len(exact_name) > 1:
        candidates = [str(s.get("key")) for s in exact_name[:12]]
        raise CliError(
            ERR_SIGNAL_NOT_FOUND,
            f"Ambiguous signal name {target!r}; specify canonical key",
            details={"signal": target, "candidates": candidates},
        )

    raise CliError(
        ERR_SIGNAL_NOT_FOUND,
        f"Signal not found: {target!r}",
        details={
            "signal": target,
            "available_sample": [str(s.get("key")) for s in catalog_signals[:10]],
        },
    )


def expand_v2_glob(catalog_signals: list[dict[str, Any]], pattern: str) -> list[str]:
    """Expand a `*` / `?` glob pattern against signal names and canonical keys, sorted & deduped."""
    pat = str(pattern or "").strip()
    if not pat or len(pat) > 512:
        raise CliError(ERR_EXPR_ERROR, f"Invalid glob pattern: {pattern!r}")
    rx = _compile_glob(pat)
    matched: list[str] = []
    seen: set[str] = set()
    for s in catalog_signals:
        key = str(s.get("key") or "")
        name = str(s.get("signal") or s.get("name") or "")
        if not key or key in seen:
            continue
        if rx.match(name) or rx.match(key):
            seen.add(key)
            matched.append(key)
    matched.sort()
    if not matched:
        raise CliError(
            ERR_SIGNAL_NOT_FOUND,
            f"Glob pattern {pat!r} matched 0 signals",
            details={"pattern": pat},
        )
    return matched


def resolve_v2_ast(
    ast_node: Any,
    catalog_signals: list[dict[str, Any]],
    *,
    alias_map: dict[str, str] | None = None,
    max_depth: int = 32,
    max_nodes: int = 1024,
) -> tuple[dict[str, Any], set[str]]:
    """Validate a v2 AST, resolve short names / aliases to canonical keys, and expand `glob` inside row_*."""
    deps: set[str] = set()
    node_count = 0

    def _walk(node: Any, depth: int, parent_fn: str | None) -> list[dict[str, Any]]:
        nonlocal node_count
        if depth > max_depth:
            raise CliError(ERR_EXPR_ERROR, f"AST depth exceeds limit ({max_depth})")
        if not isinstance(node, dict):
            raise CliError(ERR_EXPR_ERROR, "AST node must be an object")
        op = node.get("op")
        node_count += 1
        if node_count > max_nodes:
            raise CliError(ERR_EXPR_ERROR, f"AST node count exceeds limit ({max_nodes})")

        if op == "const":
            extra = set(node.keys()) - {"op", "value"}
            if extra or "value" not in node:
                raise CliError(ERR_EXPR_ERROR, "const node requires exact keys {op, value}")
            val = node["value"]
            if val is not None and not isinstance(val, (bool, int, float, str)):
                raise CliError(ERR_EXPR_ERROR, f"Unsupported const value type: {type(val).__name__}")
            if isinstance(val, str) and len(val) > 512:
                raise CliError(ERR_EXPR_ERROR, "const string exceeds 512 chars")
            return [{"op": "const", "value": val}]

        if op == "var":
            extra = set(node.keys()) - {"op", "key"}
            if extra or not isinstance(node.get("key"), str):
                raise CliError(ERR_EXPR_ERROR, "var node requires exact keys {op, key}")
            resolved_sig = resolve_v2_signal_key(catalog_signals, node["key"], alias_map=alias_map)
            canon_key = str(resolved_sig["key"])
            deps.add(canon_key)
            if len(deps) > MAX_AST_DEPENDENCIES:
                raise CliError(
                    ERR_LIMIT_EXCEEDED,
                    f"AST dependency count exceeds limit ({MAX_AST_DEPENDENCIES})",
                    details={"max_dependencies": MAX_AST_DEPENDENCIES},
                )
            return [{"op": "var", "key": canon_key}]

        if op == "glob":
            extra = set(node.keys()) - {"op", "pattern"}
            if extra or not isinstance(node.get("pattern"), str):
                raise CliError(ERR_EXPR_ERROR, "glob node requires exact keys {op, pattern}")
            if parent_fn not in _ROW_AGG_FNS:
                raise CliError(
                    ERR_EXPR_ERROR,
                    f"glob node is only allowed inside cross-column aggregations ({sorted(_ROW_AGG_FNS)})",
                )
            expanded_keys = expand_v2_glob(catalog_signals, node["pattern"])
            for k in expanded_keys:
                deps.add(k)
            if len(deps) > MAX_AST_DEPENDENCIES:
                raise CliError(
                    ERR_LIMIT_EXCEEDED,
                    f"Expanded glob dependencies ({len(deps)}) exceed limit ({MAX_AST_DEPENDENCIES})",
                    details={"count": len(deps), "max_dependencies": MAX_AST_DEPENDENCIES},
                )
            node_count += max(0, len(expanded_keys) - 1)
            if node_count > max_nodes:
                raise CliError(ERR_EXPR_ERROR, f"Expanded AST node count exceeds limit ({max_nodes})")
            return [{"op": "var", "key": k} for k in expanded_keys]

        if op == "call":
            extra = set(node.keys()) - {"op", "fn", "args"}
            fn_name = node.get("fn")
            args = node.get("args")
            if extra or not isinstance(fn_name, str) or not isinstance(args, list):
                raise CliError(ERR_EXPR_ERROR, "call node requires exact keys {op, fn, args}")
            if fn_name not in _ALLOWED_FNS:
                raise CliError(ERR_EXPR_ERROR, f"Disallowed v2 function: {fn_name!r}")
            if len(args) > 256:
                raise CliError(ERR_LIMIT_EXCEEDED, "Function argument count exceeds 256")
            new_args: list[dict[str, Any]] = []
            seen_row_vars: set[str] = set()
            for arg in args:
                expanded_list = _walk(arg, depth + 1, fn_name)
                for item in expanded_list:
                    if fn_name in _ROW_AGG_FNS and item.get("op") == "var":
                        k = str(item["key"])
                        if k in seen_row_vars:
                            continue
                        seen_row_vars.add(k)
                    new_args.append(item)
            if len(new_args) > 256:
                raise CliError(ERR_LIMIT_EXCEEDED, "Expanded function argument count exceeds 256")
            return [{"op": "call", "fn": fn_name, "args": new_args}]

        raise CliError(ERR_EXPR_ERROR, f"Unknown AST op: {op!r}")

    out_list = _walk(ast_node, 1, None)
    return out_list[0], deps


def validate_v2_alignment_obj(
    alignment: Any,
    catalog_signals: list[dict[str, Any]],
    *,
    alias_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate `$defs/Alignment` and resolve trigger key to canonical key."""
    if alignment is None:
        return {"mode": "union"}
    if not isinstance(alignment, dict):
        raise CliError(ERR_BAD_ARGS, "alignment must be an object")
    mode = alignment.get("mode")
    if mode not in ("union", "trigger", "fixed"):
        raise CliError(ERR_BAD_ARGS, f"Invalid alignment.mode {mode!r}; expected union/trigger/fixed")
    max_gap = alignment.get("max_gap_s")
    if max_gap is not None:
        if isinstance(max_gap, bool) or not isinstance(max_gap, (int, float)) or float(max_gap) <= 0:
            raise CliError(ERR_BAD_ARGS, "alignment.max_gap_s must be a positive finite number or null")

    if mode == "union":
        extra = set(alignment.keys()) - {"mode", "max_gap_s"}
        if extra:
            raise CliError(ERR_BAD_ARGS, f"Unexpected keys in union alignment: {sorted(extra)}")
        out: dict[str, Any] = {"mode": "union"}
    elif mode == "trigger":
        extra = set(alignment.keys()) - {"mode", "key", "max_gap_s"}
        if extra or not isinstance(alignment.get("key"), str):
            raise CliError(ERR_BAD_ARGS, "trigger alignment requires 'key'")
        resolved = resolve_v2_signal_key(catalog_signals, alignment["key"], alias_map=alias_map)
        out = {"mode": "trigger", "key": str(resolved["key"])}
    else:
        extra = set(alignment.keys()) - {"mode", "hz", "max_gap_s"}
        hz = alignment.get("hz")
        if extra or isinstance(hz, bool) or not isinstance(hz, (int, float)) or not (0.0 < float(hz) <= 10000.0):
            raise CliError(ERR_BAD_ARGS, "fixed alignment requires 0 < hz <= 10000")
        out = {"mode": "fixed", "hz": float(hz)}

    if max_gap is not None:
        out["max_gap_s"] = float(max_gap)
    return out


@contextmanager
def open_v2_session(
    resolved: ResolvedContext,
    *,
    cache_dir: str | None = None,
) -> Iterator[tuple[Any, dict[str, Any], dict[str, Any]]]:
    """Open a real native `PlotSession` for a `ResolvedContext` (supporting BLF+DBC and MDF).

    Yields `(session, info_dict, origin_dict)`.
    """
    has_mdf = any(_is_mdf_path(p) for p in resolved.blf_paths)
    if not resolved.dbc_by_channel and not has_mdf:
        raise CliError(
            ERR_DBC_ERROR,
            "At least one DBC binding is required for BLF signal evaluation",
        )
    tmp_ctx = tempfile.TemporaryDirectory(prefix="fblf_v2_") if not cache_dir else None
    actual_cache = cache_dir or tmp_ctx.name  # type: ignore[union-attr]
    cfg = {
        "blf_paths": list(resolved.blf_paths),
        "dbc_by_channel": {int(k): str(v) for k, v in resolved.dbc_by_channel.items()},
        "selected": {},
        "time_format": "relative_s",
        "cache_dir": str(actual_cache),
    }
    session = None
    try:
        try:
            session = core.open_plot_session(cfg)
            info = session.info()
            raw_origin = session.v2_origin()
        except Exception as exc:  # noqa: BLE001
            raise map_core_error(exc, stage="source") from exc
        origin = make_origin(
            raw_origin.get("unix_s"),
            has_wall_clock=bool(raw_origin.get("has_wall_clock")),
        )
        yield session, info, origin
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


__all__ = [
    "compute_effective_window_rel",
    "expand_v2_glob",
    "extract_origin_from_info",
    "open_v2_session",
    "resolve_v2_ast",
    "resolve_v2_signal_key",
    "validate_v2_alignment_obj",
]
