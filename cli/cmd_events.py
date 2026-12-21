"""Implementation of headless CLI subcommand: `find-events` (Roadmap 4.3)."""
from __future__ import annotations

import re
from typing import Any

from cli.schema import (
    DEFAULT_MAX_EVENTS,
    ERR_BAD_ARGS,
    MAX_EVENTS_CAP,
    CliError,
    clean_float,
    ok_payload,
    parse_enum_lookup,
)
from cli.session_core import open_native_session, parse_cli_sources, resolve_signal_key

_COND_RE = re.compile(r"^\s*(.+?)\s*(>=|<=|!=|==|>|<)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_VALID_OPS = {">", ">=", "<", "<=", "==", "!=", "change"}


def parse_condition(condition: str) -> tuple[str, str, float]:
    m = _COND_RE.match(str(condition or ""))
    if not m:
        raise CliError(
            ERR_BAD_ARGS,
            f"Invalid --condition {condition!r}; expected e.g. 'Signal > 45' or use --signal/--op/--threshold",
        )
    sig_ref, op, num_str = m.group(1).strip(), m.group(2), m.group(3)
    return sig_ref, op, float(num_str)


def run_find_events(
    *,
    blf_paths: list[str],
    dbc_specs: list[str],
    signal: str | None = None,
    condition: str | None = None,
    op: str | None = None,
    threshold: float | None = None,
    state_change: bool = False,
    min_duration_s: float = 0.0,
    start_s: float | None = None,
    end_s: float | None = None,
    time_format: str = "relative_s",
    max_events: int = DEFAULT_MAX_EVENTS,
) -> dict[str, Any]:
    """Scan threshold-duration or state-change events in Rust and return compact event windows."""
    paths, dbc_map = parse_cli_sources(blf_paths, dbc_specs)

    sig_ref = str(signal or "").strip()
    eff_op = str(op or "").strip()
    eff_thr = threshold

    if condition and str(condition).strip():
        c_sig, c_op, c_thr = parse_condition(condition)
        sig_ref = sig_ref or c_sig
        eff_op = c_op
        eff_thr = c_thr
    elif state_change or eff_op == "change":
        eff_op = "change"
        eff_thr = None
    else:
        if eff_op not in _VALID_OPS or eff_thr is None:
            raise CliError(
                ERR_BAD_ARGS,
                "Provide --condition 'Signal > 45', or (--signal + --op + --threshold), or (--signal + --state-change)",
            )

    if not sig_ref:
        raise CliError(ERR_BAD_ARGS, "Target --signal is required")
    cap = max(1, min(MAX_EVENTS_CAP, int(max_events or DEFAULT_MAX_EVENTS)))
    min_dur = max(0.0, float(min_duration_s or 0.0))

    with open_native_session(paths, dbc_map, time_format=time_format) as (session, info):
        sig_meta = resolve_signal_key(info, sig_ref)
        key = str(sig_meta["key"])
        session.add_signals([key])
        res = session.find_events(key, eff_op, eff_thr, min_dur, start_s, end_s, cap)

        enum_vals = sig_meta.get("enum_values") if isinstance(sig_meta.get("enum_values"), dict) else None
        factor = sig_meta.get("factor")
        offset = sig_meta.get("offset")

        events_out: list[dict[str, Any]] = []
        for ev in (res.get("events") or []):
            item: dict[str, Any] = {
                "start": clean_float(ev.get("start"), ndigits=6),
                "end": clean_float(ev.get("end"), ndigits=6),
                "duration": clean_float(ev.get("duration"), ndigits=6),
                "peak": clean_float(ev.get("peak"), ndigits=6),
                "peak_time": clean_float(ev.get("peak_time"), ndigits=6),
                "samples": int(ev.get("samples") or 0),
            }
            if "from_value" in ev:
                item["from_value"] = clean_float(ev.get("from_value"), ndigits=6)
                item["to_value"] = clean_float(ev.get("to_value"), ndigits=6)
            if enum_vals:
                pl = parse_enum_lookup(enum_vals, item["peak"], factor=factor, offset=offset)
                if pl is not None:
                    item["peak_label"] = pl
                if "from_value" in item:
                    fl = parse_enum_lookup(enum_vals, item["from_value"], factor=factor, offset=offset)
                    tl = parse_enum_lookup(enum_vals, item["to_value"], factor=factor, offset=offset)
                    if fl is not None:
                        item["from_label"] = fl
                    if tl is not None:
                        item["to_label"] = tl
            events_out.append(item)

        return ok_payload(
            "find-events",
            {
                "signal": {
                    "key": key,
                    "name": str(sig_meta.get("signal") or key),
                    "unit": str(sig_meta.get("unit") or ""),
                },
                "query": {
                    "op": eff_op,
                    "threshold": clean_float(eff_thr, ndigits=6),
                    "min_duration_s": clean_float(min_dur, ndigits=6),
                    "start": clean_float(start_s, ndigits=6),
                    "end": clean_float(end_s, ndigits=6),
                    "time_format": time_format,
                    "max_events": cap,
                },
                "total_matched": int(res.get("total_matched") or 0),
                "returned": len(events_out),
                "truncated": bool(res.get("truncated")),
                "events": events_out,
            },
        )
