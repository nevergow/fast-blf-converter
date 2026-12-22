"""Shared v2.0 AI interface schema helpers, envelope builders, error translation, and budgets.

Zero Qt imports — usable headless from CLI, MCP server, and GUI Toolbox adapters.
Contract source of truth: docs/AI_INTERFACE_SPEC.md and docs/schemas/ai_interface_v2.schema.json.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_CANCELLED,
    ERR_DBC_ERROR,
    ERR_DEPENDENCY_ERROR,
    ERR_EXPORT_ERROR,
    ERR_EXPR_ERROR,
    ERR_FILE_NOT_FOUND,
    ERR_INTERNAL,
    ERR_LIMIT_EXCEEDED,
    ERR_SIGNAL_NOT_FOUND,
    ERR_STALE_CONTEXT,
    ERR_UNSUPPORTED,
    MAX_JSON_DEPTH,
    MAX_REQUEST_BYTES,
    CliError,
    clean_float,
    dumps_compact,
    sanitize_json,
)

SCHEMA_VERSION_V2 = "2.0"

# Resource caps per docs/AI_INTERFACE_SPEC.md Section 2.3
MAX_RESPONSE_BYTES = 64 * 1024
MAX_FILES = 32
MAX_DBC_BINDINGS = 64
MAX_EXPLICIT_SIGNALS = 32
MAX_AST_DEPENDENCIES = 256
MAX_DERIVED_DEFINITIONS = 32
MAX_WARNINGS = 10
MAX_WARNING_CHARS = 256
MAX_ERROR_MESSAGE_CHARS = 1024
MAX_ERROR_DETAILS_KEYS = 16
MAX_PIPELINE_STEPS = 16

V2_INSPECT_DEFAULT_LIMIT = 30
V2_INSPECT_MAX_LIMIT = 200
V2_LIST_DEFAULT_LIMIT = 50
V2_LIST_MAX_LIMIT = 200
MAX_COMMENT_CHARS = 512
MAX_ENUM_ENTRIES = 64
MAX_ENUM_LABEL_CHARS = 128

V2_COMMANDS = (
    "inspect",
    "filter",
    "derive",
    "aggregate",
    "detect",
    "render",
    "export",
    "run",
)

V2_ERROR_COMMANDS = (*V2_COMMANDS, None)

VALID_TIME_FORMATS = ("relative_s", "relative_ms", "unix_s", "absolute")

VALID_INSPECT_FIELDS = (
    "name",
    "unit",
    "message",
    "channel",
    "frame_id",
    "has_data",
    "comment",
    "enum_values",
)
DEFAULT_INSPECT_FIELDS = ("name", "unit", "message")

_CHANNEL_KEY_RE = re.compile(r"^(?:[1-9]|[1-5][0-9]|6[0-4])$")
_ABS_NAIVE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?$"
)


def make_origin(unix_s: float | None, *, has_wall_clock: bool) -> dict[str, Any]:
    """Construct a schema-compliant $defs/TimeOrigin."""
    clean = clean_float(unix_s, ndigits=6) if has_wall_clock else None
    actual_wall = bool(has_wall_clock and clean is not None)
    return {
        "unix_s": clean if actual_wall else None,
        "has_wall_clock": actual_wall,
    }


def _normalize_warnings(warnings: list[str] | None) -> list[str]:
    out: list[str] = []
    for item in warnings or []:
        text = str(item or "").strip()
        if not text:
            continue
        if len(text) > MAX_WARNING_CHARS:
            text = text[: MAX_WARNING_CHARS - 1] + "…"
        out.append(text)
        if len(out) >= MAX_WARNINGS:
            break
    return out


def v2_ok_payload(
    command: str,
    origin: dict[str, Any],
    data: dict[str, Any],
    *,
    total_matched: int,
    returned: int,
    truncated: bool = False,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Build a schema-compliant v2.0 success response envelope."""
    return sanitize_json(
        {
            "ok": True,
            "schema_version": SCHEMA_VERSION_V2,
            "command": str(command),
            "origin": {
                "unix_s": clean_float(origin.get("unix_s"), ndigits=6)
                if origin.get("has_wall_clock")
                else None,
                "has_wall_clock": bool(origin.get("has_wall_clock")),
            },
            "data": data,
            "total_matched": max(0, int(total_matched)),
            "returned": max(0, int(returned)),
            "truncated": bool(truncated),
            "warnings": _normalize_warnings(warnings),
        }
    )


