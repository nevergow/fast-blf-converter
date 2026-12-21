"""Unified JSON schema v1.0, error codes, sanitizer, and argument helpers for the AI CLI."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"

# Structured error codes & process exit codes
ERR_BAD_ARGS = "BAD_ARGS"
ERR_FILE_NOT_FOUND = "FILE_NOT_FOUND"
ERR_DBC_ERROR = "DBC_ERROR"
ERR_SIGNAL_NOT_FOUND = "SIGNAL_NOT_FOUND"
ERR_EXPR_ERROR = "EXPR_ERROR"
ERR_EXPORT_ERROR = "EXPORT_ERROR"
ERR_INTERNAL = "INTERNAL_ERROR"

EXIT_CODES: dict[str, int] = {
    ERR_BAD_ARGS: 2,
    ERR_FILE_NOT_FOUND: 3,
    ERR_DBC_ERROR: 4,
    ERR_SIGNAL_NOT_FOUND: 5,
    ERR_EXPR_ERROR: 6,
    ERR_EXPORT_ERROR: 7,
    ERR_INTERNAL: 1,
}

DEFAULT_INSPECT_LIMIT = 200
MAX_INSPECT_LIMIT = 1000
DEFAULT_SLICE_POINTS = 80
MAX_SLICE_POINTS = 200
DEFAULT_MAX_EVENTS = 50
MAX_EVENTS_CAP = 200


class CliError(Exception):
    """Structured error raised by CLI commands and MCP handlers."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.details = details or {}

    @property
    def exit_code(self) -> int:
        return EXIT_CODES.get(self.code, 1)

    def to_payload(self, *, command: str | None = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            err["details"] = sanitize_json(self.details)
        out: dict[str, Any] = {
            "ok": False,
            "schema_version": SCHEMA_VERSION,
            "error": err,
        }
        if command:
            out["command"] = command
        return out


def clean_float(value: Any, *, ndigits: int | None = None) -> float | None:
    """Convert numeric values to finite floats (non-finite / invalid -> None -> JSON null)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if ndigits is not None:
        return round(f, ndigits)
    return f


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf with None so emitted JSON is strictly RFC 8259 compliant."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return obj


def ok_payload(command: str, data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "command": command,
    }
    out.update(sanitize_json(data))
    return out


def dumps_compact(payload: dict[str, Any], *, pretty: bool = False) -> str:
    clean = sanitize_json(payload)
    if pretty:
        return json.dumps(clean, ensure_ascii=False, indent=2, allow_nan=False)
    return json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def parse_dbc_specs(specs: list[str] | None) -> dict[int, str]:
    """Parse repeatable ``--dbc`` arguments of form ``CH:PATH`` or ``PATH`` (default ch=1)."""
    mapping: dict[int, str] = {}
    for raw in specs or []:
        text = str(raw or "").strip()
        if not text:
            continue
        ch = 1
        path_str = text
        # Allow "2:/path/to/file.dbc" while avoiding breaking Windows drive letters like "C:\..."
        if ":" in text:
            left, right = text.split(":", 1)
            if left.strip().isdigit() and right.strip():
                ch = int(left.strip())
                path_str = right.strip()
        p = Path(path_str).expanduser()
        if not p.is_file():
            raise CliError(ERR_FILE_NOT_FOUND, f"DBC file not found: {path_str}", details={"channel": ch, "path": path_str})
        mapping[ch] = str(p.resolve())
    return mapping


def validate_log_paths(paths: list[str] | None) -> list[str]:
    """Validate repeatable ``--blf`` / log file paths."""
    resolved: list[str] = []
    for raw in paths or []:
        text = str(raw or "").strip()
        if not text:
            continue
        p = Path(text).expanduser()
        if not p.is_file():
            raise CliError(ERR_FILE_NOT_FOUND, f"Log file not found: {text}", details={"path": text})
        resolved.append(str(p.resolve()))
    if not resolved:
        raise CliError(ERR_BAD_ARGS, "At least one --blf log file path is required")
    return resolved


def parse_enum_lookup(enum_values: dict | None, value: float | None, *, factor: float | None = 1.0, offset: float | None = 0.0) -> str | None:
    """Resolve DBC VAL_ label from a physical value (invalid factor -> never guess)."""
    if not enum_values or value is None or not math.isfinite(value):
        return None
    f = 1.0 if factor is None else float(factor)
    o = 0.0 if offset is None else float(offset)
    if not (math.isfinite(f) and math.isfinite(o)) or f == 0.0:
        return None
    raw = (value - o) / f
    if not math.isfinite(raw):
        return None
    rounded = round(raw)
    if abs(raw - rounded) > 1e-6:
        return None
    if rounded in enum_values:
        return str(enum_values[rounded])
    key_str = str(int(rounded))
    if key_str in enum_values:
        return str(enum_values[key_str])
    return None
