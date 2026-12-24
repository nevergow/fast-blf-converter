"""Stage C (C5): Lightweight versioned `.fbc` Project Session serialization, loading, and relocation.

Strictly conforms to `docs/schemas/fbc_project_v1.schema.json`:
- Never embeds raw waveform arrays into `.fbc`.
- Prefers relative paths relative to the `.fbc` file directory (falling back to absolute across drives)
  with SHA-256 & byte-size identity metadata for BLF, DBC, and external Excel/CSV files.
- Saves & restores: BLF/MDF files, DBC channel map, external sources + recipes + Δt + origin,
  Toolbox mapping snapshot, computed signals, named variables, reference lines, signal selection/visibility,
  lane heights, view mode, multi-tab layout, x-range, and A/B cursors.
- Supports missing-file detection, manual relocation with fingerprint re-verification, and safe partial restore
  without corrupting an already-open workspace. Preserves legacy `.json` presets 100%.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_FILE_NOT_FOUND, MAX_REQUEST_BYTES, CliError, loads_bounded

FBC_SCHEMA_VERSION = "1.0"
FBC_EXTENSION = ".fbc"

_ALLOWED_FBC_KEYS = {
    "schema_version",
    "app_version",
    "name",
    "created_at",
    "updated_at",
    "blf_sources",
    "dbc_by_channel",
    "external_sources",
    "mapping_snapshot",
    "computed_signals",
    "variables",
    "reference_lines",
    "view_state",
    "annotations",
}


def is_fbc_project_path(path: str | Path) -> bool:
    return Path(path).suffix.lower() == FBC_EXTENSION


def _file_identity(path: str | Path) -> tuple[str | None, int | None]:
    p = Path(path).expanduser()
    if not p.is_file():
        return None, None
    size = p.stat().st_size
    h = hashlib.sha256()
    with p.open("rb") as fh:
        # Hash up to full file for <= 16 MiB (DBC/recipes/normal logs) or fast head+tail+size for huge BLFs
        if size <= 16 * 1024 * 1024:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        else:
            h.update(fh.read(1024 * 1024))
            fh.seek(max(0, size - 1024 * 1024))
            h.update(fh.read(1024 * 1024))
            h.update(str(size).encode("ascii"))
    return h.hexdigest(), size


def _encode_path(target: str | Path, project_dir: Path) -> tuple[str, bool]:
    abs_target = Path(target).expanduser().resolve()
    try:
        rel = os.path.relpath(str(abs_target), str(project_dir.resolve()))
        return Path(rel).as_posix(), True
    except ValueError:
        # Cross-drive on Windows: keep absolute path
        return str(abs_target), False


def _decode_path(stored_path: str, is_relative: bool, project_dir: Path) -> Path:
    p = Path(stored_path)
    if is_relative or not p.is_absolute():
        return (project_dir / p).resolve()
    return p.expanduser().resolve()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".fbc-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def validate_fbc_project(obj: Any) -> dict[str, Any]:
    """Strictly validate a loaded `.fbc` project dict against `fbc_project_v1.schema.json`."""
    if not isinstance(obj, dict):
        raise CliError(ERR_BAD_ARGS, ".fbc 工程文件根节点必须为 JSON 对象")
    extra = set(obj.keys()) - _ALLOWED_FBC_KEYS
    if extra:
        raise CliError(ERR_BAD_ARGS, f".fbc 工程文件包含未知字段：{sorted(extra)}")
    if obj.get("schema_version") != FBC_SCHEMA_VERSION:
        raise CliError(
            ERR_BAD_ARGS,
            f"不支持的 .fbc 工程版本：{obj.get('schema_version')!r}（当前支持 {FBC_SCHEMA_VERSION!r}）",
        )
    for req in (
        "created_at",
        "updated_at",
        "blf_sources",
        "dbc_by_channel",
        "external_sources",
        "computed_signals",
        "variables",
        "reference_lines",
        "view_state",
    ):
        if req not in obj:
            raise CliError(ERR_BAD_ARGS, f".fbc 工程文件缺少必填字段：{req}")
    if not isinstance(obj["blf_sources"], list) or not isinstance(obj["external_sources"], list):
        raise CliError(ERR_BAD_ARGS, ".fbc blf_sources/external_sources 必须为数组")
    if not isinstance(obj["dbc_by_channel"], dict) or not isinstance(obj["view_state"], dict):
        raise CliError(ERR_BAD_ARGS, ".fbc dbc_by_channel/view_state 必须为对象")
    # Guard against accidental embedded raw waveform arrays
    for bad_key in ("samples", "frames", "raw_times", "raw_values"):
        if bad_key in obj["view_state"]:
            raise CliError(ERR_BAD_ARGS, f".fbc 禁止内嵌原始波形数组字段：{bad_key}")
    annotations = obj.get("annotations")
    if annotations is not None:
        if not isinstance(annotations, list):
            raise CliError(ERR_BAD_ARGS, ".fbc annotations 必须为数组")
        if len(annotations) > 2000:
            raise CliError(ERR_BAD_ARGS, ".fbc annotations 数量不能超过 2000")
        for index, item in enumerate(annotations):
            if not isinstance(item, dict):
                raise CliError(ERR_BAD_ARGS, f".fbc annotations[{index}] 必须为对象")
            for key in ("start", "end"):
                value = item.get(key)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                ):
                    raise CliError(
                        ERR_BAD_ARGS,
                        f".fbc annotations[{index}].{key} 必须为有限数字",
                    )
            if float(item["end"]) < float(item["start"]):
                raise CliError(
                    ERR_BAD_ARGS,
                    f".fbc annotations[{index}] 的结束时间不能早于开始时间",
                )
            for key in ("label", "note", "color", "id"):
                if key in item and not isinstance(item[key], str):
                    raise CliError(
                        ERR_BAD_ARGS,
                        f".fbc annotations[{index}].{key} 必须为字符串",
                    )
    return obj


def build_fbc_project(
    *,
    project_path: str | Path,
    blf_paths: list[str],
    dbc_by_channel: dict[int, str],
    external_sources: list[dict[str, Any]],
    computed_signals: list[dict[str, Any]],
    variables: list[dict[str, Any]],
    reference_lines: list[dict[str, Any]],
    view_state: dict[str, Any],
    annotations: list[dict[str, Any]] | None = None,
    mapping_snapshot: dict[str, Any] | None = None,
    name: str | None = None,
    app_version: str = "2.0.5",
    created_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a schema-valid `.fbc` project payload with relative paths and file fingerprints."""
    proj_path = Path(project_path).expanduser().resolve()
    proj_dir = proj_path.parent
    now_iso = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")

    blf_entries: list[dict[str, Any]] = []
    for bp in blf_paths:
        enc_p, is_rel = _encode_path(bp, proj_dir)
        sha, sz = _file_identity(bp)
        blf_entries.append({"path": enc_p, "is_relative": is_rel, "sha256": sha, "size_bytes": sz})

    dbc_entries: dict[str, dict[str, Any]] = {}
    for ch, dp in sorted(dbc_by_channel.items()):
        enc_p, is_rel = _encode_path(dp, proj_dir)
        sha, _sz = _file_identity(dp)
        dbc_entries[str(int(ch))] = {"path": enc_p, "is_relative": is_rel, "sha256": sha}

    ext_entries: list[dict[str, Any]] = []
    for es in external_sources:
        enc_p, is_rel = _encode_path(es["path"], proj_dir)
        sha, sz = _file_identity(es["path"])
        entry: dict[str, Any] = {
            "source_id": str(es["source_id"]),
            "path": enc_p,
            "is_relative": is_rel,
            "sha256": sha or es.get("file_sha256"),
            "size_bytes": sz,
            "sheet_name": es.get("sheet_name"),
            "origin_unix_s": es.get("origin_unix_s"),
            "time_offset_s": float(es.get("time_offset_s", 0.0)),
            "recipe": dict(es["recipe"]),
        }
        display_name = es.get("display_name")
        if isinstance(display_name, str) and display_name.strip():
            entry["display_name"] = display_name[:256]
        merged_from = es.get("merged_from")
        if isinstance(merged_from, list) and merged_from:
            segs_out: list[dict[str, Any]] = []
            for snap in merged_from[:64]:
                if not isinstance(snap, dict):
                    continue
                snap_out = dict(snap)
                sp = snap_out.get("path")
                if isinstance(sp, str) and sp:
                    enc_snap, rel_snap = _encode_path(sp, proj_dir)
                    snap_out["path"] = enc_snap
                    snap_out["is_relative"] = rel_snap
                segs_out.append(snap_out)
            entry["merged_from"] = segs_out
            entry["merge_policy"] = str(es.get("merge_policy") or "prefer_later")
            entry["gap_threshold_s"] = float(es.get("gap_threshold_s", 1.0))
        gaps = es.get("gaps")
        if isinstance(gaps, list) and gaps:
            try:
                entry["gaps"] = [[float(g[0]), float(g[1])] for g in gaps[:512]]
            except (TypeError, ValueError, IndexError):
                pass
        seg_info = es.get("segments_info")
        if isinstance(seg_info, list) and seg_info:
            entry["segments_info"] = [dict(x) for x in seg_info[:64] if isinstance(x, dict)]
        ext_entries.append(entry)

    payload: dict[str, Any] = {
        "schema_version": FBC_SCHEMA_VERSION,
        "app_version": str(app_version),
        "name": (name or proj_path.stem)[:256],
        "created_at": created_at or now_iso,
        "updated_at": now_iso,
        "blf_sources": blf_entries,
        "dbc_by_channel": dbc_entries,
        "external_sources": ext_entries,
        "mapping_snapshot": mapping_snapshot,
        "computed_signals": list(computed_signals or []),
        "variables": list(variables or []),
        "reference_lines": list(reference_lines or []),
        "view_state": dict(view_state or {}),
        "annotations": list(annotations or []),
    }
    return validate_fbc_project(payload)