def v2_error_payload(exc: CliError, *, command: str | None = None) -> dict[str, Any]:
    """Build a schema-compliant v2.0 ErrorResponse envelope."""
    cmd_val = command if command in V2_COMMANDS else None
    msg = str(exc.message or exc.code or "Error").strip()
    if not msg:
        msg = exc.code or "Error"
    if len(msg) > MAX_ERROR_MESSAGE_CHARS:
        msg = msg[: MAX_ERROR_MESSAGE_CHARS - 1] + "…"
    err_obj: dict[str, Any] = {
        "code": str(exc.code or ERR_INTERNAL),
        "message": msg,
    }
    if exc.details:
        clean_details = sanitize_json(exc.details)
        if isinstance(clean_details, dict) and clean_details:
            if len(clean_details) > MAX_ERROR_DETAILS_KEYS:
                clean_details = dict(list(clean_details.items())[:MAX_ERROR_DETAILS_KEYS])
            err_obj["details"] = clean_details
    return {
        "ok": False,
        "schema_version": SCHEMA_VERSION_V2,
        "command": cmd_val,
        "error": err_obj,
    }


def map_core_error(exc: Exception, *, stage: str = "general") -> CliError:
    """Translate native fast_blf_core CoreError (or generic exception) into v2 CliError."""
    if isinstance(exc, CliError):
        return exc
    raw_msg = str(exc or "").strip() or exc.__class__.__name__
    core_code = getattr(exc, "code", None)
    if not core_code and raw_msg:
        # CoreError Display formats as "{CODE}: {message}" (or legacy "[CODE] message")
        m = re.match(r"^(?:\[([A-Z0-9_]+)\]|([A-Z0-9_]+):)\s*(.*)$", raw_msg, re.DOTALL)
        if m:
            core_code = m.group(1) or m.group(2)
            raw_msg = (m.group(3) or "").strip() or raw_msg

    code_upper = str(core_code or "").upper()
    details: dict[str, Any] = {}
    if code_upper:
        details["core_code"] = code_upper

    if code_upper in ("BLF_OPEN", "BLF_PARSE", "FILE_NOT_FOUND", "IO_ERROR"):
        return CliError(ERR_FILE_NOT_FOUND, raw_msg, details=details)
    if code_upper in ("DBC_PARSE", "NO_DBC_FOR_CHANNEL", "DBC_ERROR"):
        return CliError(ERR_DBC_ERROR, raw_msg, details=details)
    if code_upper in ("CACHE_BUDGET_EXCEEDED", "LIMIT_EXCEEDED", "MEMORY_BUDGET_EXCEEDED"):
        return CliError(ERR_LIMIT_EXCEEDED, raw_msg, details=details)
    if code_upper in ("DISK_FULL", "EXPORT_FAILED", "EXPORT_INTERNAL"):
        return CliError(ERR_EXPORT_ERROR, raw_msg, details=details)
    if code_upper == "CANCELLED":
        return CliError(ERR_CANCELLED, raw_msg, details=details)
    if code_upper == "BAD_CONFIG":
        if stage == "expr":
            return CliError(ERR_EXPR_ERROR, raw_msg, details=details)
        if stage == "signal":
            return CliError(ERR_SIGNAL_NOT_FOUND, raw_msg, details=details)
        return CliError(ERR_BAD_ARGS, raw_msg, details=details)
    if isinstance(exc, FileNotFoundError):
        return CliError(ERR_FILE_NOT_FOUND, raw_msg, details=details)
    return CliError(ERR_INTERNAL, raw_msg, details=details)


