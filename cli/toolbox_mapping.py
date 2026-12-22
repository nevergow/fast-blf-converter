"""Toolbox v1.0 standard signal roles, `mapping.json` validator, and persistence (Roadmap N9).

Strictly implements `docs/TOOLBOX_DEV.md` §2–§3 and `$defs/Mapping` / `$defs/Binding`
in `docs/schemas/toolbox_v1.schema.json`. Zero Qt imports.
"""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_FILE_NOT_FOUND, CliError, dumps_compact, loads_bounded
from cli.v2_context import atomic_write_bytes

TOOLBOX_SCHEMA_VERSION = "1.0"
CANONICAL_CURRENT_DIRECTION = "charge_positive"

ROLE_CANONICAL_UNIT: dict[str, str] = {
    "pack_voltage": "V",
    "pack_current": "A",
    "pack_power": "W",
    "soc": "%",
    "pack_mode": "enum",
    "max_cell_temp": "°C",
    "min_cell_temp": "°C",
    "max_cell_voltage": "V",
    "min_cell_voltage": "V",
    "cell_voltages": "V",
}
MULTI_VALUE_ROLES = {"cell_voltages"}
DIRECTIONAL_ROLES = {"pack_current", "pack_power"}
VALID_DIRECTIONS = ("charge_positive", "discharge_positive", "unknown")

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ALLOWED_MAPPING_KEYS = {
    "schema_version",
    "dbc_fingerprints",
    "canonical_current_direction",
    "bindings",
}
_ALLOWED_FP_KEYS = {"channel", "sha256", "path"}
_ALLOWED_BINDING_KEYS = {
    "signal_key",
    "source_name",
    "frame_id",
    "role",
    "source_unit",
    "unit",
    "factor",
    "offset",
    "sign",
    "source_current_direction",
    "confidence",
    "review_required",
    "review_reason",
    "element_index",
}


def compute_file_sha256(path: str | Path) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        raise CliError(ERR_FILE_NOT_FOUND, f"DBC file not found for SHA-256 fingerprint: {path}")
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def normalize_physical_value(val: float, *, factor: float, offset: float, sign: int) -> float:
    """Apply canonical Toolbox transformation: `sign * (phys * factor + offset)`."""
    return float(sign) * (float(val) * float(factor) + float(offset))