def save_fbc_project(project_path: str | Path, payload: dict[str, Any]) -> Path:
    dest = Path(project_path).expanduser().resolve()
    validated = validate_fbc_project(payload)
    _atomic_write_json(dest, validated)
    return dest


def load_fbc_project(project_path: str | Path) -> dict[str, Any]:
    """Read, validate, and resolve paths & missing-file status for a `.fbc` project."""
    proj_path = Path(project_path).expanduser().resolve()
    if not proj_path.is_file():
        raise CliError(ERR_FILE_NOT_FOUND, f"找不到工程文件：{project_path}")
    try:
        raw = proj_path.read_text(encoding="utf-8")
        obj = loads_bounded(raw, max_bytes=MAX_REQUEST_BYTES * 8)
    except CliError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CliError(ERR_BAD_ARGS, f"无法解析 .fbc 工程文件（可能已损坏）：{exc}") from exc

    validated = validate_fbc_project(obj)
    proj_dir = proj_path.parent

    resolved_blfs: list[dict[str, Any]] = []
    missing_items: list[dict[str, Any]] = []
    fingerprint_warnings: list[str] = []

    for idx, item in enumerate(validated["blf_sources"]):
        full = _decode_path(item["path"], bool(item.get("is_relative", True)), proj_dir)
        exists = full.is_file()
        cur_sha, _sz = _file_identity(full) if exists else (None, None)
        sha_ok = (not item.get("sha256")) or (cur_sha == item.get("sha256"))
        if not exists:
            missing_items.append({"kind": "blf", "index": idx, "stored_path": item["path"], "expected_path": str(full)})
        elif not sha_ok:
            fingerprint_warnings.append(f"BLF 文件内容已变更：{full.name}")
        resolved_blfs.append({**item, "resolved_path": str(full), "exists": exists, "fingerprint_ok": sha_ok})

    resolved_dbcs: dict[int, dict[str, Any]] = {}
    for ch_s, item in validated["dbc_by_channel"].items():
        ch = int(ch_s)
        full = _decode_path(item["path"], bool(item.get("is_relative", True)), proj_dir)
        exists = full.is_file()
        cur_sha, _sz = _file_identity(full) if exists else (None, None)
        sha_ok = (not item.get("sha256")) or (cur_sha == item.get("sha256"))
        if not exists:
            missing_items.append({"kind": "dbc", "channel": ch, "stored_path": item["path"], "expected_path": str(full)})
        elif not sha_ok:
            fingerprint_warnings.append(f"CH{ch} DBC 指纹已变更：{full.name}")
        resolved_dbcs[ch] = {**item, "resolved_path": str(full), "exists": exists, "fingerprint_ok": sha_ok}

    resolved_exts: list[dict[str, Any]] = []
    for idx, item in enumerate(validated["external_sources"]):
        full = _decode_path(item["path"], bool(item.get("is_relative", True)), proj_dir)
        exists = full.is_file()
        cur_sha, _sz = _file_identity(full) if exists else (None, None)
        sha_ok = (not item.get("sha256")) or (cur_sha == item.get("sha256"))
        if not exists:
            missing_items.append(
                {
                    "kind": "external",
                    "index": idx,
                    "source_id": item["source_id"],
                    "stored_path": item["path"],
                    "expected_path": str(full),
                }
            )
        elif not sha_ok:
            fingerprint_warnings.append(f"外部台架文件内容已变更：{full.name}")
        resolved_item = {**item, "resolved_path": str(full), "exists": exists, "fingerprint_ok": sha_ok}
        if isinstance(item.get("merged_from"), list):
            segs_resolved: list[dict[str, Any]] = []
            for snap in item["merged_from"]:
                if not isinstance(snap, dict):
                    continue
                snap = dict(snap)
                sp = snap.get("path")
                if isinstance(sp, str) and sp:
                    try:
                        snap["path"] = str(
                            _decode_path(sp, bool(snap.get("is_relative", True)), proj_dir)
                        )
                    except Exception:  # noqa: BLE001
                        pass
                segs_resolved.append(snap)
            resolved_item["merged_from"] = segs_resolved
        resolved_exts.append(resolved_item)

    return {
        "project_path": str(proj_path),
        "project": validated,
        "resolved_blfs": resolved_blfs,
        "resolved_dbcs": resolved_dbcs,
        "resolved_externals": resolved_exts,
        "missing": missing_items,
        "fingerprint_warnings": fingerprint_warnings,
    }


