"""Persistable v2.0 context manifest, source identity validation, and segment artifacts.

Matches `$defs/ContextManifest` and `$defs/SelectionWindow` in
`docs/schemas/ai_interface_v2.schema.json`. Zero Qt imports.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import fast_blf_core as core

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_EXPORT_ERROR,
    ERR_FILE_NOT_FOUND,
    ERR_STALE_CONTEXT,
    CliError,
    dumps_compact,
    loads_bounded,
    sanitize_json,
)
from cli.v2_schema import (
    MAX_REQUEST_BYTES,
    SCHEMA_VERSION_V2,
    map_core_error,
    validate_v2_context_obj,
    validate_v2_source_obj,
    validate_v2_window_obj,
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_WORKSPACE_DIRNAME = ".fblf-ai"


@dataclass
class ResolvedContext:
    """Normalized execution context resolved from either `context.source` or `context.ref`."""

    blf_paths: list[str]
    dbc_by_channel: dict[int, str]
    source_identity: str
    origin: dict[str, Any] | None = None
    window: dict[str, Any] | None = None
    manifest_window: dict[str, Any] | None = None
    segments: list[dict[str, Any]] | None = None
    segments_artifact: dict[str, Any] | None = None
    derived: list[dict[str, Any]] = field(default_factory=list)
    ref_id: str | None = None
    ref_path: str | None = None

    def source_dict(self) -> dict[str, Any]:
        return {
            "blf_paths": list(self.blf_paths),
            "dbc_by_channel": {str(ch): path for ch, path in sorted(self.dbc_by_channel.items())},
        }


def default_workspace_dir(workspace: str | None = None) -> Path:
    """Return workspace directory path without creating it on disk."""
    if workspace:
        return Path(workspace).expanduser().resolve()
    return (Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()


def normalize_source_paths(source: dict[str, Any]) -> tuple[list[str], dict[int, str]]:
    """Resolve and validate filesystem paths for a validated `$defs/Source`."""
    validated = validate_v2_source_obj(source)
    blf_resolved: list[str] = []
    for raw in validated["blf_paths"]:
        p = Path(raw).expanduser()
        if not p.is_file():
            raise CliError(
                ERR_FILE_NOT_FOUND,
                f"Log file not found: {raw}",
                details={"path": raw},
            )
        blf_resolved.append(str(p.resolve()))

    dbc_resolved: dict[int, str] = {}
    for ch_str, raw_dbc in validated["dbc_by_channel"].items():
        ch = int(ch_str)
        p = Path(raw_dbc).expanduser()
        if not p.is_file():
            raise CliError(
                ERR_FILE_NOT_FOUND,
                f"DBC file not found: {raw_dbc}",
                details={"channel": ch, "path": raw_dbc},
            )
        dbc_resolved[ch] = str(p.resolve())
    return blf_resolved, dbc_resolved


def compute_source_identity(blf_paths: list[str], dbc_by_channel: dict[int, str]) -> str:
    """Compute canonical 64-hex SHA-256 source identity via native `frame_cache::compute_cache_key`."""
    try:
        ident = str(core.compute_source_identity(list(blf_paths), {int(k): str(v) for k, v in dbc_by_channel.items()}))
    except Exception as exc:  # noqa: BLE001
        raise map_core_error(exc, stage="source") from exc
    if not _HEX64_RE.match(ident):
        raise CliError(ERR_BAD_ARGS, f"Invalid source identity returned by core: {ident!r}")
    return ident


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes to target path (creates parent directory on demand)."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise CliError(
            ERR_EXPORT_ERROR,
            f"Failed to write file {target}: {exc}",
            details={"path": str(target)},
        ) from exc


def write_segments_ndjson(
    segments: list[dict[str, Any]],
    workspace_dir: Path,
    context_id: str,
) -> dict[str, Any]:
    """Atomically persist full SelectionWindow list as NDJSON and return `$defs/Artifact`."""
    seg_path = workspace_dir / f"{context_id}.segments.ndjson"
    lines: list[str] = []
    for seg in segments:
        row = {
            "start": float(seg["start"]),
            "end": float(seg["end"]),
            "duration": float(seg["duration"]),
            "end_inclusive": bool(seg["end_inclusive"]),
        }
        lines.append(dumps_compact(row, pretty=False))
    payload_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    atomic_write_bytes(seg_path, payload_bytes)
    return {
        "path": str(seg_path.resolve()),
        "media_type": "application/x-ndjson",
        "bytes": len(payload_bytes),
        "rows": len(lines),
    }


def read_segments_ndjson(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    """Load `$defs/SelectionWindow` records from a persisted NDJSON artifact."""
    path_str = str(artifact.get("path") or "")
    p = Path(path_str)
    if not p.is_file():
        raise CliError(
            ERR_STALE_CONTEXT,
            f"Context segments artifact missing: {path_str}",
            details={"path": path_str},
        )
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(ERR_STALE_CONTEXT, f"Failed to read context segments: {exc}") from exc
    out: list[dict[str, Any]] = []
    for line_no, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except ValueError as exc:
            raise CliError(
                ERR_STALE_CONTEXT,
                f"Corrupt segments artifact at line {line_no}: {exc}",
            ) from exc
        if not isinstance(item, dict) or not {"start", "end", "duration", "end_inclusive"}.issubset(item.keys()):
            raise CliError(ERR_STALE_CONTEXT, f"Invalid SelectionWindow at line {line_no}")
        out.append(
            {
                "start": float(item["start"]),
                "end": float(item["end"]),
                "duration": float(item["duration"]),
                "end_inclusive": bool(item["end_inclusive"]),
            }
        )
    expected_rows = artifact.get("rows")
    if isinstance(expected_rows, int) and len(out) != expected_rows:
        raise CliError(
            ERR_STALE_CONTEXT,
            f"Segments row count mismatch (expected {expected_rows}, found {len(out)})",
        )
    return out


def save_context_manifest(
    *,
    prefix: str,
    blf_paths: list[str],
    dbc_by_channel: dict[int, str],
    source_identity: str,
    origin: dict[str, Any],
    workspace: str | None = None,
    window: dict[str, Any] | None = None,
    segments: list[dict[str, Any]] | None = None,
    derived: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Atomically write a `$defs/ContextManifest` and return `$defs/ContextRef` `{id, path}`."""
    ws_dir = default_workspace_dir(workspace)
    ctx_id = f"ctx-{prefix}-{uuid.uuid4().hex[:12]}"
    seg_artifact = (
        write_segments_ndjson(segments, ws_dir, ctx_id)
        if segments is not None
        else None
    )
    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION_V2,
        "id": ctx_id,
        "source": {
            "blf_paths": list(blf_paths),
            "dbc_by_channel": {str(ch): path for ch, path in sorted(dbc_by_channel.items())},
        },
        "source_identity": source_identity,
        "origin": {
            "unix_s": origin.get("unix_s"),
            "has_wall_clock": bool(origin.get("has_wall_clock")),
        },
        "segments": seg_artifact,
        "derived": list(derived or []),
    }
    if window is not None:
        manifest["window"] = window
    manifest_path = ws_dir / f"{ctx_id}.json"
    atomic_write_bytes(manifest_path, (dumps_compact(sanitize_json(manifest), pretty=False) + "\n").encode("utf-8"))
    return {"id": ctx_id, "path": str(manifest_path.resolve())}


