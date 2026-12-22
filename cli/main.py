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
from cli.toolbox_service import invoke_toolbox, list_toolbox_plugins
from cli.v2_expr_parse import parse_v2_expr_text
from cli.v2_schema import SCHEMA_VERSION_V2, V2_COMMANDS, v2_error_payload
from cli.v2_service import execute_v2_request, load_v2_request_json

_V2_ONLY_COMMANDS = {"filter", "derive", "aggregate", "detect", "render", "export", "run"}


class _ArgParseError(Exception):
    """Raised in v2 CLI mode so argument parse errors emit structured v2 JSON."""


class _CliArgumentParser(argparse.ArgumentParser):
    _raise_on_error: bool = False

    def error(self, message: str) -> None:  # type: ignore[override]
        if self._raise_on_error:
            raise _ArgParseError(message)
        super().error(message)


def _set_parser_raise_mode(parser: argparse.ArgumentParser, enabled: bool) -> None:
    if isinstance(parser, _CliArgumentParser):
        parser._raise_on_error = enabled
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub_p in action.choices.values():
                _set_parser_raise_mode(sub_p, enabled)


def _detect_v2_argv(argv: Sequence[str]) -> tuple[bool, str | None]:
    tokens = list(argv)
    if "-h" in tokens or "--help" in tokens:
        return False, None
    cmd_hint: str | None = None
    for tok in tokens:
        if not tok.startswith("-"):
            if tok == "pipeline":
                cmd_hint = "run"
            elif tok in V2_COMMANDS:
                cmd_hint = tok
            break
    is_v2 = cmd_hint in _V2_ONLY_COMMANDS
    for idx, tok in enumerate(tokens):
        if tok == "--schema-version" and idx + 1 < len(tokens) and tokens[idx + 1] == SCHEMA_VERSION_V2:
            is_v2 = True
        elif tok == f"--schema-version={SCHEMA_VERSION_V2}":
            is_v2 = True
        elif tok == "--request" or tok.startswith("--request="):
            is_v2 = True
    return is_v2, cmd_hint


def _parse_v2_dbc_raw_map(specs: list[str] | None) -> dict[str, str]:
    """Parse repeatable `[CH:]PATH` CLI args into `$defs/Source.dbc_by_channel` string map."""
    out: dict[str, str] = {}
    for raw in specs or []:
        text = str(raw or "").strip()
        if not text:
            continue
        ch_str = "1"
        path_str = text
        if ":" in text:
            left, right = text.split(":", 1)
            if left.strip().isdigit() and right.strip():
                ch_str = str(int(left.strip()))
                path_str = right.strip()
        out[ch_str] = path_str
    return out


