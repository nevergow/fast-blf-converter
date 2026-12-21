"""Implementation of headless CLI subcommands: `stats` and `eval` (Roadmap 4.2)."""
from __future__ import annotations

from typing import Any

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_EXPR_ERROR,
    CliError,
    clean_float,
    ok_payload,
    parse_enum_lookup,
)
from cli.session_core import open_native_session, parse_cli_sources, resolve_signal_key
from gui.computed_expr import ComputedSignalSpec, ExprCompileError, build_rust_spec_json


def _parse_var_bindings(var_specs: list[str] | None, info: dict[str, Any]) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for raw in var_specs or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if "=" not in text:
            raise CliError(ERR_BAD_ARGS, f"Invalid --var binding {text!r}; expected NAME=SIGNAL")
        lhs, rhs = text.split("=", 1)
        var_name = lhs.strip()
        if not var_name.isidentifier():
            raise CliError(ERR_BAD_ARGS, f"Invalid variable name {var_name!r} in --var")
        sig = resolve_signal_key(info, rhs.strip())
        bindings[var_name] = str(sig["key"])
    return bindings


def _format_stat_row(raw: dict[str, Any], meta: dict[str, Any] | None) -> dict[str, Any]:
    meta = meta or {}
    enum_vals = meta.get("enum_values") if isinstance(meta.get("enum_values"), dict) else None
    factor = meta.get("factor")
    offset = meta.get("offset")
    row: dict[str, Any] = {
        "key": str(raw.get("key") or ""),
        "name": str(meta.get("signal") or meta.get("name") or raw.get("key") or ""),
        "unit": str(meta.get("unit") or ""),
        "count": int(raw.get("count") or 0),
        "min": clean_float(raw.get("min"), ndigits=6),
        "t_min_val": clean_float(raw.get("t_min_val"), ndigits=6),
        "max": clean_float(raw.get("max"), ndigits=6),
        "t_max_val": clean_float(raw.get("t_max_val"), ndigits=6),
        "mean": clean_float(raw.get("mean"), ndigits=6),
        "p95": clean_float(raw.get("p95"), ndigits=6),
        "first": clean_float(raw.get("first"), ndigits=6),
        "t_first": clean_float(raw.get("t_first"), ndigits=6),
        "last": clean_float(raw.get("last"), ndigits=6),
        "t_last": clean_float(raw.get("t_last"), ndigits=6),
        "delta_y": clean_float(raw.get("delta_y"), ndigits=6),
        "integral": clean_float(raw.get("integral"), ndigits=6),
        "duration_s": clean_float(raw.get("duration_s"), ndigits=6),
    }
    if enum_vals:
        for field in ("min", "max", "first", "last"):
            lbl = parse_enum_lookup(enum_vals, row[field], factor=factor, offset=offset)
            if lbl is not None:
                row[f"{field}_label"] = lbl
    return row


def run_stats_or_eval(
    *,
    command: str,
    blf_paths: list[str],
    dbc_specs: list[str],
    signals: list[str] | None = None,
    expr: str | None = None,
    var_specs: list[str] | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    time_format: str = "relative_s",
    name: str | None = None,
    unit: str | None = None,
) -> dict[str, Any]:
    """Compute scalar statistics on DBC signals and/or built-in formula expressions inside Rust."""
    paths, dbc_map = parse_cli_sources(blf_paths, dbc_specs)
    sig_inputs = [s for s in (signals or []) if str(s or "").strip()]
    expr_str = str(expr or "").strip()
    if not sig_inputs and not expr_str:
        raise CliError(ERR_BAD_ARGS, "Provide at least one --signal or --expr")

    with open_native_session(paths, dbc_map, time_format=time_format) as (session, info):
        catalog_keys = [str(s["key"]) for s in (info.get("signals") or []) if s.get("key")]
        meta_by_key = {str(s["key"]): s for s in (info.get("signals") or []) if s.get("key")}

        target_keys: list[str] = []
        raw_needed: list[str] = []
        for s_ref in sig_inputs:
            resolved = resolve_signal_key(info, s_ref)
            k = str(resolved["key"])
            if k not in target_keys:
                target_keys.append(k)
            if k not in raw_needed:
                raw_needed.append(k)

        computed_meta: dict[str, dict[str, Any]] = {}
        if expr_str:
            var_map = _parse_var_bindings(var_specs, info)
            # Convenience: if --signal was given without explicit --var A/B, bind A, B, ...
            for idx, k in enumerate(target_keys[:6]):
                alias = chr(ord("A") + idx)
                var_map.setdefault(alias, k)
            spec = ComputedSignalSpec(
                name=str(name or "eval"),
                unit=str(unit or ""),
                expr=expr_str,
                vars=var_map,
            )
            try:
                spec_json, ref_keys, missing = build_rust_spec_json(spec, catalog_keys=catalog_keys)
            except ExprCompileError as exc:
                raise CliError(ERR_EXPR_ERROR, str(exc), details={"expr": expr_str}) from exc
            if missing:
                raise CliError(
                    ERR_EXPR_ERROR,
                    f"Formula references unknown signals: {', '.join(missing)}",
                    details={"expr": expr_str, "missing": missing},
                )
            for rk in ref_keys:
                if rk not in raw_needed:
                    raw_needed.append(rk)
            if raw_needed:
                session.add_signals(raw_needed)
            try:
                session.add_computed_signal(spec_json)
            except Exception as exc:  # noqa: BLE001
                raise CliError(ERR_EXPR_ERROR, f"Formula evaluation failed: {exc}", details={"expr": expr_str}) from exc
            computed_meta[spec.key] = {
                "key": spec.key,
                "name": spec.name,
                "unit": spec.unit,
                "expr": expr_str,
            }
            if command == "eval":
                target_keys = [spec.key]
            else:
                target_keys.append(spec.key)
        elif raw_needed:
            session.add_signals(raw_needed)

        raw_rows = session.window_stats(target_keys, start_s, end_s)
        results: list[dict[str, Any]] = []
        for raw in raw_rows:
            k = str(raw.get("key") or "")
            meta = computed_meta.get(k) or meta_by_key.get(k)
            formatted = _format_stat_row(raw, meta)
            if k in computed_meta:
                formatted["expr"] = computed_meta[k]["expr"]
            results.append(formatted)

        window = {
            "time_format": time_format,
            "start": clean_float(start_s, ndigits=6),
            "end": clean_float(end_s, ndigits=6),
            "t_min": clean_float(info.get("t_min"), ndigits=6),
            "t_max": clean_float(info.get("t_max"), ndigits=6),
            "t_min_str": str(info.get("t_min_str") or ""),
            "t_max_str": str(info.get("t_max_str") or ""),
        }
        return ok_payload(command, {"window": window, "results": results})
