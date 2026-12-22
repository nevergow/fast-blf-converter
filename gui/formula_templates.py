"""User formula template storage (`formula_templates.v1`) for Roadmap N8.

Stores reusable custom formula templates atomically in `presets.config_dir()`
with support for both:
- `bind_mode == "rebind"`: converts concrete `[Signal]` refs to `A`, `B`, `C`...
  placeholders so applying the template lets the user pick signals cleanly;
- `bind_mode == "keep"`: preserves the concrete `[Signal]` references directly.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import presets as preset_store
except ImportError:
    from gui import presets as preset_store

TEMPLATES_SCHEMA_VERSION = "formula_templates.v1"
TEMPLATES_FILENAME = "formula_templates.json"
MAX_TEMPLATES = 200
_BRACKET_REF_RE = re.compile(r"\[([^\[\]]+)\]")


@dataclass
class FormulaTemplate:
    id: str
    name: str
    expr: str
    description: str = ""
    unit: str = ""
    bind_mode: str = "rebind"  # "rebind" | "keep"
    placeholders: list[str] = field(default_factory=list)
    align_mode: str = "union"
    fixed_hz: float = 100.0
    created_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "expr": self.expr,
            "description": self.description,
            "unit": self.unit,
            "bind_mode": self.bind_mode if self.bind_mode in ("rebind", "keep") else "rebind",
            "placeholders": list(self.placeholders),
            "align_mode": self.align_mode if self.align_mode in ("union", "trigger", "fixed") else "union",
            "fixed_hz": float(self.fixed_hz),
            "created_at": float(self.created_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FormulaTemplate | None:
        if not isinstance(data, dict):
            return None
        tid = str(data.get("id") or "").strip()
        name = str(data.get("name") or "").strip()
        expr = str(data.get("expr") or "").strip()
        if not tid or not name or not expr:
            return None
        bm = str(data.get("bind_mode") or "rebind")
        if bm not in ("rebind", "keep"):
            bm = "rebind"
        am = str(data.get("align_mode") or "union")
        if am not in ("union", "trigger", "fixed"):
            am = "union"
        ph = [str(p) for p in (data.get("placeholders") or []) if isinstance(p, str) and p.strip()]
        try:
            hz = float(data.get("fixed_hz", 100.0))
        except (TypeError, ValueError):
            hz = 100.0
        try:
            ts = float(data.get("created_at", 0.0))
        except (TypeError, ValueError):
            ts = 0.0
        return cls(
            id=tid,
            name=name[:120],
            expr=expr[:16384],
            description=str(data.get("description") or "").strip()[:300],
            unit=str(data.get("unit") or "").strip()[:64],
            bind_mode=bm,
            placeholders=ph[:32],
            align_mode=am,
            fixed_hz=hz if hz > 0 else 100.0,
            created_at=ts,
        )


def _placeholder_name(index: int) -> str:
    """0 -> 'A', 1 -> 'B', ..., 25 -> 'Z', 26 -> 'S27'."""
    if 0 <= index < 26:
        return chr(ord("A") + index)
    return f"S{index + 1}"


def extract_rebind_template(expr: str) -> tuple[str, list[str]]:
    """Replace distinct `[Signal]` references with `A`, `B`, `C`... placeholders."""
    mapping: dict[str, str] = {}
    placeholders: list[str] = []

    def _sub(match: re.Match[str]) -> str:
        raw = match.group(0)
        if raw not in mapping:
            ph = _placeholder_name(len(mapping))
            mapping[raw] = ph
            placeholders.append(ph)
        return mapping[raw]

    converted = _BRACKET_REF_RE.sub(_sub, str(expr or ""))
    # Also detect existing bare A / B placeholders if no bracket refs existed
    if not placeholders:
        for cand in ("A", "B", "C", "D"):
            if re.search(rf"\b{cand}\b", converted):
                placeholders.append(cand)
    return converted, placeholders


def templates_path() -> Path:
    return Path(preset_store.config_dir()) / TEMPLATES_FILENAME


def _atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tpl-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_templates() -> list[FormulaTemplate]:
    p = templates_path()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    items = data.get("templates")
    if not isinstance(items, list):
        return []
    out: list[FormulaTemplate] = []
    for raw in items[:MAX_TEMPLATES]:
        t = FormulaTemplate.from_dict(raw)
        if t is not None:
            out.append(t)
    return out


def _save_all(items: list[FormulaTemplate]) -> None:
    payload = {
        "schema_version": TEMPLATES_SCHEMA_VERSION,
        "templates": [t.to_dict() for t in items[:MAX_TEMPLATES]],
    }
    _atomic_write_json(templates_path(), payload)


def add_template(
    *,
    name: str,
    expr: str,
    description: str = "",
    unit: str = "",
    bind_mode: str = "rebind",
    align_mode: str = "union",
    fixed_hz: float = 100.0,
) -> FormulaTemplate:
    clean_name = str(name or "").strip()
    clean_expr = str(expr or "").strip()
    if not clean_name:
        raise ValueError("模板名称不能为空")
    if not clean_expr:
        raise ValueError("公式内容不能为空")
    if bind_mode == "rebind":
        stored_expr, placeholders = extract_rebind_template(clean_expr)
    else:
        stored_expr = clean_expr
        placeholders = []
    tpl = FormulaTemplate(
        id=f"tpl_{uuid.uuid4().hex[:10]}",
        name=clean_name[:120],
        expr=stored_expr,
        description=str(description or "").strip()[:300],
        unit=str(unit or "").strip()[:64],
        bind_mode=bind_mode if bind_mode in ("rebind", "keep") else "rebind",
        placeholders=placeholders,
        align_mode=align_mode,
        fixed_hz=fixed_hz,
        created_at=time.time(),
    )
    items = load_templates()
    items.insert(0, tpl)
    _save_all(items)
    return tpl


def update_template(tpl: FormulaTemplate) -> bool:
    items = load_templates()
    for i, cur in enumerate(items):
        if cur.id == tpl.id:
            items[i] = tpl
            _save_all(items)
            return True
    return False


def delete_template(template_id: str) -> bool:
    items = load_templates()
    new_items = [t for t in items if t.id != template_id]
    if len(new_items) == len(items):
        return False
    _save_all(new_items)
    return True


__all__ = [
    "FormulaTemplate",
    "TEMPLATES_FILENAME",
    "TEMPLATES_SCHEMA_VERSION",
    "add_template",
    "delete_template",
    "extract_rebind_template",
    "load_templates",
    "templates_path",
    "update_template",
]
