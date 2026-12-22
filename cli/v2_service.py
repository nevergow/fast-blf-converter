"""Shared v2.0 AI analysis service dispatcher (CLI, MCP, and GUI Toolbox).

Single semantic entry point: validates request envelopes, resolves/verifies
persisted contexts, dispatches to primitive implementations, and maps errors.
Zero Qt imports.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_FILE_NOT_FOUND,
    ERR_LIMIT_EXCEEDED,
    ERR_UNSUPPORTED,
    MAX_REQUEST_BYTES,
    CliError,
    loads_bounded,
)
from cli.v2_aggregate import run_v2_aggregate
from cli.v2_context import resolve_v2_context
from cli.v2_derive import run_v2_derive
from cli.v2_detect import run_v2_detect
from cli.v2_export import run_v2_export
from cli.v2_filter import run_v2_filter
from cli.v2_inspect import run_v2_inspect
from cli.v2_pipeline import run_v2_pipeline
from cli.v2_render import run_v2_render
from cli.v2_schema import (
    SCHEMA_VERSION_V2,
    v2_error_payload,
    validate_v2_request_envelope,
)


def load_v2_request_json(request_arg: str) -> dict[str, Any]:
    """Read and parse a bounded JSON request from a file path or '-' (stdin)."""
    target = str(request_arg or "").strip()
    if not target:
        raise CliError(ERR_BAD_ARGS, "--request path must be non-empty (or '-' for stdin)")
    if target == "-":
        raw = sys.stdin.read(MAX_REQUEST_BYTES + 1)
    else:
        p = Path(target).expanduser()
        if not p.is_file():
            raise CliError(
                ERR_FILE_NOT_FOUND,
                f"Request file not found: {target}",
                details={"path": target},
            )
        try:
            with p.open("rb") as fh:
                chunk = fh.read(MAX_REQUEST_BYTES + 1)
        except OSError as exc:
            raise CliError(ERR_FILE_NOT_FOUND, f"Cannot read request file {target}: {exc}") from exc
        if len(chunk) > MAX_REQUEST_BYTES:
            raise CliError(
                ERR_LIMIT_EXCEEDED,
                f"Request file exceeds {MAX_REQUEST_BYTES} byte limit",
                details={"max_bytes": MAX_REQUEST_BYTES, "path": target},
            )
        try:
            raw = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CliError(ERR_BAD_ARGS, f"Request file is not valid UTF-8: {exc}") from exc

    obj = loads_bounded(raw, max_bytes=MAX_REQUEST_BYTES)
    if not isinstance(obj, dict):
        raise CliError(ERR_BAD_ARGS, "v2 request JSON root must be an object")
    return obj


def execute_v2_request(request: dict[str, Any]) -> dict[str, Any]:
    """Validate and execute any v2.0 request envelope through the shared service."""
    req = validate_v2_request_envelope(request)
    cmd = req["command"]
    resolved = resolve_v2_context(req["context"])
    params = req["params"]
    workspace = req.get("workspace")

    if cmd == "inspect":
        return run_v2_inspect(resolved, params)
    if cmd == "filter":
        return run_v2_filter(resolved, params, workspace=workspace)
    if cmd == "derive":
        return run_v2_derive(resolved, params, workspace=workspace)
    if cmd == "aggregate":
        return run_v2_aggregate(resolved, params)
    if cmd == "detect":
        return run_v2_detect(resolved, params)
    if cmd == "render":
        return run_v2_render(resolved, params, workspace=workspace)
    if cmd == "export":
        return run_v2_export(resolved, params)
    if cmd == "run":
        return run_v2_pipeline(resolved, params, workspace=workspace)

    raise CliError(
        ERR_UNSUPPORTED,
        f"v2.0 command {cmd!r} is not yet implemented",
        details={"command": cmd, "schema_version": SCHEMA_VERSION_V2},
    )


def execute_v2_safe(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Execute a v2.0 request and always return `(payload, exit_code)`."""
    cmd_hint = request.get("command") if isinstance(request, dict) else None
    if cmd_hint == "pipeline":
        cmd_hint = "run"
    try:
        return execute_v2_request(request), 0
    except CliError as exc:
        return v2_error_payload(exc, command=cmd_hint), exc.exit_code


__all__ = [
    "execute_v2_request",
    "execute_v2_safe",
    "load_v2_request_json",
]