def _add_common_source_args(
    parser: argparse.ArgumentParser,
    *,
    dbc_required: bool = False,
    blf_required: bool = True,
) -> None:
    parser.add_argument(
        "--blf",
        action="append",
        required=blf_required,
        default=[],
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


def _add_v2_envelope_args(parser: argparse.ArgumentParser, *, default_version: str = "1.0") -> None:
    parser.add_argument(
        "--schema-version",
        default=default_version,
        choices=["1.0", "2.0"],
        help=f"Output/request schema version (default {default_version}).",
    )
    parser.add_argument(
        "--request",
        default="",
        metavar="PATH|-",
        help="Load v2.0 JSON request from file path or '-' for stdin (mutually exclusive with individual flags).",
    )
    parser.add_argument(
        "--workspace",
        default="",
        metavar="DIR",
        help="Workspace directory for v2.0 context manifests and artifacts (default ./.fblf-ai).",
    )
    parser.add_argument(
        "--ref-id",
        default="",
        help="Persisted v2.0 context reference ID (must be paired with --ref-path).",
    )
    parser.add_argument(
        "--ref-path",
        default="",
        help="Persisted v2.0 context manifest path (must be paired with --ref-id).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _CliArgumentParser(
        prog="fast-blf-cli",
        description="Headless, low-token CAN/BLF/INCA analysis CLI for AI Agents and automation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect",
        help="Inspect log metadata, channels, frame counts, and DBC signals/units/enums.",
    )
    _add_common_source_args(p_inspect, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_inspect, default_version="1.0")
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
        "--has-data",
        action="store_true",
        help="[v2.0] Filter to signals whose message has observed frames > 0.",
    )
    p_inspect.add_argument(
        "--regex",
        default="",
        help="[v2.0] Filter signals by safe linear-time Rust regex on name or canonical key.",
    )
    p_inspect.add_argument(
        "--glob",
        default="",
        help="[v2.0] Filter signals by * / ? glob pattern on name or canonical key.",
    )
    p_inspect.add_argument(
        "--query",
        default="",
        help="[v2.0] Filter signals by fuzzy keyword query (name, message, frame_id, unit).",
    )
    p_inspect.add_argument(
        "--message",
        default="",
        help="[v2.0] Filter signals by exact message name.",
    )
    p_inspect.add_argument(
        "--fields",
        action="append",
        default=[],
        help="[v2.0] Signal fields to include (comma-separated or repeatable; default name,unit,message).",
    )
    p_inspect.add_argument(
        "--limit",
        type=int,
        default=None,
        help=f"Maximum entries/signals to return (v1 default {DEFAULT_INSPECT_LIMIT}, v2 default 30, max 200).",
    )
    p_inspect.add_argument(
        "--offset",
        type=int,
        default=None,
        help="[v2.0] Pagination offset (default 0).",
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

    p_flt = sub.add_parser(
        "filter",
        help="[v2.0] Filter precise time segments using window and declarative AST/condition.",
    )
    _add_common_source_args(p_flt, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_flt, default_version="2.0")
    p_flt.add_argument("--condition", default="", help="Restricted filter condition text, e.g. 'Current > 10 and BMS_Mode == \"Drive\"'.")
    p_flt.add_argument("--signal", action="append", default=[], help="Explicit signal key or unambiguous name (repeatable).")
    p_flt.add_argument("--start", default=None, help="Window start (number or absolute timestamp string).")
    p_flt.add_argument("--end", default=None, help="Window end (number or absolute timestamp string).")
    p_flt.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"], help="Window time format.")
    p_flt.add_argument("--align", default="union", choices=["union", "trigger", "fixed"], help="Alignment mode (default union).")
    p_flt.add_argument("--trigger", default="", help="Trigger signal key/name when --align trigger.")
    p_flt.add_argument("--hz", type=float, default=None, help="Resampling Hz when --align fixed.")
    p_flt.add_argument("--max-gap", type=float, default=None, help="Optional max ZOH hold duration in seconds.")
    p_flt.add_argument("--limit", type=int, default=None, help="Max segments returned (default 50, max 200).")
    p_flt.add_argument("--offset", type=int, default=None, help="Pagination offset (default 0).")

    p_drv = sub.add_parser(
        "derive",
        help="[v2.0] Derive named computed signals using the Excel-like declarative v2 formula engine.",
    )
    _add_common_source_args(p_drv, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_drv, default_version="2.0")
    p_drv.add_argument(
        "--def",
        dest="definitions",
        action="append",
        default=[],
        metavar="ID=EXPR",
        help="Derived signal definition `ID=EXPR` (repeatable; pair optional --unit in order).",
    )
    p_drv.add_argument("--unit", action="append", default=[], help="Unit for corresponding --def (repeatable).")
    p_drv.add_argument("--start", default=None, help="Window start.")
    p_drv.add_argument("--end", default=None, help="Window end.")
    p_drv.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"])
    p_drv.add_argument("--align", default="union", choices=["union", "trigger", "fixed"])
    p_drv.add_argument("--trigger", default="", help="Trigger signal key/name when --align trigger.")
    p_drv.add_argument("--hz", type=float, default=None, help="Fixed Hz when --align fixed.")
    p_drv.add_argument("--max-gap", type=float, default=None, help="Optional max ZOH hold duration in seconds.")

    p_agg = sub.add_parser(
        "aggregate",
        help="[v2.0] Compute exact scalar/grouped statistics (min/max/mean/std/quantile/trapz/duration_where/argmin/argmax).",
    )
    _add_common_source_args(p_agg, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_agg, default_version="2.0")
    p_agg.add_argument("--signal", action="append", default=[], help="Target signal key or unambiguous name (repeatable).")
    p_agg.add_argument(
        "--metric",
        action="append",
        default=[],
        metavar="ID:OP[:ARG]",
        help="Metric spec, e.g. peak:max, p95:quantile:0.95, energy:trapz, hi_dur:duration_where:Current>10 (repeatable).",
    )
    p_agg.add_argument("--group-by-bucket", default="", help="Group by fixed time bucket width (e.g. '10s', '500ms').")
    p_agg.add_argument("--group-by-enum", default="", help="Group by DBC enum signal key/name.")
    p_agg.add_argument("--start", default=None, help="Window start.")
    p_agg.add_argument("--end", default=None, help="Window end.")
    p_agg.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"])
    p_agg.add_argument("--align", default="union", choices=["union", "trigger", "fixed"])
    p_agg.add_argument("--trigger", default="")
    p_agg.add_argument("--hz", type=float, default=None)
    p_agg.add_argument("--max-gap", type=float, default=None)
    p_agg.add_argument("--limit", type=int, default=None)
    p_agg.add_argument("--offset", type=int, default=None)

    p_det = sub.add_parser(
        "detect",
        help="[v2.0] Detect threshold-duration, state_change, or slope/edge events.",
    )
    _add_common_source_args(p_det, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_det, default_version="2.0")
    p_det.add_argument("--signal", default="", help="Target signal key or unambiguous name.")
    p_det.add_argument("--mode", default="threshold", choices=["threshold", "state_change", "edge"])
    p_det.add_argument("--op", default="", choices=["", "gt", "ge", "lt", "le", "eq", "ne"])
    p_det.add_argument("--threshold", type=float, default=None)
    p_det.add_argument("--direction", default="", choices=["", "rise", "fall", "either"])
    p_det.add_argument("--slope-threshold", type=float, default=None)
    p_det.add_argument("--min-duration", type=float, default=0.0)
    p_det.add_argument("--start", default=None)
    p_det.add_argument("--end", default=None)
    p_det.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"])
    p_det.add_argument("--limit", type=int, default=None)
    p_det.add_argument("--offset", type=int, default=None)

    p_rnd = sub.add_parser(
        "render",
        help="[v2.0] Render headless offscreen PNG triage plot using min/max pyramids (zero Qt dependency).",
    )
    _add_common_source_args(p_rnd, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_rnd, default_version="2.0")
    p_rnd.add_argument("--signal", action="append", default=[], help="Target signal key/name (repeatable, <= 16).")
    p_rnd.add_argument("--width", type=int, default=1200)
    p_rnd.add_argument("--height", type=int, default=600)
    p_rnd.add_argument("--output", default="", help="Optional output PNG file path.")
    p_rnd.add_argument("--start", default=None)
    p_rnd.add_argument("--end", default=None)
    p_rnd.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"])
    p_rnd.add_argument("--annotation", action="append", default=[], help="Event highlight 'start:end:label[:note]' or JSON.")

    p_v2exp = sub.add_parser(
        "export",
        help="[v2.0] Export summary, min/max envelope, exact Parquet/CSV subset, or offline HTML report.",
    )
    _add_common_source_args(p_v2exp, dbc_required=False, blf_required=False)
    _add_v2_envelope_args(p_v2exp, default_version="2.0")
    p_v2exp.add_argument("--format", dest="v2_export_format", default="summary", choices=["summary", "envelope", "parquet", "csv", "html"])
    p_v2exp.add_argument("--signal", action="append", default=[], help="Target signal key/name (repeatable, <= 32).")
    p_v2exp.add_argument("--output", default="", help="Output path (required for parquet/csv/html).")
    p_v2exp.add_argument("--max-points", type=int, default=80)
    p_v2exp.add_argument("--max-rows", type=int, default=1_000_000)
    p_v2exp.add_argument("--resample-hz", type=float, default=None)
    p_v2exp.add_argument("--merge-messages", action="store_true")
    p_v2exp.add_argument("--title", default="")
    p_v2exp.add_argument("--conclusion", default="")
    p_v2exp.add_argument("--annotation", action="append", default=[])
    p_v2exp.add_argument("--start", default=None)
    p_v2exp.add_argument("--end", default=None)
    p_v2exp.add_argument("--time-format", default="relative_s", choices=["relative_s", "relative_ms", "unix_s", "absolute"])

    p_run = sub.add_parser(
        "run",
        aliases=["pipeline"],
        help="[v2.0] Execute a multi-step JSON DSL pipeline in a single shared PlotSession.",
    )
    _add_v2_envelope_args(p_run, default_version="2.0")

    p_tb = sub.add_parser(
        "toolbox",
        help="[Toolbox v1.0] List or invoke trusted standardized Toolbox calculation plugins.",
    )
    tb_sub = p_tb.add_subparsers(dest="toolbox_action", required=True)
    p_tb_list = tb_sub.add_parser("list", help="List registered Toolbox plugins and parameter schemas.")
    p_tb_list.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    p_tb_run = tb_sub.add_parser("run", help="Run a registered Toolbox plugin from a JSON Input request.")
    p_tb_run.add_argument("--request", required=True, help="Path to Toolbox v1.0 Input JSON file (or '-' for stdin).")
    p_tb_run.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")

    sub.add_parser(
        "mcp",
        help="Start the stdlib JSON-RPC 2.0 MCP server over stdio.",
    )
    return parser


def _build_v2_context_from_args(args: argparse.Namespace) -> dict[str, object]:
    ref_id = str(getattr(args, "ref_id", "") or "").strip()
    ref_path = str(getattr(args, "ref_path", "") or "").strip()
    blf_list = list(getattr(args, "blf", None) or [])
    dbc_list = list(getattr(args, "dbc", None) or [])
    if ref_id or ref_path:
        if not (ref_id and ref_path):
            raise CliError(ERR_BAD_ARGS, "Both --ref-id and --ref-path must be provided together")
        if blf_list or dbc_list:
            raise CliError(ERR_BAD_ARGS, "Cannot combine --ref-id/--ref-path with --blf/--dbc")
        return {"ref": {"id": ref_id, "path": ref_path}}
    if not blf_list:
        raise CliError(ERR_BAD_ARGS, "At least one --blf path (or --ref-id/--ref-path) is required")
    return {
        "source": {
            "blf_paths": blf_list,
            "dbc_by_channel": _parse_v2_dbc_raw_map(dbc_list),
        }
    }


def _build_v2_window_from_args(args: argparse.Namespace) -> dict[str, object] | None:
    raw_start = getattr(args, "start", None)
    raw_end = getattr(args, "end", None)
    tf = str(getattr(args, "time_format", "relative_s") or "relative_s")
    if raw_start is None and raw_end is None:
        return None
    win: dict[str, object] = {"time_format": tf}
    for name, val in (("start", raw_start), ("end", raw_end)):
        if val is None:
            continue
        if tf == "absolute":
            win[name] = str(val)
        else:
            try:
                win[name] = float(val)
            except (TypeError, ValueError) as exc:
                raise CliError(ERR_BAD_ARGS, f"--{name} must be numeric for --time-format {tf}") from exc
    return win


def _build_v2_alignment_from_args(args: argparse.Namespace) -> dict[str, object] | None:
    mode = str(getattr(args, "align", "union") or "union")
    max_gap = getattr(args, "max_gap", None)
    trigger = str(getattr(args, "trigger", "") or "").strip()
    hz = getattr(args, "hz", None)
    if mode == "union" and max_gap is None and not trigger and hz is None:
        return None
    out: dict[str, object] = {"mode": mode}
    if mode == "trigger":
        out["key"] = trigger
    elif mode == "fixed":
        out["hz"] = hz
    if max_gap is not None:
        out["max_gap_s"] = max_gap
    return out


def _build_v2_filter_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        conflict = any(
            [
                bool(args.blf),
                bool(args.dbc),
                bool(args.ref_id),
                bool(args.ref_path),
                bool(args.condition),
                bool(args.signal),
                args.start is not None,
                args.end is not None,
                args.align != "union",
                bool(args.trigger),
                args.hz is not None,
                args.max_gap is not None,
                args.limit is not None,
                args.offset is not None,
            ]
        )
        if conflict:
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "filter":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'filter', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req

    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    params: dict[str, object] = {}
    if args.condition:
        params["condition"] = parse_v2_expr_text(args.condition)
    if args.signal:
        params["signals"] = list(args.signal)
    align = _build_v2_alignment_from_args(args)
    if align is not None:
        params["alignment"] = align
    if args.limit is not None:
        params["limit"] = args.limit
    if args.offset is not None:
        params["offset"] = args.offset
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "filter",
        "context": ctx,
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _build_v2_derive_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        conflict = any(
            [
                bool(args.blf),
                bool(args.dbc),
                bool(args.ref_id),
                bool(args.ref_path),
                bool(args.definitions),
                bool(args.unit),
                args.start is not None,
                args.end is not None,
                args.align != "union",
                bool(args.trigger),
                args.hz is not None,
                args.max_gap is not None,
            ]
        )
        if conflict:
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "derive":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'derive', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req

    if not args.definitions:
        raise CliError(ERR_BAD_ARGS, "At least one --def ID=EXPR (or --request) is required")
    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    align = _build_v2_alignment_from_args(args)
    units = list(args.unit or [])
    defs_out: list[dict[str, object]] = []
    for idx, raw_def in enumerate(args.definitions):
        if "=" not in raw_def:
            raise CliError(ERR_BAD_ARGS, f"Invalid --def {raw_def!r}; expected ID=EXPR")
        did, expr_txt = raw_def.split("=", 1)
        did = did.strip()
        item: dict[str, object] = {
            "id": did,
            "unit": units[idx] if idx < len(units) else "",
            "ast": parse_v2_expr_text(expr_txt),
        }
        if align is not None:
            item["alignment"] = align
        defs_out.append(item)
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "derive",
        "context": ctx,
        "params": {"definitions": defs_out},
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _parse_cli_metric_spec(raw: str) -> dict[str, object]:
    parts = str(raw or "").split(":", 2)
    if len(parts) < 2:
        raise CliError(ERR_BAD_ARGS, f"Invalid --metric {raw!r}; expected ID:OP[:ARG]")
    mid = parts[0].strip()
    op = parts[1].strip()
    arg = parts[2].strip() if len(parts) == 3 else ""
    item: dict[str, object] = {"id": mid, "op": op}
    if op == "quantile":
        if not arg:
            raise CliError(ERR_BAD_ARGS, f"quantile metric {mid!r} requires ':q' (e.g. p95:quantile:0.95)")
        try:
            item["q"] = float(arg)
        except ValueError as exc:
            raise CliError(ERR_BAD_ARGS, f"Invalid quantile value {arg!r}") from exc
    elif op == "duration_where":
        if not arg:
            raise CliError(ERR_BAD_ARGS, f"duration_where metric {mid!r} requires ':CONDITION'")
        item["condition"] = parse_v2_expr_text(arg)
    return item


def _build_v2_aggregate_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        conflict = any([
            bool(args.blf), bool(args.dbc), bool(args.ref_id), bool(args.ref_path),
            bool(args.signal), bool(args.metric), bool(args.group_by_bucket), bool(args.group_by_enum),
            args.start is not None, args.end is not None, args.limit is not None, args.offset is not None,
        ])
        if conflict:
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "aggregate":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'aggregate', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req

    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    metrics = [_parse_cli_metric_spec(m) for m in (args.metric or [])]
    if not metrics:
        metrics = [
            {"id": "min", "op": "min"},
            {"id": "max", "op": "max"},
            {"id": "mean", "op": "mean"},
        ]
    params: dict[str, object] = {"signals": list(args.signal or []), "metrics": metrics}
    if args.group_by_bucket and args.group_by_enum:
        raise CliError(ERR_BAD_ARGS, "Cannot specify both --group-by-bucket and --group-by-enum")
    if args.group_by_bucket:
        params["group_by"] = {"mode": "time_bucket", "width": args.group_by_bucket}
    elif args.group_by_enum:
        params["group_by"] = {"mode": "enum", "signal": args.group_by_enum}
    align = _build_v2_alignment_from_args(args)
    if align is not None:
        params["alignment"] = align
    if args.limit is not None:
        params["limit"] = args.limit
    if args.offset is not None:
        params["offset"] = args.offset
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "aggregate",
        "context": ctx,
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _build_v2_detect_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        conflict = any([
            bool(args.blf), bool(args.dbc), bool(args.ref_id), bool(args.ref_path),
            bool(args.signal), bool(args.op), args.threshold is not None,
            bool(args.direction), args.slope_threshold is not None,
            args.start is not None, args.end is not None, args.limit is not None, args.offset is not None,
        ])
        if conflict:
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "detect":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'detect', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req

    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    params: dict[str, object] = {
        "signal": args.signal,
        "mode": args.mode,
        "min_duration": args.min_duration,
    }
    if args.mode == "threshold":
        if args.op:
            params["op"] = args.op
        if args.threshold is not None:
            params["threshold"] = args.threshold
    elif args.mode == "edge":
        if args.direction:
            params["direction"] = args.direction
        if args.slope_threshold is not None:
            params["slope_threshold"] = args.slope_threshold
    if args.limit is not None:
        params["limit"] = args.limit
    if args.offset is not None:
        params["offset"] = args.offset
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "detect",
        "context": ctx,
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _build_v2_render_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        if any([bool(args.blf), bool(args.dbc), bool(args.ref_id), bool(args.ref_path), bool(args.signal), bool(args.output)]):
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "render":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'render', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req
    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    params: dict[str, object] = {
        "signals": list(args.signal or []),
        "width": args.width,
        "height": args.height,
    }
    if args.output:
        params["output"] = args.output
    if args.annotation:
        anns = parse_annotations(args.annotation, "")
        params["annotations"] = [
            {"start": a["start"], "end": a["end"], "label": a["label"], **({"note": a["note"]} if a.get("note") else {})}
            for a in anns
        ]
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "render",
        "context": ctx,
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _build_v2_export_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        if any([bool(args.blf), bool(args.dbc), bool(args.ref_id), bool(args.ref_path), bool(args.signal), bool(args.output)]):
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual CLI flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "export":
            raise CliError(ERR_BAD_ARGS, f"Request command mismatch: expected 'export', got {req.get('command')!r}")
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req
    ctx = _build_v2_context_from_args(args)
    win = _build_v2_window_from_args(args)
    if win is not None:
        ctx["window"] = win
    params: dict[str, object] = {
        "format": args.v2_export_format,
        "signals": list(args.signal or []),
        "max_points": args.max_points,
        "max_rows": args.max_rows,
        "split_by_message": not bool(args.merge_messages),
    }
    if args.output:
        params["output"] = args.output
    if args.resample_hz is not None:
        params["resample_hz"] = args.resample_hz
    if args.title:
        params["title"] = args.title
    if args.conclusion:
        params["conclusion"] = args.conclusion
    if args.annotation:
        anns = parse_annotations(args.annotation, "")
        params["annotations"] = [
            {"start": a["start"], "end": a["end"], "label": a["label"], **({"note": a["note"]} if a.get("note") else {})}
            for a in anns
        ]
    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "export",
        "context": ctx,
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def _build_v2_inspect_request(args: argparse.Namespace) -> dict[str, object]:
    if args.request:
        conflict = any(
            [
                bool(args.blf),
                bool(args.dbc),
                bool(args.ref_id),
                bool(args.ref_path),
                bool(args.has_data),
                bool(args.only_active),
                bool(args.regex),
                bool(args.glob),
                bool(args.query),
                bool(args.keyword),
                bool(args.message),
                bool(args.fields),
                args.limit is not None,
                args.offset is not None,
            ]
        )
        if conflict:
            raise CliError(ERR_BAD_ARGS, "--request cannot be combined with individual source/filter flags")
        req = load_v2_request_json(args.request)
        if req.get("command") != "inspect":
            raise CliError(
                ERR_BAD_ARGS,
                f"Request command mismatch: expected 'inspect', got {req.get('command')!r}",
            )
        if args.workspace and "workspace" not in req:
            req["workspace"] = args.workspace
        return req

    params: dict[str, object] = {}
    if args.has_data or args.only_active:
        params["has_data"] = True
    if args.regex:
        params["regex"] = args.regex
    if args.glob:
        params["glob"] = args.glob
    query_val = args.query or args.keyword
    if query_val:
        params["query"] = query_val
    if args.message:
        params["message"] = args.message
    if args.fields:
        flat_fields: list[str] = []
        for entry in args.fields:
            for part in str(entry).split(","):
                cleaned = part.strip()
                if cleaned:
                    flat_fields.append(cleaned)
        if flat_fields:
            params["fields"] = flat_fields
    if args.limit is not None:
        params["limit"] = args.limit
    if args.offset is not None:
        params["offset"] = args.offset

    req_obj: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": "inspect",
        "context": _build_v2_context_from_args(args),
        "params": params,
    }
    if args.workspace:
        req_obj["workspace"] = args.workspace
    return req_obj


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    is_v2_mode, v2_cmd_hint = _detect_v2_argv(raw_argv)
    parser = build_parser()
    _set_parser_raise_mode(parser, is_v2_mode)
    try:
        args = parser.parse_args(raw_argv)
    except _ArgParseError as exc:
        err = CliError(ERR_BAD_ARGS, str(exc))
        sys.stdout.write(dumps_compact(v2_error_payload(err, command=v2_cmd_hint), pretty="--pretty" in raw_argv) + "\n")
        return err.exit_code
    except SystemExit as exc:
        return int(exc.code or 0)

    cmd = getattr(args, "command", None)
    if cmd == "mcp":
        from cli.mcp_server import serve_stdio

        return serve_stdio()
    pretty = bool(getattr(args, "pretty", False))
    use_v2 = (
        getattr(args, "schema_version", "1.0") == SCHEMA_VERSION_V2
        or bool(getattr(args, "request", ""))
    )
    try:
        if cmd == "inspect":
            if use_v2:
                req = _build_v2_inspect_request(args)
                payload = execute_v2_request(req)
            else:
                payload = run_inspect(
                    blf_paths=args.blf,
                    dbc_specs=args.dbc,
                    keyword=args.keyword,
                    only_active=args.only_active,
                    limit=DEFAULT_INSPECT_LIMIT if args.limit is None else args.limit,
                )
        elif cmd == "filter":
            req = _build_v2_filter_request(args)
            payload = execute_v2_request(req)
        elif cmd == "derive":
            req = _build_v2_derive_request(args)
            payload = execute_v2_request(req)
        elif cmd == "aggregate":
            req = _build_v2_aggregate_request(args)
            payload = execute_v2_request(req)
        elif cmd == "detect":
            req = _build_v2_detect_request(args)
            payload = execute_v2_request(req)
        elif cmd == "render":
            req = _build_v2_render_request(args)
            payload = execute_v2_request(req)
        elif cmd == "export":
            req = _build_v2_export_request(args)
            payload = execute_v2_request(req)
        elif cmd in ("run", "pipeline"):
            if not args.request:
                raise CliError(ERR_BAD_ARGS, "run/pipeline requires --request <path-or-stdin>")
            req = load_v2_request_json(args.request)
            if req.get("command") not in ("run", "pipeline"):
                raise CliError(
                    ERR_BAD_ARGS,
                    f"Request command mismatch: expected 'run', got {req.get('command')!r}",
                )
            if args.workspace and "workspace" not in req:
                req["workspace"] = args.workspace
            payload = execute_v2_request(req)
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
        elif cmd == "toolbox":
            action = getattr(args, "toolbox_action", "")
            if action == "list":
                payload = {"schema_version": "1.0", "plugins": list_toolbox_plugins()}
            elif action == "run":
                req = load_v2_request_json(args.request)
                payload = invoke_toolbox(req)
            else:
                raise CliError(ERR_BAD_ARGS, f"Unknown toolbox action: {action!r}")
        else:
            raise CliError(ERR_BAD_ARGS, f"Unknown command: {cmd}")
        sys.stdout.write(dumps_compact(payload, pretty=pretty) + "\n")
        return 0
    except CliError as exc:
        err_cmd = "run" if cmd == "pipeline" else cmd
        err_payload = v2_error_payload(exc, command=err_cmd) if use_v2 else exc.to_payload(command=cmd)
        sys.stdout.write(dumps_compact(err_payload, pretty=pretty) + "\n")
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001
        err = CliError(ERR_INTERNAL, str(exc))
        err_cmd = "run" if cmd == "pipeline" else cmd
        err_payload = v2_error_payload(err, command=err_cmd) if use_v2 else err.to_payload(command=cmd)
        sys.stdout.write(dumps_compact(err_payload, pretty=pretty) + "\n")
        return err.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
