"""v2.0 `derive` primitive implementation (Roadmap N4).

Implements docs/AI_INTERFACE_SPEC.md Section 5 and `$defs/DeriveRequest` /
`$defs/DeriveResponse` in docs/schemas/ai_interface_v2.schema.json.
Zero Qt imports.
"""
from __future__ import annotations

import json
import re
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_EXPR_ERROR, CliError
from cli.v2_context import ResolvedContext, save_context_manifest
from cli.v2_schema import (
    MAX_DERIVED_DEFINITIONS,
    enforce_response_budget,
    map_core_error,
    v2_ok_payload,
)
from cli.v2_session import (
    compute_effective_window_rel,
    open_v2_session,
    resolve_v2_ast,
    validate_v2_alignment_obj,
)
from cli.v2_variables import extract_ast_var_refs, topological_sort_definitions

_DEF_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_DEF_KEYS = {"id", "name", "unit", "ast", "alignment"}


def _validate_derive_params(params: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "derive params must be an object")
    extra = set(params.keys()) - {"definitions"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected derive params: {sorted(extra)}")
    defs = params.get("definitions")
    if not isinstance(defs, list) or not (1 <= len(defs) <= MAX_DERIVED_DEFINITIONS):
        raise CliError(
            ERR_BAD_ARGS,
            f"params.definitions must be an array of 1..{MAX_DERIVED_DEFINITIONS} items",
        )
    seen_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for raw in defs:
        if not isinstance(raw, dict):
            raise CliError(ERR_BAD_ARGS, "Each definition must be an object")
        d_extra = set(raw.keys()) - _ALLOWED_DEF_KEYS
        if d_extra:
            raise CliError(ERR_BAD_ARGS, f"Unexpected keys in definition: {sorted(d_extra)}")
        did = raw.get("id")
        if not isinstance(did, str) or not (1 <= len(did) <= 64) or not _DEF_ID_RE.match(did):
            raise CliError(ERR_BAD_ARGS, f"Invalid definition id: {did!r}")
        if did in seen_ids:
            raise CliError(ERR_EXPR_ERROR, f"Duplicate definition id: {did!r}")
        seen_ids.add(did)

        unit = raw.get("unit")
        if not isinstance(unit, str) or len(unit) > 64:
            raise CliError(ERR_BAD_ARGS, f"Definition {did!r} requires string 'unit' (<= 64 chars)")
        name = raw.get("name")
        if name is not None and (not isinstance(name, str) or not (1 <= len(name) <= 128)):
            raise CliError(ERR_BAD_ARGS, f"Definition {did!r} name must be string (1..128 chars)")
        ast_obj = raw.get("ast")
        if not isinstance(ast_obj, dict):
            raise CliError(ERR_EXPR_ERROR, f"Definition {did!r} requires AST object")
        item: dict[str, Any] = {"id": did, "unit": unit, "ast": ast_obj}
        if name is not None:
            item["name"] = name
        if "alignment" in raw and raw["alignment"] is not None:
            item["alignment"] = raw["alignment"]
        cleaned.append(item)
    return cleaned


def _stable_calc_key(def_id: str, existing_keys: set[str]) -> str:
    base = f"calc/{def_id.lower()}"
    if base not in existing_keys:
        return base
    idx = 1
    while True:
        cand = f"{base}_{idx:02d}"
        if cand not in existing_keys:
            return cand
        idx += 1


def replay_derived_into_session(
    session: Any,
    info: dict[str, Any],
    resolved: ResolvedContext,
    origin: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Materialize any `resolved.derived` definitions from a persisted ContextManifest into `session`.

    Returns `(updated_catalog_signals, alias_map)` where `alias_map` maps definition `id -> calc/... key`.
    """
    catalog = list(info.get("signals") or [])
    alias_map: dict[str, str] = {}
    if not resolved.derived:
        return catalog, alias_map

    batch_defs: list[dict[str, Any]] = []
    for entry in resolved.derived:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "")
        defn = entry.get("definition") or {}
        did = str(defn.get("id") or "")
        if not key or not did:
            continue
        alias_map[did] = key
        d_spec: dict[str, Any] = {
            "key": key,
            "id": did,
            "unit": str(defn.get("unit") or ""),
            "ast": defn["ast"],
        }
        if defn.get("name"):
            d_spec["name"] = str(defn["name"])
        if defn.get("alignment") is not None:
            d_spec["alignment"] = defn["alignment"]
        batch_defs.append(d_spec)

    if batch_defs:
        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        spec: dict[str, Any] = {"definitions": batch_defs}
        if win_lo is not None and (win_hi is None or win_lo <= win_hi):
            spec["window_start_rel"] = float(win_lo)
        if win_hi is not None and (win_lo is None or win_lo <= win_hi):
            spec["window_end_rel"] = float(win_hi)
        if resolved.segments is not None:
            spec["parent_segments_rel"] = list(resolved.segments)
        try:
            derived_rows = session.v2_derive(json.dumps(spec, separators=(",", ":")))
        except Exception as exc:  # noqa: BLE001
            raise map_core_error(exc, stage="expr") from exc
        existing_keys = {str(s.get("key") or "") for s in catalog}
        for r in derived_rows:
            rk = str(r.get("key") or "")
            if rk and rk not in existing_keys:
                catalog.append(
                    {
                        "key": rk,
                        "signal": str(r.get("name") or rk),
                        "name": str(r.get("name") or rk),
                        "unit": str(r.get("unit") or ""),
                        "message": "Computed",
                    }
                )
                existing_keys.add(rk)
    return catalog, alias_map


def run_v2_derive(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    workspace: str | None = None,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
    return_combined_derived: bool = False,
) -> Any:
    """Execute v2.0 `derive` in Rust, register computed signals, and persist ContextManifest."""
    defs = _validate_derive_params(params)

    # Topological sort within this batch (detects direct & indirect cycles before Rust call)
    by_id = {d["id"]: d for d in defs}
    batch_id_set = set(by_id.keys())
    graph_items: list[tuple[str, set[str]]] = []
    for d in defs:
        raw_refs = set(extract_ast_var_refs(d["ast"]))
        align = d.get("alignment") or {}
        if isinstance(align, dict) and align.get("mode") == "trigger" and isinstance(align.get("key"), str):
            raw_refs.add(align["key"])
        graph_items.append((d["id"], raw_refs & batch_id_set))
    topo_ids = topological_sort_definitions(graph_items)

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> dict[str, Any]:
        catalog, alias_map = replay_derived_into_session(session, info, resolved, origin)
        existing_keys = {str(s.get("key") or "") for s in catalog}

        # Check collision with already-derived IDs from manifest
        for d in defs:
            if d["id"] in alias_map:
                raise CliError(ERR_EXPR_ERROR, f"Derived signal id {d['id']!r} already exists in context")

        rust_defs: list[dict[str, Any]] = []
        manifest_new_entries: list[dict[str, Any]] = []

        # Resolve ASTs in topological order so later definitions can reference earlier ones
        for did in topo_ids:
            d = by_id[did]
            calc_key = _stable_calc_key(did, existing_keys)
            resolved_ast, _deps = resolve_v2_ast(d["ast"], catalog, alias_map=alias_map)
            resolved_align = validate_v2_alignment_obj(d.get("alignment"), catalog, alias_map=alias_map)

            rust_def: dict[str, Any] = {
                "key": calc_key,
                "id": did,
                "unit": d["unit"],
                "ast": resolved_ast,
                "alignment": resolved_align,
            }
            if d.get("name"):
                rust_def["name"] = d["name"]
            rust_defs.append(rust_def)

            # Register into in-memory catalog & alias_map for downstream definitions in this batch
            alias_map[did] = calc_key
            existing_keys.add(calc_key)
            catalog.append(
                {
                    "key": calc_key,
                    "signal": d.get("name") or did,
                    "name": d.get("name") or did,
                    "unit": d["unit"],
                    "message": "Computed",
                }
            )

            stored_def: dict[str, Any] = {
                "id": did,
                "unit": d["unit"],
                "ast": resolved_ast,
            }
            if d.get("name"):
                stored_def["name"] = d["name"]
            if d.get("alignment") is not None:
                stored_def["alignment"] = resolved_align
            manifest_new_entries.append({"key": calc_key, "definition": stored_def})

        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        if win_lo is not None and win_hi is not None and win_lo > win_hi:
            out_signals = [
                {
                    "key": rd["key"],
                    "name": rd.get("name") or rd["id"],
                    "unit": rd["unit"],
                    "count": 0,
                    "valid_count": 0,
                }
                for rd in rust_defs
            ]
        else:
            batch_spec: dict[str, Any] = {"definitions": rust_defs}
            if win_lo is not None:
                batch_spec["window_start_rel"] = float(win_lo)
            if win_hi is not None:
                batch_spec["window_end_rel"] = float(win_hi)
            if resolved.segments is not None:
                batch_spec["parent_segments_rel"] = list(resolved.segments)
            try:
                rows = session.v2_derive(json.dumps(batch_spec, separators=(",", ":")))
            except Exception as exc:  # noqa: BLE001
                raise map_core_error(exc, stage="expr") from exc
            # Return signals in the original requested `definitions` order
            row_by_key = {str(r["key"]): r for r in rows}
            key_by_id = {entry["definition"]["id"]: entry["key"] for entry in manifest_new_entries}
            out_signals = []
            for d in defs:
                rk = key_by_id[d["id"]]
                r = row_by_key[rk]
                out_signals.append(
                    {
                        "key": str(r["key"]),
                        "name": str(r["name"]),
                        "unit": str(r["unit"]),
                        "count": max(0, int(r["count"])),
                        "valid_count": max(0, int(r["valid_count"])),
                    }
                )

        combined_derived = list(resolved.derived) + manifest_new_entries
        ctx_ref = save_context_manifest(
            prefix="derive",
            blf_paths=resolved.blf_paths,
            dbc_by_channel=resolved.dbc_by_channel,
            source_identity=resolved.source_identity,
            origin=origin,
            workspace=workspace,
            window=resolved.window if resolved.segments is None else None,
            segments=resolved.segments,
            derived=combined_derived,
        )

        payload = v2_ok_payload(
            "derive",
            origin,
            {
                "signals": out_signals,
                "context_ref": ctx_ref,
            },
            total_matched=len(out_signals),
            returned=len(out_signals),
            truncated=False,
        )
        enforced = enforce_response_budget(payload, items_path=None)
        if return_combined_derived:
            return enforced, combined_derived
        return enforced

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["replay_derived_into_session", "run_v2_derive"]
