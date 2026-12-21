"""Main entrypoint for the Fast BLF Converter headless AI analysis CLI."""
from __future__ import annotations

import argparse
import sys
from typing import Sequence

from cli.cmd_events import run_find_events
from cli.cmd_export import parse_annotations, run_export_report
from cli.cmd_inspect import run_inspect
from cli.cmd_slice import run_slice
from cli.cmd_stats import run_stats_or_eval
from cli.schema import (
    DEFAULT_INSPECT_LIMIT,
    DEFAULT_MAX_EVENTS,
    DEFAULT_SLICE_POINTS,
    ERR_BAD_ARGS,
    ERR_INTERNAL,
    CliError,
    dumps_compact,
)


def _add_common_source_args(parser: argparse.ArgumentParser, *, dbc_required: bool = False) -> None:
    parser.add_argument(
        "--blf",
        action="append",
        required=True,
        metavar="PATH",
        help="Path to BLF/MDF/DAT log file (repeatable).",
    )
    parser.add_argument(
        "--dbc",
        action="append",
        required=dbc_required,
        default=[],
        metavar="[CH:]PATH",
        help="DBC file binding, e.g. 1:bus.dbc or bus.dbc (default channel 1; repeatable).",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print JSON output (default is compact single-line JSON).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fast-blf-cli",
        description="Headless, low-token CAN/BLF/INCA analysis CLI for AI Agents and automation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect",
        help="Inspect log metadata, channels, frame counts, and DBC signals/units/enums.",
    )
    _add_common_source_args(p_inspect, dbc_required=False)
    p_inspect.add_argument(
        "--keyword",
        default="",
        help="Filter signals (case-insensitive, unordered tokens, fuzzy, and * / ? wildcards).",
    )
    p_inspect.add_argument(
        "--only-active",
        action="store_true",
        help="Only return signals belonging to messages with observed frames > 0.",
    )
    p_inspect.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_INSPECT_LIMIT,
        help=f"Maximum signals to return (default {DEFAULT_INSPECT_LIMIT}).",
    )

    for cmd_name, cmd_help, require_expr in (
        ("stats", "Compute scalar statistics (min/max/mean/p95/peak times/delta_y/integral/duration).", False),
        ("eval", "Evaluate a built-in formula expression in Rust and return scalar statistics.", True),
    ):
        p = sub.add_parser(cmd_name, help=cmd_help)
        _add_common_source_args(p, dbc_required=True)
        p.add_argument("--signal", action="append", default=[], help="Signal key or unambiguous signal name (repeatable).")
        p.add_argument("--expr", required=require_expr, default="", help="Built-in formula expression (e.g. 'A*B/1000', 'integral(A)').")
        p.add_argument("--var", action="append", default=[], metavar="NAME=SIGNAL", help="Formula variable binding (e.g. A=Pack_V).")
        p.add_argument("--start", type=float, default=None, help="Window start time (inclusive, in --time-format units).")
        p.add_argument("--end", type=float, default=None, help="Window end time (inclusive, in --time-format units).")
        p.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s"], help="Time axis unit.")
        p.add_argument("--name", default="eval", help="Display name for evaluated formula.")
        p.add_argument("--unit", default="", help="Display unit for evaluated formula.")

    p_ev = sub.add_parser(
        "find-events",
        help="Find threshold-duration windows or discrete state-change transitions in Rust.",
    )
    _add_common_source_args(p_ev, dbc_required=True)
    p_ev.add_argument("--signal", default="", help="Target signal key or unambiguous name.")
    p_ev.add_argument("--condition", default="", help="Threshold expression, e.g. 'Temp > 45'.")
    p_ev.add_argument("--op", default="", choices=["", ">", ">=", "<", "<=", "==", "!=", "change"], help="Comparison operator or 'change'.")
    p_ev.add_argument("--threshold", type=float, default=None, help="Numeric threshold when using --op.")
    p_ev.add_argument("--state-change", action="store_true", help="Detect discrete state transitions on --signal.")
    p_ev.add_argument("--min-duration", type=float, default=0.0, help="Minimum event duration in seconds (default 0.0).")
    p_ev.add_argument("--start", type=float, default=None, help="Window start time (inclusive).")
    p_ev.add_argument("--end", type=float, default=None, help="Window end time (inclusive).")
    p_ev.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s"], help="Time axis unit.")
    p_ev.add_argument("--max-events", type=int, default=DEFAULT_MAX_EVENTS, help=f"Max events returned (default {DEFAULT_MAX_EVENTS}).")

    p_slice = sub.add_parser(
        "slice",
        help="Return a bounded min/max envelope slice for a narrow time window (preserves spikes).",
    )
    _add_common_source_args(p_slice, dbc_required=True)
    p_slice.add_argument("--signal", action="append", required=True, help="Signal key or unambiguous name (repeatable).")
    p_slice.add_argument("--start", type=float, default=None, help="Window start time (inclusive).")
    p_slice.add_argument("--end", type=float, default=None, help="Window end time (inclusive).")
    p_slice.add_argument(
        "--max-points",
        type=int,
        default=DEFAULT_SLICE_POINTS,
        help=f"Maximum envelope buckets to return (default {DEFAULT_SLICE_POINTS}, max 200).",
    )
    p_slice.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s"], help="Time axis unit.")

    p_exp = sub.add_parser(
        "export-report",
        help="Export offline interactive HTML report or Parquet/CSV with AI title, conclusion, and annotations.",
    )
    _add_common_source_args(p_exp, dbc_required=True)
    p_exp.add_argument("--output", required=True, metavar="PATH", help="Output HTML file path or directory for CSV/Parquet.")
    p_exp.add_argument("--format", dest="export_format", default="html", choices=["html", "csv", "parquet"], help="Output format (default html).")
    p_exp.add_argument("--signal", action="append", default=[], help="Optional signal keys/names to include (default all).")
    p_exp.add_argument("--title", default="", help="Report title written into the exported report.")
    p_exp.add_argument("--conclusion", default="", help="AI analysis conclusion written into the report.")
    p_exp.add_argument(
        "--annotation",
        action="append",
        default=[],
        help="Event annotation as JSON object or 'start:end:label[:note]' (repeatable).",
    )
    p_exp.add_argument("--annotations-json", default="", help="JSON array string or path to JSON file of event annotations.")
    p_exp.add_argument("--start", type=float, default=None, help="Optional window start time.")
    p_exp.add_argument("--end", type=float, default=None, help="Optional window end time.")
    p_exp.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"], help="Time axis unit.")
    p_exp.add_argument("--buckets", type=int, default=1200, help="Bucket count for offline HTML report (default 1200).")
    p_exp.add_argument("--resample-hz", type=float, default=None, help="Optional resampling rate (Hz) for CSV/Parquet export.")
    p_exp.add_argument("--merge-messages", action="store_true", help="Merge messages into one wide table (CSV/Parquet).")

    sub.add_parser(
        "mcp",
        help="Start the stdlib JSON-RPC 2.0 MCP server over stdio.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code or 0)

    cmd = getattr(args, "command", None)
    if cmd == "mcp":
        from cli.mcp_server import serve_stdio

        return serve_stdio()
    pretty = bool(getattr(args, "pretty", False))
    try:
        if cmd == "inspect":
            payload = run_inspect(
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                keyword=args.keyword,
                only_active=args.only_active,
                limit=args.limit,
            )
        elif cmd in ("stats", "eval"):
            payload = run_stats_or_eval(
                command=cmd,
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                signals=args.signal,
                expr=args.expr,
                var_specs=args.var,
                start_s=args.start,
                end_s=args.end,
                time_format=args.time_format,
                name=args.name,
                unit=args.unit,
            )
        elif cmd == "find-events":
            payload = run_find_events(
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                signal=args.signal,
                condition=args.condition,
                op=args.op,
                threshold=args.threshold,
                state_change=args.state_change,
                min_duration_s=args.min_duration,
                start_s=args.start,
                end_s=args.end,
                time_format=args.time_format,
                max_events=args.max_events,
            )
        elif cmd == "slice":
            payload = run_slice(
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                signals=args.signal,
                start_s=args.start,
                end_s=args.end,
                max_points=args.max_points,
                time_format=args.time_format,
            )
        elif cmd == "export-report":
            ann = parse_annotations(args.annotation, args.annotations_json)
            payload = run_export_report(
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                output=args.output,
                fmt=args.export_format,
                signals=args.signal or None,
                title=args.title or None,
                conclusion=args.conclusion or None,
                annotations=ann,
                start_s=args.start,
                end_s=args.end,
                time_format=args.time_format,
                buckets=args.buckets,
                resample_hz=args.resample_hz,
                split_by_message=not bool(args.merge_messages),
            )
        else:
            raise CliError(ERR_BAD_ARGS, f"Unknown command: {cmd}")
        sys.stdout.write(dumps_compact(payload, pretty=pretty) + "\n")
        return 0
    except CliError as exc:
        sys.stdout.write(dumps_compact(exc.to_payload(command=cmd), pretty=pretty) + "\n")
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001
        err = CliError(ERR_INTERNAL, str(exc))
        sys.stdout.write(dumps_compact(err.to_payload(command=cmd), pretty=pretty) + "\n")
        return err.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