def enforce_response_budget(
    payload: dict[str, Any],
    *,
    items_path: tuple[str, ...] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Ensure compact UTF-8 JSON size stays <= max_bytes (default 64 KiB).

    For pageable responses (`items_path` given), trims trailing complete items
    and updates `returned` and `truncated = True`. For non-pageable responses
    (or if even 0 items exceeds budget), raises `LIMIT_EXCEEDED`.
    """
    encoded_len = len(dumps_compact(payload, pretty=False).encode("utf-8"))
    if encoded_len <= max_bytes:
        return payload

    if items_path:
        container: Any = payload
        for key in items_path[:-1]:
            container = container[key]
        list_key = items_path[-1]
        items = container.get(list_key)
        if isinstance(items, list) and items:
            # Binary search for the maximum prefix of complete items that fits within max_bytes.
            lo, hi = 0, len(items)
            orig_items = list(items)
            orig_truncated = bool(payload.get("truncated"))
            best = 0
            while lo <= hi:
                mid = (lo + hi) // 2
                container[list_key] = orig_items[:mid]
                payload["returned"] = mid
                payload["truncated"] = True if mid < len(orig_items) else orig_truncated
                size = len(dumps_compact(payload, pretty=False).encode("utf-8"))
                if size <= max_bytes:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            container[list_key] = orig_items[:best]
            payload["returned"] = best
            payload["truncated"] = True
            final_size = len(dumps_compact(payload, pretty=False).encode("utf-8"))
            if final_size <= max_bytes:
                return payload
            encoded_len = final_size

    raise CliError(
        ERR_LIMIT_EXCEEDED,
        f"Compact JSON response size ({encoded_len} bytes) exceeds 64 KiB budget ({max_bytes} bytes); narrow filters, limit, or requested fields.",
        details={"bytes": encoded_len, "max_bytes": max_bytes},
    )


def validate_v2_source_obj(source: Any) -> dict[str, Any]:
    """Validate `$defs/Source` structure and bounds (without touching filesystem yet)."""
    if not isinstance(source, dict):
        raise CliError(ERR_BAD_ARGS, "context.source must be an object")
    allowed = {"blf_paths", "dbc_by_channel"}
    extra = set(source.keys()) - allowed
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected fields in context.source: {sorted(extra)}")
    blf_paths = source.get("blf_paths")
    if not isinstance(blf_paths, list) or not blf_paths:
        raise CliError(ERR_BAD_ARGS, "context.source.blf_paths must be a non-empty array")
    if len(blf_paths) > MAX_FILES:
        raise CliError(
            ERR_LIMIT_EXCEEDED,
            f"Too many input files ({len(blf_paths)} > {MAX_FILES})",
            details={"count": len(blf_paths), "max_files": MAX_FILES},
        )
    seen: set[str] = set()
    clean_blf: list[str] = []
    for p in blf_paths:
        if not isinstance(p, str) or not p.strip() or len(p) > 4096:
            raise CliError(ERR_BAD_ARGS, "Each entry in blf_paths must be a non-empty string (<= 4096 chars)")
        if p in seen:
            raise CliError(ERR_BAD_ARGS, f"Duplicate path in blf_paths: {p}")
        seen.add(p)
        clean_blf.append(p)

    raw_dbc = source.get("dbc_by_channel", {})
    if raw_dbc is None:
        raw_dbc = {}
    if not isinstance(raw_dbc, dict):
        raise CliError(ERR_BAD_ARGS, "context.source.dbc_by_channel must be an object")
    if len(raw_dbc) > MAX_DBC_BINDINGS:
        raise CliError(
            ERR_LIMIT_EXCEEDED,
            f"Too many DBC bindings ({len(raw_dbc)} > {MAX_DBC_BINDINGS})",
            details={"count": len(raw_dbc), "max_dbc": MAX_DBC_BINDINGS},
        )
    clean_dbc: dict[str, str] = {}
    for ch_key, dbc_path in raw_dbc.items():
        ch_str = str(ch_key)
        if not _CHANNEL_KEY_RE.match(ch_str):
            raise CliError(
                ERR_BAD_ARGS,
                f"Invalid DBC channel key {ch_key!r}; must be string integer '1'..'64'",
                details={"channel": ch_str},
            )
        if not isinstance(dbc_path, str) or not dbc_path.strip() or len(dbc_path) > 4096:
            raise CliError(ERR_BAD_ARGS, f"Invalid DBC path for channel {ch_str}")
        clean_dbc[ch_str] = dbc_path
    return {"blf_paths": clean_blf, "dbc_by_channel": clean_dbc}


def validate_v2_context_ref_obj(ref: Any) -> dict[str, str]:
    """Validate `$defs/ContextRef` structure."""
    if not isinstance(ref, dict):
        raise CliError(ERR_BAD_ARGS, "context.ref must be an object")
    extra = set(ref.keys()) - {"id", "path"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected fields in context.ref: {sorted(extra)}")
    ref_id = ref.get("id")
    ref_path = ref.get("path")
    if not isinstance(ref_id, str) or not (1 <= len(ref_id) <= 128):
        raise CliError(ERR_BAD_ARGS, "context.ref.id must be a string (1..128 chars)")
    if not isinstance(ref_path, str) or not (1 <= len(ref_path) <= 4096):
        raise CliError(ERR_BAD_ARGS, "context.ref.path must be a string (1..4096 chars)")
    return {"id": ref_id, "path": ref_path}


def validate_v2_window_obj(window: Any) -> dict[str, Any] | None:
    """Validate `$defs/Window` syntax & types (semantic range checks happen after origin is known)."""
    if window is None:
        return None
    if not isinstance(window, dict):
        raise CliError(ERR_BAD_ARGS, "context.window must be an object")
    extra = set(window.keys()) - {"time_format", "start", "end"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected fields in context.window: {sorted(extra)}")
    tf = window.get("time_format", "relative_s")
    if tf not in VALID_TIME_FORMATS:
        raise CliError(ERR_BAD_ARGS, f"Invalid time_format {tf!r}; expected one of {VALID_TIME_FORMATS}")
    start = window.get("start")
    end = window.get("end")
    for bound_name, val in (("start", start), ("end", end)):
        if val is None:
            continue
        if tf == "absolute":
            if not isinstance(val, str) or not (1 <= len(val) <= 40):
                raise CliError(ERR_BAD_ARGS, f"window.{bound_name} must be a non-empty timestamp string for time_format='absolute'")
        else:
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise CliError(ERR_BAD_ARGS, f"window.{bound_name} must be a finite number for time_format={tf!r}")
    out: dict[str, Any] = {"time_format": tf}
    if "start" in window:
        out["start"] = start
    if "end" in window:
        out["end"] = end
    return out


def _parse_absolute_timestamp(text: str) -> float:
    """Parse log wall-clock string `YYYY-MM-DD HH:MM:SS[.ffffff]` or RFC3339 with timezone to epoch seconds."""
    raw = text.strip()
    if not raw:
        raise CliError(ERR_BAD_ARGS, "Empty absolute timestamp")
    try:
        iso_text = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        dt = datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise CliError(
            ERR_BAD_ARGS,
            f"Invalid absolute timestamp {text!r}; expected 'YYYY-MM-DD HH:MM:SS[.ffffff]' or RFC3339",
        ) from exc
    if dt.tzinfo is None:
        if not _ABS_NAIVE_RE.match(raw):
            raise CliError(ERR_BAD_ARGS, f"Invalid wall-clock timestamp {text!r}")
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return float(dt.timestamp())


def parse_window_to_relative_s(
    window: dict[str, Any] | None,
    origin: dict[str, Any],
    *,
    default_start: float | None = None,
    default_end: float | None = None,
) -> tuple[float | None, float | None]:
    """Convert a validated `$defs/Window` into `(start_rel_s, end_rel_s)` relative to `origin`."""
    if window is None:
        return default_start, default_end
    tf = str(window.get("time_format") or "relative_s")
    has_wall = bool(origin.get("has_wall_clock"))
    origin_unix = origin.get("unix_s")

    def _conv(val: Any, name: str) -> float | None:
        if val is None:
            return None
        if tf == "relative_s":
            return float(val)
        if tf == "relative_ms":
            return float(val) / 1000.0
        if tf == "unix_s":
            if not has_wall or origin_unix is None:
                raise CliError(
                    ERR_BAD_ARGS,
                    f"window.{name} uses time_format='unix_s', but measurement has no wall-clock origin",
                )
            return float(val) - float(origin_unix)
        if tf == "absolute":
            if not has_wall or origin_unix is None:
                raise CliError(
                    ERR_BAD_ARGS,
                    f"window.{name} uses time_format='absolute', but measurement has no wall-clock origin",
                )
            epoch = _parse_absolute_timestamp(str(val))
            return epoch - float(origin_unix)
        raise CliError(ERR_BAD_ARGS, f"Unsupported time_format: {tf!r}")

    s_val = _conv(window.get("start"), "start")
    e_val = _conv(window.get("end"), "end")
    if s_val is None:
        s_val = default_start
    if e_val is None:
        e_val = default_end
    if s_val is not None and e_val is not None and s_val > e_val:
        raise CliError(
            ERR_BAD_ARGS,
            f"Inverted time window: start ({s_val}) > end ({e_val})",
            details={"start": s_val, "end": e_val},
        )
    return s_val, e_val


def validate_v2_context_obj(context: Any) -> dict[str, Any]:
    """Validate `$defs/Context` (exactly one of `source` or `ref`, plus optional `window`)."""
    if not isinstance(context, dict):
        raise CliError(ERR_BAD_ARGS, "request.context must be an object")
    extra = set(context.keys()) - {"source", "ref", "window"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected fields in request.context: {sorted(extra)}")
    has_source = "source" in context and context["source"] is not None
    has_ref = "ref" in context and context["ref"] is not None
    if has_source == has_ref:
        raise CliError(ERR_BAD_ARGS, "request.context must contain exactly one of 'source' or 'ref'")
    out: dict[str, Any] = {}
    if has_source:
        out["source"] = validate_v2_source_obj(context["source"])
    else:
        out["ref"] = validate_v2_context_ref_obj(context["ref"])
    if "window" in context and context["window"] is not None:
        out["window"] = validate_v2_window_obj(context["window"])
    return out


def validate_v2_request_envelope(req: Any) -> dict[str, Any]:
    """Validate top-level v2 request envelope (`schema_version`, `command`, `context`, `params`, optional `workspace`)."""
    if not isinstance(req, dict):
        raise CliError(ERR_BAD_ARGS, "v2 request must be a JSON object")
    extra = set(req.keys()) - {"schema_version", "command", "context", "params", "workspace"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected top-level request fields: {sorted(extra)}")
    ver = req.get("schema_version")
    if ver != SCHEMA_VERSION_V2:
        raise CliError(
            ERR_UNSUPPORTED if isinstance(ver, str) else ERR_BAD_ARGS,
            f"Unsupported schema_version {ver!r}; expected {SCHEMA_VERSION_V2!r}",
            details={"schema_version": ver},
        )
    cmd = req.get("command")
    if cmd == "pipeline":
        cmd = "run"
    if cmd not in V2_COMMANDS:
        raise CliError(ERR_BAD_ARGS, f"Unknown v2 command: {cmd!r}")
    if "context" not in req:
        raise CliError(ERR_BAD_ARGS, "Missing required field: context")
    if "params" not in req or not isinstance(req["params"], dict):
        raise CliError(ERR_BAD_ARGS, "Missing or invalid required field: params (must be object)")
    workspace = req.get("workspace")
    if workspace is not None:
        if not isinstance(workspace, str) or not workspace.strip() or len(workspace) > 4096:
            raise CliError(ERR_BAD_ARGS, "request.workspace must be a non-empty string (<= 4096 chars)")
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION_V2,
        "command": cmd,
        "context": validate_v2_context_obj(req["context"]),
        "params": req["params"],
    }
    if workspace is not None:
        out["workspace"] = workspace
    return out


__all__ = [
    "DEFAULT_INSPECT_FIELDS",
    "ERR_BAD_ARGS",
    "ERR_CANCELLED",
    "ERR_DBC_ERROR",
    "ERR_DEPENDENCY_ERROR",
    "ERR_EXPORT_ERROR",
    "ERR_EXPR_ERROR",
    "ERR_FILE_NOT_FOUND",
    "ERR_INTERNAL",
    "ERR_LIMIT_EXCEEDED",
    "ERR_SIGNAL_NOT_FOUND",
    "ERR_STALE_CONTEXT",
    "ERR_UNSUPPORTED",
    "MAX_AST_DEPENDENCIES",
    "MAX_COMMENT_CHARS",
    "MAX_DBC_BINDINGS",
    "MAX_DERIVED_DEFINITIONS",
    "MAX_ENUM_ENTRIES",
    "MAX_ENUM_LABEL_CHARS",
    "MAX_EXPLICIT_SIGNALS",
    "MAX_FILES",
    "MAX_JSON_DEPTH",
    "MAX_PIPELINE_STEPS",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_WARNINGS",
    "SCHEMA_VERSION_V2",
    "V2_COMMANDS",
    "V2_INSPECT_DEFAULT_LIMIT",
    "V2_INSPECT_MAX_LIMIT",
    "V2_LIST_DEFAULT_LIMIT",
    "V2_LIST_MAX_LIMIT",
    "VALID_INSPECT_FIELDS",
    "VALID_TIME_FORMATS",
    "enforce_response_budget",
    "make_origin",
    "map_core_error",
    "parse_window_to_relative_s",
    "v2_error_payload",
    "v2_ok_payload",
    "validate_v2_context_obj",
    "validate_v2_context_ref_obj",
    "validate_v2_request_envelope",
    "validate_v2_source_obj",
    "validate_v2_window_obj",
]
