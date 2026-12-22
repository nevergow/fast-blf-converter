"""Named computed variables core: stable keys, dependency topology, cycle detection,
upstream invalidation, and DBC-fingerprint binding recovery (Roadmap N4 / N8).

Zero Qt imports — shared between headless v2 services and the N8 formula editor GUI.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_EXPR_ERROR, CliError, dumps_compact, loads_bounded
from cli.v2_context import atomic_write_bytes
from cli.v2_expr_parse import parse_v2_expr_text

VARIABLES_SCHEMA_VERSION = "1.0"
VARIABLES_FILENAME = "formula_variables.v1"
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_]+")


def compute_dbc_fingerprint(dbc_path: str | Path) -> str:
    """Compute canonical lowercase 64-hex SHA-256 fingerprint of raw DBC file bytes."""
    p = Path(dbc_path).expanduser()
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def make_stable_var_key(var_id: str) -> str:
    slug = _SAFE_ID_RE.sub("_", str(var_id or "").strip()).strip("_")
    if not slug:
        slug = f"var_{uuid.uuid4().hex[:8]}"
    return f"calc/var_{slug}"


def extract_ast_var_refs(ast_node: dict[str, Any]) -> list[str]:
    """Collect ordered unique `var.key` references from a v2 AST."""
    seen: set[str] = set()
    out: list[str] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        op = node.get("op")
        if op == "var":
            k = str(node.get("key") or "").strip()
            if k and k not in seen:
                seen.add(k)
                out.append(k)
        elif op == "call":
            for arg in (node.get("args") or []):
                _walk(arg)

    _walk(ast_node)
    return out


def extract_ast_glob_refs(ast_node: dict[str, Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        op = node.get("op")
        if op == "glob":
            p = str(node.get("pattern") or "").strip()
            if p and p not in seen:
                seen.add(p)
                out.append(p)
        elif op == "call":
            for arg in (node.get("args") or []):
                _walk(arg)

    _walk(ast_node)
    return out


def topological_sort_definitions(
    items: list[tuple[str, set[str]]],
) -> list[str]:
    """Topologically sort `(node_id, dependency_ids)` pairs.

    Raises `CliError(ERR_EXPR_ERROR)` with explicit cycle path on direct or indirect cycles.
    Preserves input order among independent nodes.
    """
    order_index = {nid: idx for idx, (nid, _) in enumerate(items)}
    node_set = set(order_index.keys())
    deps_map: dict[str, set[str]] = {}
    dependents: dict[str, list[str]] = {nid: [] for nid, _ in items}
    indegree: dict[str, int] = {}

    for nid, deps in items:
        if nid in deps:
            raise CliError(
                ERR_EXPR_ERROR,
                f"Circular variable reference detected: {nid} -> {nid}",
                details={"cycle": [nid, nid]},
            )
        local_deps = {d for d in deps if d in node_set}
        deps_map[nid] = local_deps
        indegree[nid] = len(local_deps)
        for d in local_deps:
            dependents[d].append(nid)

    ready = deque(sorted([nid for nid, deg in indegree.items() if deg == 0], key=lambda x: order_index[x]))
    ordered: list[str] = []
    while ready:
        cur = ready.popleft()
        ordered.append(cur)
        next_ready: list[str] = []
        for child in dependents[cur]:
            indegree[child] -= 1
            if indegree[child] == 0:
                next_ready.append(child)
        for nr in sorted(next_ready, key=lambda x: order_index[x]):
            ready.append(nr)

    if len(ordered) != len(items):
        # Find a concrete cycle path via DFS for actionable error reporting
        remaining = [nid for nid, _ in items if nid not in set(ordered)]
        cycle = _find_cycle(remaining, deps_map)
        raise CliError(
            ERR_EXPR_ERROR,
            f"Circular variable reference detected: {' -> '.join(cycle)}",
            details={"cycle": cycle},
        )
    return ordered


def _find_cycle(nodes: list[str], deps_map: dict[str, set[str]]) -> list[str]:
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    path: list[str] = []

    def _dfs(u: str) -> list[str] | None:
        state[u] = 1
        path.append(u)
        for v in sorted(deps_map.get(u, set())):
            st = state.get(v, 0)
            if st == 1:
                idx = path.index(v)
                return path[idx:] + [v]
            if st == 0:
                found = _dfs(v)
                if found:
                    return found
        path.pop()
        state[u] = 2
        return None

    for n in nodes:
        if state.get(n, 0) == 0:
            found = _dfs(n)
            if found:
                return found
    return nodes[:2] + nodes[:1]


@dataclass
class DbcBindingRecord:
    """Binding of one variable input slot to a concrete DBC signal."""

    slot: str
    signal_key: str
    source_name: str = ""
    channel: int | None = None
    frame_id: str = ""
    unit: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "signal_key": self.signal_key,
            "source_name": self.source_name,
            "channel": self.channel,
            "frame_id": self.frame_id,
            "unit": self.unit,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DbcBindingRecord:
        return cls(
            slot=str(raw.get("slot") or ""),
            signal_key=str(raw.get("signal_key") or ""),
            source_name=str(raw.get("source_name") or ""),
            channel=int(raw["channel"]) if raw.get("channel") is not None else None,
            frame_id=str(raw.get("frame_id") or ""),
            unit=str(raw.get("unit") or ""),
        )


@dataclass
class NamedVariable:
    """Persistable reusable computed variable with stable ID/key and per-DBC bindings."""

    id: str
    key: str
    name: str
    expr: str
    unit: str = ""
    description: str = ""
    align_mode: str = "union"
    trigger_key: str = ""
    fixed_hz: float = 100.0
    max_gap_s: float | None = None
    # References to other variables (by stable variable ID)
    var_deps: list[str] = field(default_factory=list)
    # Raw signal input slot names referenced in `expr`
    input_slots: list[str] = field(default_factory=list)
    # Per-DBC-fingerprint bindings: dbc_sha256 -> {slot_name -> DbcBindingRecord}
    dbc_bindings: dict[str, dict[str, DbcBindingRecord]] = field(default_factory=dict)
    version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "key": self.key,
            "name": self.name,
            "expr": self.expr,
            "unit": self.unit,
            "description": self.description,
            "align_mode": self.align_mode,
            "trigger_key": self.trigger_key,
            "fixed_hz": self.fixed_hz,
            "max_gap_s": self.max_gap_s,
            "var_deps": list(self.var_deps),
            "input_slots": list(self.input_slots),
            "dbc_bindings": {
                fp: {slot: rec.to_dict() for slot, rec in slot_map.items()}
                for fp, slot_map in self.dbc_bindings.items()
            },
            "version": int(self.version),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> NamedVariable:
        vid = str(raw.get("id") or f"v_{uuid.uuid4().hex[:10]}")
        key = str(raw.get("key") or make_stable_var_key(vid))
        bindings: dict[str, dict[str, DbcBindingRecord]] = {}
        raw_b = raw.get("dbc_bindings") or {}
        if isinstance(raw_b, dict):
            for fp, smap in raw_b.items():
                if isinstance(smap, dict):
                    bindings[str(fp)] = {
                        str(slot): DbcBindingRecord.from_dict(rec)
                        for slot, rec in smap.items()
                        if isinstance(rec, dict)
                    }
        return cls(
            id=vid,
            key=key,
            name=str(raw.get("name") or vid),
            expr=str(raw.get("expr") or ""),
            unit=str(raw.get("unit") or ""),
            description=str(raw.get("description") or ""),
            align_mode=str(raw.get("align_mode") or "union"),
            trigger_key=str(raw.get("trigger_key") or ""),
            fixed_hz=float(raw.get("fixed_hz", 100.0) or 100.0),
            max_gap_s=float(raw["max_gap_s"]) if raw.get("max_gap_s") is not None else None,
            var_deps=[str(x) for x in (raw.get("var_deps") or []) if str(x)],
            input_slots=[str(x) for x in (raw.get("input_slots") or []) if str(x)],
            dbc_bindings=bindings,
            version=int(raw.get("version") or 1),
        )


class VariableStore:
    """Persistent store for reusable named computed variables."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._vars: dict[str, NamedVariable] = {}
        self.load()

    def load(self) -> None:
        self._vars.clear()
        if not self.path.is_file():
            return
        raw = self.path.read_text(encoding="utf-8")
        if not raw.strip():
            return
        data = loads_bounded(raw)
        if not isinstance(data, dict):
            return
        for item in (data.get("variables") or []):
            if isinstance(item, dict):
                nv = NamedVariable.from_dict(item)
                self._vars[nv.id] = nv

    def save(self) -> None:
        payload = {
            "schema_version": VARIABLES_SCHEMA_VERSION,
            "variables": [self._vars[vid].to_dict() for vid in sorted(self._vars.keys())],
        }
        atomic_write_bytes(self.path, (dumps_compact(payload, pretty=True) + "\n").encode("utf-8"))

    def list_all(self) -> list[NamedVariable]:
        return [self._vars[vid] for vid in sorted(self._vars.keys())]

    def get(self, var_id: str) -> NamedVariable | None:
        return self._vars.get(var_id)

    def get_by_key(self, key: str) -> NamedVariable | None:
        for v in self._vars.values():
            if v.key == key:
                return v
        return None

    def get_by_name(self, name: str) -> NamedVariable | None:
        for v in self._vars.values():
            if v.name == name:
                return v
        return None

    def _compute_var_and_slot_refs(self, expr: str) -> tuple[list[str], list[str]]:
        ast_obj = parse_v2_expr_text(expr)
        refs = extract_ast_var_refs(ast_obj)
        by_id_key_name: dict[str, str] = {}
        for v in self._vars.values():
            by_id_key_name[v.id] = v.id
            by_id_key_name[v.key] = v.id
            by_id_key_name[v.name] = v.id
        var_deps: list[str] = []
        slots: list[str] = []
        for r in refs:
            if r in by_id_key_name:
                dep_id = by_id_key_name[r]
                if dep_id not in var_deps:
                    var_deps.append(dep_id)
            else:
                if r not in slots:
                    slots.append(r)
        return var_deps, slots

    def upsert(
        self,
        *,
        name: str,
        expr: str,
        unit: str = "",
        description: str = "",
        var_id: str | None = None,
        align_mode: str = "union",
        trigger_key: str = "",
        fixed_hz: float = 100.0,
        max_gap_s: float | None = None,
        dbc_fingerprint: str | None = None,
        slot_bindings: dict[str, DbcBindingRecord] | None = None,
    ) -> NamedVariable:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise CliError(ERR_BAD_ARGS, "Variable name cannot be empty")
        vid = var_id or f"v_{uuid.uuid4().hex[:10]}"
        existing = self._vars.get(vid)
        key = existing.key if existing else make_stable_var_key(vid)

        # Ensure name uniqueness (excluding self)
        for other in self._vars.values():
            if other.id != vid and other.name == clean_name:
                raise CliError(ERR_BAD_ARGS, f"Variable name {clean_name!r} already exists")

        var_deps, input_slots = self._compute_var_and_slot_refs(expr)
        # Validate no cycle across entire store with this candidate definition
        graph: list[tuple[str, set[str]]] = []
        for other_id, other in self._vars.items():
            if other_id == vid:
                continue
            graph.append((other_id, set(other.var_deps)))
        graph.append((vid, set(var_deps)))
        topological_sort_definitions(graph)

        dbc_bindings = dict(existing.dbc_bindings) if existing else {}
        if dbc_fingerprint and slot_bindings:
            cur_map = dict(dbc_bindings.get(dbc_fingerprint) or {})
            cur_map.update(slot_bindings)
            dbc_bindings[dbc_fingerprint] = cur_map

        nv = NamedVariable(
            id=vid,
            key=key,
            name=clean_name,
            expr=expr,
            unit=str(unit or "").strip(),
            description=str(description or "").strip(),
            align_mode=align_mode,
            trigger_key=trigger_key,
            fixed_hz=fixed_hz,
            max_gap_s=max_gap_s,
            var_deps=var_deps,
            input_slots=input_slots,
            dbc_bindings=dbc_bindings,
            version=(existing.version + 1) if existing else 1,
        )
        self._vars[vid] = nv
        self.save()
        return nv

    def rename(self, var_id: str, new_name: str) -> NamedVariable:
        nv = self._vars.get(var_id)
        if nv is None:
            raise CliError(ERR_BAD_ARGS, f"Variable not found: {var_id}")
        clean = str(new_name or "").strip()
        if not clean:
            raise CliError(ERR_BAD_ARGS, "New variable name cannot be empty")
        for other in self._vars.values():
            if other.id != var_id and other.name == clean:
                raise CliError(ERR_BAD_ARGS, f"Variable name {clean!r} already exists")
        nv.name = clean
        nv.version += 1
        self.save()
        return nv

    def downstream_dependents(self, var_id: str) -> list[str]:
        """Return transitively affected downstream variable IDs in topological evaluation order."""
        if var_id not in self._vars:
            return []
        affected: set[str] = set()
        queue = deque([var_id])
        while queue:
            cur = queue.popleft()
            for candidate in self._vars.values():
                if cur in candidate.var_deps and candidate.id not in affected:
                    affected.add(candidate.id)
                    queue.append(candidate.id)
        if not affected:
            return []
        topo = self.topological_order()
        return [vid for vid in topo if vid in affected]

    def delete(self, var_id: str) -> list[str]:
        """Delete a variable and return the list of affected downstream variable IDs."""
        affected = self.downstream_dependents(var_id)
        self._vars.pop(var_id, None)
        self.save()
        return affected

    def topological_order(self, subset: list[str] | None = None) -> list[str]:
        target_ids = list(self._vars.keys()) if subset is None else list(subset)
        items = [(vid, set(self._vars[vid].var_deps)) for vid in target_ids if vid in self._vars]
        return topological_sort_definitions(items)

    def resolve_bindings_for_dbc(
        self,
        var_id: str,
        dbc_fingerprints: list[str],
        catalog_signals: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Restore bindings for matching DBC fingerprint(s), or return unbound slots with candidates."""
        nv = self._vars.get(var_id)
        if nv is None:
            raise CliError(ERR_BAD_ARGS, f"Variable not found: {var_id}")
        by_key = {str(s.get("key") or ""): s for s in catalog_signals if s.get("key")}
        resolved: dict[str, str] = {}
        unbound: dict[str, list[dict[str, Any]]] = {}

        # 1. Exact DBC fingerprint match
        matched_fp_bindings: dict[str, DbcBindingRecord] = {}
        for fp in dbc_fingerprints:
            if fp in nv.dbc_bindings:
                matched_fp_bindings.update(nv.dbc_bindings[fp])

        for slot in nv.input_slots:
            rec = matched_fp_bindings.get(slot)
            if rec and rec.signal_key in by_key:
                resolved[slot] = rec.signal_key
                continue
            # Direct canonical key already present in catalog
            if slot in by_key:
                resolved[slot] = slot
                continue
            # Build candidate suggestions using matched or historical binding hints (never auto-binding)
            hint_rec = rec
            if hint_rec is None:
                for smap in nv.dbc_bindings.values():
                    if slot in smap:
                        hint_rec = smap[slot]
                        break
            hint_name = hint_rec.source_name if hint_rec else slot
            hint_unit = hint_rec.unit if hint_rec else ""
            hint_fid = hint_rec.frame_id if hint_rec else ""
            cands: list[tuple[int, dict[str, Any]]] = []
            for sig in catalog_signals:
                sname = str(sig.get("signal") or sig.get("name") or "")
                sunit = str(sig.get("unit") or "")
                sfid = str(sig.get("frame_id") or "")
                score = 0
                if sname == hint_name:
                    score += 10
                elif hint_name.lower() in sname.lower():
                    score += 4
                if hint_unit and sunit == hint_unit:
                    score += 3
                if hint_fid and sfid == hint_fid:
                    score += 2
                if score > 0:
                    cands.append((score, sig))
            cands.sort(key=lambda item: (-item[0], str(item[1].get("key") or "")))
            unbound[slot] = [
                {
                    "key": str(c.get("key") or ""),
                    "name": str(c.get("signal") or c.get("name") or ""),
                    "unit": str(c.get("unit") or ""),
                    "message": str(c.get("message") or ""),
                    "frame_id": str(c.get("frame_id") or ""),
                }
                for _, c in cands[:8]
            ]

        return {
            "variable_id": nv.id,
            "key": nv.key,
            "status": "bound" if not unbound else "unbound",
            "resolved": resolved,
            "unbound": unbound,
        }


__all__ = [
    "VARIABLES_FILENAME",
    "VARIABLES_SCHEMA_VERSION",
    "DbcBindingRecord",
    "NamedVariable",
    "VariableStore",
    "compute_dbc_fingerprint",
    "extract_ast_glob_refs",
    "extract_ast_var_refs",
    "make_stable_var_key",
    "topological_sort_definitions",
]
