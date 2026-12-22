"""Ultra-thin stdlib MCP Server (JSON-RPC 2.0 over stdio) for Fast BLF Converter (Roadmap 4.7).

Design principles:
- Zero third-party runtime dependencies (pure Python stdlib + existing `cli.cmd_*` + Rust `fast_blf_core`).
- Zero duplicated computation: every tool delegates directly to the shared headless CLI service functions,
  preserving a single unified dispatch boundary ready for future v2 service extensions.
- Strictly compact single-line JSON payloads inside MCP text content blocks to minimize AI token usage.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any, TextIO

import fast_blf_core as core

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
    SCHEMA_VERSION,
    CliError,
    dumps_compact,
    loads_bounded,
)
from cli.toolbox_service import invoke_toolbox, list_toolbox_plugins
from cli.v2_render import TARGET_PNG_BYTES
from cli.v2_schema import SCHEMA_VERSION_V2, v2_error_payload
from cli.v2_service import execute_v2_request

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "fast-blf-converter"


def _server_version() -> str:
    try:
        return str(core.version())
    except Exception:  # noqa: BLE001
        return SCHEMA_VERSION


def _as_str_list(val: Any, field: str, *, required: bool = False) -> list[str]:
    if val is None:
        if required:
            raise CliError(ERR_BAD_ARGS, f"Missing required parameter: {field}")
        return []
    if isinstance(val, str):
        return [val] if val.strip() else ([] if not required else _raise_bad(field))
    if isinstance(val, list):
        items = [str(x) for x in val if str(x).strip()]
        if required and not items:
            raise CliError(ERR_BAD_ARGS, f"Parameter {field} must be a non-empty array")
        return items
    raise CliError(ERR_BAD_ARGS, f"Parameter {field} must be a string or array of strings")


def _raise_bad(field: str) -> list[str]:
    raise CliError(ERR_BAD_ARGS, f"Parameter {field} must be non-empty")


def _as_opt_float(val: Any, field: str) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError) as exc:
        raise CliError(ERR_BAD_ARGS, f"Parameter {field} must be numeric") from exc


def _as_opt_int(val: Any, default: int, field: str) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise CliError(ERR_BAD_ARGS, f"Parameter {field} must be an integer") from exc


def _normalize_dbc_specs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        return [f"{k}:{v}" for k, v in raw.items() if str(v).strip()]
    return _as_str_list(raw, "dbc")


def _normalize_var_specs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        return [f"{k}={v}" for k, v in raw.items() if str(v).strip()]
    return _as_str_list(raw, "vars")


def _normalize_annotations(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if isinstance(raw, str):
        return parse_annotations(annotations_json=raw)
    if isinstance(raw, list):
        str_specs: list[str] = []
        dict_items: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                dict_items.append(item)
            elif isinstance(item, str) and item.strip():
                str_specs.append(item.strip())
        parsed = parse_annotations(
            annotation_specs=str_specs,
            annotations_json=json.dumps(dict_items) if dict_items else None,
        )
        return parsed
    raise CliError(ERR_BAD_ARGS, "Parameter annotations must be an array or JSON string")


V1_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "blf_inspect",
        "description": (
            "Inspect BLF/MDF/DAT log metadata, duration, channels, frame counts, and DBC signals/units/enums "
            "without loading raw waveform arrays. Always call this first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "blf_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "One or more BLF/MDF/DAT file paths.",
                },
                "dbc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional DBC bindings as '[CH:]PATH', e.g. ['1:bus.dbc'].",
                },
                "keyword": {
                    "type": "string",
                    "description": "Filter signals (case-insensitive, unordered tokens, fuzzy, * / ? wildcards).",
                },
                "only_active": {
                    "type": "boolean",
                    "description": "Only return signals belonging to messages with frames > 0.",
                },
                "limit": {
                    "type": "integer",
                    "description": f"Max signals returned (default {DEFAULT_INSPECT_LIMIT}).",
                },
            },
            "required": ["blf_paths"],
        },
    },
    {
        "name": "blf_stats_eval",
        "description": (
            "Compute scalar statistics (min/max/mean/p95/t_min_val/t_max_val/delta_y/integral/duration_s) "
            "or evaluate a built-in formula expression natively in Rust."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "blf_paths": {"type": "array", "items": {"type": "string"}},
                "dbc": {"type": "array", "items": {"type": "string"}},
                "signals": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Target signal keys or unambiguous names (for stats mode).",
                },
                "expr": {
                    "type": "string",
                    "description": "Built-in formula expression (e.g. 'A*B/1000', 'integral(A)') for eval mode.",
                },
                "vars": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Formula variable bindings as 'NAME=SIGNAL' (or object mapping NAME -> SIGNAL).",
                },
                "start": {"type": "number", "description": "Optional window start time (inclusive)."},
                "end": {"type": "number", "description": "Optional window end time (inclusive)."},
                "time_format": {
                    "type": "string",
                    "enum": ["relative_s", "relative_ms", "unix_s"],
                    "description": "Time axis unit (default relative_s).",
                },
                "name": {"type": "string", "description": "Display name for evaluated formula."},
                "unit": {"type": "string", "description": "Display unit for evaluated formula."},
            },
            "required": ["blf_paths", "dbc"],
        },
    },
    {
        "name": "blf_find_events",
        "description": (
            "Find threshold-duration anomaly windows (e.g. 'Temp > 45' for >= 10s) or discrete state transitions "
            "natively in Rust, returning a compact bounded event list."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "blf_paths": {"type": "array", "items": {"type": "string"}},
                "dbc": {"type": "array", "items": {"type": "string"}},
                "signal": {"type": "string", "description": "Target signal key or unambiguous name."},
                "condition": {"type": "string", "description": "Threshold condition, e.g. 'Temp > 45'."},
                "op": {
                    "type": "string",
                    "enum": [">", ">=", "<", "<=", "==", "!=", "change"],
                    "description": "Comparison operator or 'change'.",
                },
                "threshold": {"type": "number", "description": "Numeric threshold when using op."},
                "state_change": {"type": "boolean", "description": "Detect discrete state transitions."},
                "min_duration": {"type": "number", "description": "Minimum duration in seconds (default 0.0)."},
                "start": {"type": "number"},
                "end": {"type": "number"},
                "time_format": {"type": "string", "enum": ["relative_s", "relative_ms", "unix_s"]},
                "max_events": {
                    "type": "integer",
                    "description": f"Max events returned (default {DEFAULT_MAX_EVENTS}, max 200).",
                },
            },
            "required": ["blf_paths", "dbc"],
        },
    },
    {
        "name": "blf_slice",
        "description": (
            "Fetch a bounded min/max envelope slice for a narrow time window (default 80, max 200 buckets), "
            "preserving single-frame spikes without dumping raw arrays."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "blf_paths": {"type": "array", "items": {"type": "string"}},
                "dbc": {"type": "array", "items": {"type": "string"}},
                "signals": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Target signal keys or unambiguous names.",
                },
                "start": {"type": "number"},
                "end": {"type": "number"},
                "max_points": {
                    "type": "integer",
                    "description": f"Max envelope buckets (default {DEFAULT_SLICE_POINTS}, max 200).",
                },
                "time_format": {"type": "string", "enum": ["relative_s", "relative_ms", "unix_s"]},
            },
            "required": ["blf_paths", "dbc", "signals"],
        },
    },
    {
        "name": "blf_export_report",
        "description": (
            "Export a self-contained offline interactive HTML report or Parquet/CSV tables "
            "with AI title, conclusion, and event annotations."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "blf_paths": {"type": "array", "items": {"type": "string"}},
                "dbc": {"type": "array", "items": {"type": "string"}},
                "output": {"type": "string", "description": "Output HTML file path or directory for CSV/Parquet."},
                "format": {
                    "type": "string",
                    "enum": ["html", "csv", "parquet"],
                    "description": "Output format (default html).",
                },
                "signals": {"type": "array", "items": {"type": "string"}},
                "title": {"type": "string"},
                "conclusion": {"type": "string"},
                "annotations": {
                    "type": "array",
                    "description": "Event annotations (objects with start/end/label/note or 'start:end:label[:note]' strings).",
                    "items": {"type": ["object", "string"]},
                },
                "start": {"type": "number"},
                "end": {"type": "number"},
                "time_format": {"type": "string", "enum": ["relative_s", "relative_ms", "unix_s", "absolute"]},
                "buckets": {"type": "integer", "description": "Bucket count for HTML report (default 1200)."},
                "resample_hz": {"type": "number"},
                "split_by_message": {"type": "boolean"},
            },
            "required": ["blf_paths", "dbc", "output"],
        },
    },
]

_V2_CONTEXT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "v2.0 Context: either {source: {blf_paths, dbc_by_channel}} or {ref: {id, path}}, with optional window.",
}


def _v2_tool_def(name: str, desc: str) -> dict[str, Any]:
    return {
        "name": name,
        "description": desc,
        "inputSchema": {
            "type": "object",
            "properties": {
                "schema_version": {"type": "string", "enum": [SCHEMA_VERSION_V2], "default": SCHEMA_VERSION_V2},
                "context": _V2_CONTEXT_SCHEMA,
                "params": {"type": "object", "description": f"v2.0 {name} params object per ai_interface_v2.schema.json."},
                "workspace": {"type": "string", "description": "Optional authorized workspace directory for context manifests & artifacts."},
            },
            "required": ["context", "params"],
        },
    }


V2_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _v2_tool_def(
        "inspect",
        "[v2.0] Low-token overview, digit-folded directory, and filtered signal catalog (full DBC + observed, on-demand fields).",
    ),
    _v2_tool_def(
        "filter",
        "[v2.0] Filter exact time segments in Rust using declarative AST conditions & windows; persists full context_ref.",
    ),
    _v2_tool_def(
        "derive",
        "[v2.0] Derive named computed signals via Excel-like declarative v2 pure functions and persist context_ref.",
    ),
    _v2_tool_def(
        "aggregate",
        "[v2.0] Exact Rust scalar/grouped statistics (min/max/mean/std/quantile/trapz/duration_where/argmin/argmax, time_bucket/enum group_by).",
    ),
    _v2_tool_def(
        "detect",
        "[v2.0] Exact Rust event detection (threshold duration, state_change with DBC enum labels, and slope/edge detection).",
    ),
    {
        "name": "render",
        "description": (
            "[v2.0] Headless zero-Qt PNG chart renderer reusing min/max pyramids to preserve single-frame spikes. "
            "Returns JSON metadata plus PNG image content block when <= 2 MiB."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "schema_version": {"type": "string", "enum": [SCHEMA_VERSION_V2], "default": SCHEMA_VERSION_V2},
                "context": _V2_CONTEXT_SCHEMA,
                "params": {"type": "object", "description": "v2.0 RenderParams per ai_interface_v2.schema.json."},
                "workspace": {"type": "string"},
                "include_image": {
                    "type": "boolean",
                    "default": True,
                    "description": "Attach MCP image content block (image/png) alongside JSON metadata when PNG <= 2 MiB.",
                },
            },
            "required": ["context", "params"],
        },
    },
    _v2_tool_def(
        "export",
        "[v2.0] Multi-format delivery: compact summary, bounded min/max envelope, exact Parquet/CSV subset, or offline HTML report.",
    ),
    _v2_tool_def(
        "run",
        "[v2.0] Execute a 1..16 step JSON DSL pipeline in a single shared Rust/Polars PlotSession with typed dependency checks.",
    ),
]

TOOLBOX_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "toolbox_list",
        "description": "[Toolbox v1.0] List registered trusted Toolbox calculation plugins, required roles, and parameter schemas.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "toolbox_run",
        "description": "[Toolbox v1.0] Invoke a registered trusted Toolbox plugin on a validated mapping.json and v2 context_ref.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "schema_version": {"type": "string", "enum": ["1.0"], "default": "1.0"},
                "plugin_id": {"type": "string", "description": "Registered plugin ID from toolbox_list."},
                "context_ref": {"type": "object", "description": "Persisted v2 context_ref {id, path}."},
                "mapping": {"type": "object", "description": "Validated Toolbox v1.0 mapping.json object."},
                "parameters": {"type": "object", "description": "Plugin-specific typed parameters."},
            },
            "required": ["plugin_id", "context_ref", "mapping", "parameters"],
        },
    },
]

TOOL_DEFINITIONS: list[dict[str, Any]] = (
    V1_TOOL_DEFINITIONS + V2_TOOL_DEFINITIONS + TOOLBOX_TOOL_DEFINITIONS
)
_V2_TOOL_NAMES = {t["name"] for t in V2_TOOL_DEFINITIONS}
_TOOLBOX_TOOL_NAMES = {t["name"] for t in TOOLBOX_TOOL_DEFINITIONS}


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Thin adapter delegating each MCP tool directly to the shared CLI service functions."""
    args = arguments if isinstance(arguments, dict) else {}
    if name == "blf_inspect":
        return run_inspect(
            blf_paths=_as_str_list(args.get("blf_paths"), "blf_paths", required=True),
            dbc_specs=_normalize_dbc_specs(args.get("dbc")),
            keyword=str(args.get("keyword") or ""),
            only_active=bool(args.get("only_active", False)),
            limit=_as_opt_int(args.get("limit"), DEFAULT_INSPECT_LIMIT, "limit"),
        )
    if name == "blf_stats_eval":
        expr = str(args.get("expr") or "").strip()
        cmd = "eval" if expr else "stats"
        return run_stats_or_eval(
            command=cmd,
            blf_paths=_as_str_list(args.get("blf_paths"), "blf_paths", required=True),
            dbc_specs=_normalize_dbc_specs(args.get("dbc")),
            signals=_as_str_list(args.get("signals"), "signals"),
            expr=expr or None,
            var_specs=_normalize_var_specs(args.get("vars")),
            start_s=_as_opt_float(args.get("start"), "start"),
            end_s=_as_opt_float(args.get("end"), "end"),
            time_format=str(args.get("time_format") or "relative_s"),
            name=str(args.get("name") or "eval"),
            unit=str(args.get("unit") or ""),
        )
    if name == "blf_find_events":
        return run_find_events(
            blf_paths=_as_str_list(args.get("blf_paths"), "blf_paths", required=True),
            dbc_specs=_normalize_dbc_specs(args.get("dbc")),
            signal=str(args.get("signal") or "") or None,
            condition=str(args.get("condition") or "") or None,
            op=str(args.get("op") or "") or None,
            threshold=_as_opt_float(args.get("threshold"), "threshold"),
            state_change=bool(args.get("state_change", False)),
            min_duration_s=_as_opt_float(args.get("min_duration"), "min_duration") or 0.0,
            start_s=_as_opt_float(args.get("start"), "start"),
            end_s=_as_opt_float(args.get("end"), "end"),
            time_format=str(args.get("time_format") or "relative_s"),
            max_events=_as_opt_int(args.get("max_events"), DEFAULT_MAX_EVENTS, "max_events"),
        )
    if name == "blf_slice":
        return run_slice(
            blf_paths=_as_str_list(args.get("blf_paths"), "blf_paths", required=True),
            dbc_specs=_normalize_dbc_specs(args.get("dbc")),
            signals=_as_str_list(args.get("signals"), "signals", required=True),
            start_s=_as_opt_float(args.get("start"), "start"),
            end_s=_as_opt_float(args.get("end"), "end"),
            max_points=_as_opt_int(args.get("max_points"), DEFAULT_SLICE_POINTS, "max_points"),
            time_format=str(args.get("time_format") or "relative_s"),
        )
    if name == "blf_export_report":
        return run_export_report(
            blf_paths=_as_str_list(args.get("blf_paths"), "blf_paths", required=True),
            dbc_specs=_normalize_dbc_specs(args.get("dbc")),
            output=str(args.get("output") or ""),
            fmt=str(args.get("format") or "html"),
            signals=_as_str_list(args.get("signals"), "signals") or None,
            title=str(args.get("title") or "") or None,
            conclusion=str(args.get("conclusion") or "") or None,
            annotations=_normalize_annotations(args.get("annotations")),
            start_s=_as_opt_float(args.get("start"), "start"),
            end_s=_as_opt_float(args.get("end"), "end"),
            time_format=str(args.get("time_format") or "relative_s"),
            buckets=_as_opt_int(args.get("buckets"), 1200, "buckets"),
            resample_hz=_as_opt_float(args.get("resample_hz"), "resample_hz"),
            split_by_message=bool(args.get("split_by_message", True)),
        )
    if name in _V2_TOOL_NAMES:
        req: dict[str, Any] = {
            "schema_version": str(args.get("schema_version") or SCHEMA_VERSION_V2),
            "command": name,
            "context": args.get("context"),
            "params": args.get("params") if args.get("params") is not None else {},
        }
        if args.get("workspace"):
            req["workspace"] = str(args["workspace"])
        return execute_v2_request(req)
    if name == "toolbox_list":
        return {"schema_version": "1.0", "plugins": list_toolbox_plugins()}
    if name == "toolbox_run":
        tb_req = {
            "schema_version": str(args.get("schema_version") or "1.0"),
            "plugin_id": args.get("plugin_id"),
            "context_ref": args.get("context_ref"),
            "mapping": args.get("mapping"),
            "parameters": args.get("parameters") if args.get("parameters") is not None else {},
        }
        return invoke_toolbox(tb_req)
    raise CliError(ERR_BAD_ARGS, f"Unknown MCP tool: {name!r}")


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request/notification dict."""
    if not isinstance(msg, dict):
        return _rpc_err(None, -32600, "Invalid Request")
    method = msg.get("method")
    req_id = msg.get("id")
    is_notification = "id" not in msg
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "").strip()
        proto = client_ver if client_ver else MCP_PROTOCOL_VERSION
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": _server_version(),
                },
            },
        )
    if method == "ping":
        return _rpc_ok(req_id, {})
    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": TOOL_DEFINITIONS})
    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        if not tool_name:
            return _rpc_err(req_id, -32602, "Missing required tool name")
        tool_args = params.get("arguments")
        if tool_args is not None and not isinstance(tool_args, dict):
            return _rpc_err(req_id, -32602, "Tool arguments must be a JSON object")
        is_v2_tool = tool_name in _V2_TOOL_NAMES
        try:
            payload = dispatch_tool(tool_name, tool_args or {})
            is_error = payload.get("ok") is False
        except CliError as exc:
            payload = v2_error_payload(exc, command=tool_name) if is_v2_tool else exc.to_payload(command=tool_name)
            is_error = True
        except Exception as exc:  # noqa: BLE001
            err = CliError(ERR_INTERNAL, str(exc))
            payload = v2_error_payload(err, command=tool_name) if is_v2_tool else err.to_payload(command=tool_name)
            is_error = True

        content: list[dict[str, Any]] = [{"type": "text", "text": dumps_compact(payload)}]
        # Per AI_INTERFACE_SPEC.md §11.2: append PNG image content block for successful `render` when <= 2 MiB
        if (
            not is_error
            and tool_name == "render"
            and bool((tool_args or {}).get("include_image", True))
        ):
            art = ((payload.get("data") or {}).get("artifact") or {})
            png_path = Path(str(art.get("path") or ""))
            if png_path.is_file():
                raw_png = png_path.read_bytes()
                if len(raw_png) <= TARGET_PNG_BYTES:
                    content.append(
                        {
                            "type": "image",
                            "data": base64.b64encode(raw_png).decode("ascii"),
                            "mimeType": "image/png",
                        }
                    )

        return _rpc_ok(
            req_id,
            {
                "content": content,
                "structuredContent": payload,
                "isError": is_error,
            },
        )

    if is_notification:
        return None
    return _rpc_err(req_id, -32601, f"Method not found: {method!r}")


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP server loop on stdio."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = loads_bounded(line)
        except CliError as exc:
            rpc_code = -32600 if exc.code != ERR_BAD_ARGS else -32700
            resp = _rpc_err(None, rpc_code, f"{exc.code}: {exc.message}")
        except ValueError as exc:
            resp = _rpc_err(None, -32700, f"Parse error: {exc}")
        else:
            resp = handle_jsonrpc_message(msg)
        if resp is not None:
            out_stream.write(dumps_compact(resp) + "\n")
            out_stream.flush()
    return 0


def main() -> int:
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