def load_context_manifest(ref: dict[str, str]) -> ResolvedContext:
    """Load, validate, and verify freshness of a persisted `$defs/ContextManifest`."""
    ref_id = str(ref.get("id") or "")
    ref_path_str = str(ref.get("path") or "")
    manifest_path = Path(ref_path_str).expanduser()
    if not manifest_path.is_file():
        raise CliError(
            ERR_FILE_NOT_FOUND,
            f"Context manifest not found: {ref_path_str}",
            details={"id": ref_id, "path": ref_path_str},
        )
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(ERR_FILE_NOT_FOUND, f"Cannot read context manifest: {exc}") from exc

    data = loads_bounded(raw, max_bytes=MAX_REQUEST_BYTES)
    if not isinstance(data, dict):
        raise CliError(ERR_STALE_CONTEXT, "Context manifest root must be a JSON object")

    if data.get("schema_version") != SCHEMA_VERSION_V2:
        raise CliError(
            ERR_STALE_CONTEXT,
            f"Context manifest schema_version mismatch: {data.get('schema_version')!r}",
            details={"expected": SCHEMA_VERSION_V2, "actual": data.get("schema_version")},
        )
    if data.get("id") != ref_id:
        raise CliError(
            ERR_STALE_CONTEXT,
            f"Context manifest id mismatch (ref={ref_id!r}, file={data.get('id')!r})",
            details={"expected": ref_id, "actual": data.get("id")},
        )

    saved_identity = data.get("source_identity")
    if not isinstance(saved_identity, str) or not _HEX64_RE.match(saved_identity):
        raise CliError(ERR_STALE_CONTEXT, "Context manifest has invalid source_identity")

    source_raw = data.get("source")
    try:
        blf_paths, dbc_map = normalize_source_paths(source_raw)
    except CliError as exc:
        if exc.code == ERR_FILE_NOT_FOUND:
            raise CliError(
                ERR_STALE_CONTEXT,
                f"Context source file missing or moved: {exc.message}",
                details={"id": ref_id, "path": ref_path_str},
            ) from exc
        raise CliError(ERR_STALE_CONTEXT, f"Invalid context manifest source: {exc.message}") from exc

    current_identity = compute_source_identity(blf_paths, dbc_map)
    if current_identity != saved_identity:
        raise CliError(
            ERR_STALE_CONTEXT,
            "Source files or DBC changed since context manifest was created; re-run from source.",
            details={
                "id": ref_id,
                "expected_identity": saved_identity,
                "actual_identity": current_identity,
            },
        )

    origin = data.get("origin")
    if not isinstance(origin, dict) or "has_wall_clock" not in origin:
        raise CliError(ERR_STALE_CONTEXT, "Context manifest missing valid origin")

    manifest_window = validate_v2_window_obj(data.get("window")) if data.get("window") is not None else None
    seg_artifact = data.get("segments")
    segments: list[dict[str, Any]] | None = None
    if seg_artifact is not None:
        if not isinstance(seg_artifact, dict):
            raise CliError(ERR_STALE_CONTEXT, "Context manifest segments field must be artifact object or null")
        segments = read_segments_ndjson(seg_artifact)

    derived = data.get("derived")
    if not isinstance(derived, list):
        raise CliError(ERR_STALE_CONTEXT, "Context manifest derived field must be an array")

    return ResolvedContext(
        blf_paths=blf_paths,
        dbc_by_channel=dbc_map,
        source_identity=current_identity,
        origin={
            "unix_s": origin.get("unix_s"),
            "has_wall_clock": bool(origin.get("has_wall_clock")),
        },
        manifest_window=manifest_window,
        segments=segments,
        segments_artifact=seg_artifact,
        derived=list(derived),
        ref_id=ref_id,
        ref_path=str(manifest_path.resolve()),
    )


def resolve_v2_context(context: dict[str, Any]) -> ResolvedContext:
    """Resolve a validated `$defs/Context` (either `source` or `ref`) into a `ResolvedContext`."""
    ctx_obj = validate_v2_context_obj(context)
    req_window = ctx_obj.get("window")
    if "source" in ctx_obj:
        blf_paths, dbc_map = normalize_source_paths(ctx_obj["source"])
        ident = compute_source_identity(blf_paths, dbc_map)
        return ResolvedContext(
            blf_paths=blf_paths,
            dbc_by_channel=dbc_map,
            source_identity=ident,
            window=req_window,
        )
    resolved = load_context_manifest(ctx_obj["ref"])
    resolved.window = req_window
    return resolved


__all__ = [
    "DEFAULT_WORKSPACE_DIRNAME",
    "ResolvedContext",
    "atomic_write_bytes",
    "compute_source_identity",
    "default_workspace_dir",
    "load_context_manifest",
    "normalize_source_paths",
    "read_segments_ndjson",
    "resolve_v2_context",
    "save_context_manifest",
    "write_segments_ndjson",
]