def validate_mapping(
    mapping: Any,
    *,
    dbc_by_channel: dict[int, str] | None = None,
    catalog_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Validate a Toolbox v1.0 `mapping.json` object against schema & semantic invariants.

    Returns the normalized validated mapping dict; raises `CliError(ERR_BAD_ARGS)` on any
    schema, unit, sign, duplicate-role, fingerprint, or unknown-direction violation.
    """
    if not isinstance(mapping, dict):
        raise CliError(ERR_BAD_ARGS, "mapping must be a JSON object")
    extra = set(mapping.keys()) - _ALLOWED_MAPPING_KEYS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected keys in mapping: {sorted(extra)}")
    if mapping.get("schema_version") != TOOLBOX_SCHEMA_VERSION:
        raise CliError(ERR_BAD_ARGS, f"mapping.schema_version must be {TOOLBOX_SCHEMA_VERSION!r}")
    if mapping.get("canonical_current_direction") != CANONICAL_CURRENT_DIRECTION:
        raise CliError(
            ERR_BAD_ARGS,
            f"mapping.canonical_current_direction must be {CANONICAL_CURRENT_DIRECTION!r}",
        )

    raw_fps = mapping.get("dbc_fingerprints")
    if not isinstance(raw_fps, list) or not (1 <= len(raw_fps) <= 64):
        raise CliError(ERR_BAD_ARGS, "mapping.dbc_fingerprints must be an array of 1..64 entries")
    fp_by_ch: dict[int, str] = {}
    clean_fps: list[dict[str, Any]] = []
    for idx, fp in enumerate(raw_fps):
        if not isinstance(fp, dict):
            raise CliError(ERR_BAD_ARGS, f"dbc_fingerprints[{idx}] must be an object")
        fp_extra = set(fp.keys()) - _ALLOWED_FP_KEYS
        if fp_extra:
            raise CliError(ERR_BAD_ARGS, f"Unexpected keys in dbc_fingerprints[{idx}]: {sorted(fp_extra)}")
        ch = fp.get("channel")
        if isinstance(ch, bool) or not isinstance(ch, int) or not (1 <= ch <= 64):
            raise CliError(ERR_BAD_ARGS, f"dbc_fingerprints[{idx}].channel must be integer 1..64")
        sha = fp.get("sha256")
        if not isinstance(sha, str) or not _HEX64_RE.match(sha):
            raise CliError(ERR_BAD_ARGS, f"dbc_fingerprints[{idx}].sha256 must be 64-char lowercase hex")
        if ch in fp_by_ch:
            raise CliError(ERR_BAD_ARGS, f"Duplicate channel {ch} in dbc_fingerprints")
        fp_by_ch[ch] = sha
        entry: dict[str, Any] = {"channel": ch, "sha256": sha}
        if "path" in fp:
            pth = fp["path"]
            if not isinstance(pth, str) or not (1 <= len(pth) <= 4096):
                raise CliError(ERR_BAD_ARGS, f"dbc_fingerprints[{idx}].path must be a non-empty string")
            entry["path"] = pth
        clean_fps.append(entry)

    # Cross-check DBC byte fingerprints if active dbc_by_channel was supplied
    if dbc_by_channel:
        mismatches: list[dict[str, Any]] = []
        for ch, expected_sha in fp_by_ch.items():
            actual_path = dbc_by_channel.get(ch)
            if not actual_path:
                mismatches.append({"channel": ch, "reason": "missing_channel_dbc"})
                continue
            actual_sha = compute_file_sha256(actual_path)
            if actual_sha != expected_sha:
                mismatches.append(
                    {
                        "channel": ch,
                        "expected_sha256": expected_sha,
                        "actual_sha256": actual_sha,
                        "reason": "dbc_sha256_mismatch",
                    }
                )
        if mismatches:
            raise CliError(
                ERR_BAD_ARGS,
                "DBC fingerprint mismatch between mapping.json and active source context; re-verify mapping",
                details={"fingerprint_mismatches": mismatches},
            )

    raw_bindings = mapping.get("bindings")
    if not isinstance(raw_bindings, list) or not (1 <= len(raw_bindings) <= 4096):
        raise CliError(ERR_BAD_ARGS, "mapping.bindings must be an array of 1..4096 bindings")

    seen_single_roles: set[str] = set()
    seen_cell_indices: set[int] = set()
    clean_bindings: list[dict[str, Any]] = []
    missing_keys: list[str] = []

    for idx, b in enumerate(raw_bindings):
        if not isinstance(b, dict):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] must be an object")
        b_extra = set(b.keys()) - _ALLOWED_BINDING_KEYS
        if b_extra:
            raise CliError(ERR_BAD_ARGS, f"Unexpected keys in bindings[{idx}]: {sorted(b_extra)}")

        sig_key = b.get("signal_key")
        src_name = b.get("source_name")
        role = b.get("role")
        src_unit = b.get("source_unit")
        unit = b.get("unit")
        factor = b.get("factor")
        offset = b.get("offset")
        sign = b.get("sign")
        conf = b.get("confidence")
        rev_req = b.get("review_required")

        if not isinstance(sig_key, str) or not (1 <= len(sig_key) <= 512):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].signal_key must be non-empty string")
        if not isinstance(src_name, str) or not (1 <= len(src_name) <= 512):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].source_name must be non-empty string")
        if role not in ROLE_CANONICAL_UNIT:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].role {role!r} is not a standard role")
        if not isinstance(src_unit, str) or len(src_unit) > 64:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].source_unit must be string <= 64 chars")
        expected_unit = ROLE_CANONICAL_UNIT[role]
        if unit != expected_unit:
            raise CliError(
                ERR_BAD_ARGS,
                f"bindings[{idx}] role {role!r} requires canonical unit {expected_unit!r}, got {unit!r}",
            )
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not math.isfinite(float(factor)) or float(factor) == 0.0:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].factor must be finite non-zero number")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not math.isfinite(float(offset)):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].offset must be finite number")
        if isinstance(sign, bool) or sign not in (1, -1):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].sign must be 1 or -1")
        if role not in DIRECTIONAL_ROLES and sign != 1:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] role {role!r} does not allow sign=-1")
        if role == "pack_mode" and (float(factor) != 1.0 or float(offset) != 0.0 or sign != 1):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] enum role 'pack_mode' requires factor=1, offset=0, sign=1")
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].confidence must be number in [0, 1]")
        if not isinstance(rev_req, bool):
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].review_required must be boolean")

        # Role cardinality & element_index rules
        if role in MULTI_VALUE_ROLES:
            el_idx = b.get("element_index")
            if isinstance(el_idx, bool) or not isinstance(el_idx, int) or el_idx < 0:
                raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] role {role!r} requires integer element_index >= 0")
            if el_idx in seen_cell_indices:
                raise CliError(ERR_BAD_ARGS, f"Duplicate element_index {el_idx} for role {role!r}")
            seen_cell_indices.add(el_idx)
        else:
            if "element_index" in b:
                raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] role {role!r} must not set element_index")
            if role in seen_single_roles:
                raise CliError(ERR_BAD_ARGS, f"Duplicate binding for single-valued role {role!r}")
            seen_single_roles.add(role)

        # Current direction checks
        src_dir = b.get("source_current_direction")
        if role == "pack_current":
            if src_dir not in VALID_DIRECTIONS:
                raise CliError(
                    ERR_BAD_ARGS,
                    f"bindings[{idx}] role 'pack_current' requires source_current_direction in {VALID_DIRECTIONS}",
                )
        elif src_dir is not None and src_dir not in VALID_DIRECTIONS:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].source_current_direction invalid: {src_dir!r}")

        if src_dir == "unknown" and not rev_req:
            raise CliError(
                ERR_BAD_ARGS,
                f"bindings[{idx}] with source_current_direction='unknown' must set review_required=true",
            )
        if src_dir == "charge_positive" and sign != 1:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] charge_positive expects sign=1")
        if src_dir == "discharge_positive" and sign != -1:
            raise CliError(ERR_BAD_ARGS, f"bindings[{idx}] discharge_positive expects sign=-1")

        if catalog_keys is not None and sig_key not in catalog_keys:
            missing_keys.append(sig_key)

        cb: dict[str, Any] = {
            "signal_key": sig_key,
            "source_name": src_name,
            "role": role,
            "source_unit": src_unit,
            "unit": unit,
            "factor": float(factor),
            "offset": float(offset),
            "sign": int(sign),
            "confidence": float(conf),
            "review_required": rev_req,
        }
        if "frame_id" in b:
            fid = b["frame_id"]
            if not isinstance(fid, str) or not (1 <= len(fid) <= 32):
                raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].frame_id must be string 1..32 chars")
            cb["frame_id"] = fid
        if src_dir is not None:
            cb["source_current_direction"] = src_dir
        if "review_reason" in b:
            rr = b["review_reason"]
            if not isinstance(rr, str) or len(rr) > 512:
                raise CliError(ERR_BAD_ARGS, f"bindings[{idx}].review_reason must be string <= 512 chars")
            cb["review_reason"] = rr
        if role in MULTI_VALUE_ROLES:
            cb["element_index"] = int(b["element_index"])
        clean_bindings.append(cb)

    if missing_keys:
        raise CliError(
            ERR_BAD_ARGS,
            f"mapping.bindings references signals absent from active source catalog: {missing_keys[:8]}",
            details={"missing_signals": missing_keys[:32]},
        )

    return {
        "schema_version": TOOLBOX_SCHEMA_VERSION,
        "dbc_fingerprints": clean_fps,
        "canonical_current_direction": CANONICAL_CURRENT_DIRECTION,
        "bindings": clean_bindings,
    }


def _toolbox_mappings_root() -> Path:
    try:
        from gui import presets as preset_store
    except ImportError:
        import presets as preset_store  # type: ignore
    return Path(preset_store.config_dir()) / "toolbox" / "mappings"


def save_mapping(mapping_id: str, mapping: dict[str, Any]) -> Path:
    """Validate and atomically persist `mapping.json` under `<config_dir>/toolbox/mappings/<id>/mapping.json`."""
    mid = str(mapping_id or "").strip()
    if not _SAFE_ID_RE.match(mid):
        raise CliError(ERR_BAD_ARGS, f"Invalid mapping_id {mapping_id!r}; expected [A-Za-z0-9._-]{{1,64}}")
    validated = validate_mapping(mapping)
    dest = _toolbox_mappings_root() / mid / "mapping.json"
    atomic_write_bytes(dest, (dumps_compact(validated, pretty=True) + "\n").encode("utf-8"))
    return dest


def load_mapping(path_or_id: str | Path) -> dict[str, Any]:
    """Load and validate a `mapping.json` from either an explicit file path or a saved `mapping_id`."""
    p = Path(path_or_id).expanduser()
    if not p.is_file():
        cand = _toolbox_mappings_root() / str(path_or_id).strip() / "mapping.json"
        if cand.is_file():
            p = cand
        else:
            raise CliError(ERR_FILE_NOT_FOUND, f"Toolbox mapping not found: {path_or_id}")
    raw = p.read_text(encoding="utf-8")
    obj = loads_bounded(raw)
    return validate_mapping(obj)


def generate_mapping_draft(
    dbc_by_channel: dict[int, str],
    catalog_signals: list[dict[str, Any]],
) -> dict[str, Any]:
    """Generate a schema-valid draft `mapping.json` from inspected signals (marking uncertain entries for review)."""
    fps = [
        {
            "channel": int(ch),
            "sha256": compute_file_sha256(path),
            "path": str(Path(path).expanduser().resolve()),
        }
        for ch, path in sorted(dbc_by_channel.items())
    ]
    bindings: list[dict[str, Any]] = []
    assigned: set[str] = set()

    def _try_match(role: str, patterns: tuple[str, ...], unit_hint: tuple[str, ...]) -> None:
        if role in assigned:
            return
        for sig in catalog_signals:
            nm = str(sig.get("signal") or sig.get("name") or "")
            key = str(sig.get("key") or "")
            su = str(sig.get("unit") or "")
            low = nm.lower()
            if not key or not any(p in low for p in patterns):
                continue
            factor = 1.0
            offset = 0.0
            canon_u = ROLE_CANONICAL_UNIT[role]
            if canon_u == "V" and su.lower() == "mv":
                factor = 0.001
            elif canon_u == "W" and su.lower() == "kw":
                factor = 1000.0
            elif canon_u == "°C" and su.upper() == "K":
                offset = -273.15
            b: dict[str, Any] = {
                "signal_key": key,
                "source_name": nm,
                "role": role,
                "source_unit": su,
                "unit": canon_u,
                "factor": factor,
                "offset": offset,
                "sign": 1,
                "confidence": 0.8 if (not unit_hint or su.lower() in unit_hint) else 0.55,
                "review_required": True,
                "review_reason": "自动草稿，请人工核对角色、单位换算及方向",
            }
            if sig.get("frame_id"):
                b["frame_id"] = str(sig["frame_id"])
            if role == "pack_current":
                b["source_current_direction"] = "unknown"
            bindings.append(b)
            assigned.add(role)
            return

    _try_match("pack_voltage", ("packvolt", "pack_v", "voltage", "battv"), ("v", "mv"))
    _try_match("pack_current", ("packcurr", "pack_i", "current", "batti"), ("a", "ma"))
    _try_match("soc", ("soc",), ("%",))
    _try_match("pack_mode", ("mode", "state"), ("",))
    _try_match("max_cell_temp", ("tempmax", "maxtemp", "temp"), ("°c", "c", "degc", "k"))

    if not bindings and catalog_signals:
        s0 = catalog_signals[0]
        bindings.append(
            {
                "signal_key": str(s0.get("key") or ""),
                "source_name": str(s0.get("signal") or s0.get("name") or ""),
                "role": "pack_voltage",
                "source_unit": str(s0.get("unit") or ""),
                "unit": "V",
                "factor": 1.0,
                "offset": 0.0,
                "sign": 1,
                "confidence": 0.3,
                "review_required": True,
                "review_reason": "未自动匹配到标准角色，请人工指定",
            }
        )

    return validate_mapping(
        {
            "schema_version": TOOLBOX_SCHEMA_VERSION,
            "dbc_fingerprints": fps,
            "canonical_current_direction": CANONICAL_CURRENT_DIRECTION,
            "bindings": bindings,
        }
    )


__all__ = [
    "CANONICAL_CURRENT_DIRECTION",
    "DIRECTIONAL_ROLES",
    "MULTI_VALUE_ROLES",
    "ROLE_CANONICAL_UNIT",
    "TOOLBOX_SCHEMA_VERSION",
    "compute_file_sha256",
    "generate_mapping_draft",
    "load_mapping",
    "normalize_physical_value",
    "save_mapping",
    "validate_mapping",
]