def relocate_source_in_project(
    loaded: dict[str, Any],
    *,
    kind: str,
    new_path: str | Path,
    index: int | None = None,
    channel: int | None = None,
) -> dict[str, Any]:
    """Update a missing source path inside a loaded project, re-verifying SHA-256 identity."""
    proj_path = Path(loaded["project_path"]).resolve()
    proj_dir = proj_path.parent
    new_abs = Path(new_path).expanduser().resolve()
    if not new_abs.is_file():
        raise CliError(ERR_FILE_NOT_FOUND, f"重定位目标文件不存在：{new_path}")
    enc_p, is_rel = _encode_path(new_abs, proj_dir)
    new_sha, new_sz = _file_identity(new_abs)

    proj = loaded["project"]
    if kind == "blf" and index is not None:
        item = proj["blf_sources"][index]
        expected_sha = item.get("sha256")
        item["path"] = enc_p
        item["is_relative"] = is_rel
        item["size_bytes"] = new_sz
        if not expected_sha:
            item["sha256"] = new_sha
    elif kind == "dbc" and channel is not None:
        item = proj["dbc_by_channel"][str(int(channel))]
        item["path"] = enc_p
        item["is_relative"] = is_rel
    elif kind == "external" and index is not None:
        item = proj["external_sources"][index]
        item["path"] = enc_p
        item["is_relative"] = is_rel
        item["size_bytes"] = new_sz
    else:
        raise CliError(ERR_BAD_ARGS, f"无效的重定位目标：{kind}")

    # Persist updated reference and re-load resolved state
    save_fbc_project(proj_path, proj)
    return load_fbc_project(proj_path)


__all__ = [
    "FBC_EXTENSION",
    "FBC_SCHEMA_VERSION",
    "build_fbc_project",
    "is_fbc_project_path",
    "load_fbc_project",
    "relocate_source_in_project",
    "save_fbc_project",
    "validate_fbc_project",
]
