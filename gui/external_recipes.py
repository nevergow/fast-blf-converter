"""Stage C (C4): Declarative External Bench Import Recipes & AI 20-row sample exporter.

Strictly conforms to `docs/schemas/external_recipe_v1.schema.json`.
Pure declarative JSON — zero scripts, zero eval, bounded size & depth.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

try:
    import presets as preset_store
except ImportError:
    from gui import presets as preset_store

from cli.schema import ERR_BAD_ARGS, MAX_REQUEST_BYTES, CliError, loads_bounded

RECIPE_SCHEMA_VERSION = "1.0"
AI_SAMPLE_MAX_ROWS = 20
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_VALID_FILE_KINDS = ("xlsx", "csv")
_VALID_ENCODINGS = ("auto", "utf-8", "utf-8-sig", "gb18030")
_VALID_DELIMITERS = ("auto", ",", "\t", ";")
_VALID_TIME_FORMATS = (
    "auto",
    "iso",
    "slash_ymd",
    "compact_ymd",
    "excel_serial_1900",
    "excel_serial_1904",
    "unix_s",
    "unix_ms",
    "unix_us",
    "relative_s",
    "relative_ms",
)
_VALID_OFFSET_STRATEGIES = ("manual", "absolute_origin", "edge_suggest")
_ALLOWED_RECIPE_KEYS = {
    "schema_version",
    "id",
    "name",
    "description",
    "file_kind",
    "sheet_name",
    "encoding",
    "delimiter",
    "header_row",
    "data_start_row",
    "header_fingerprint",
    "header_columns",
    "cleaning",
    "time_config",
    "columns",
}
_ALLOWED_CLEANING_KEYS = {
    "strip_backticks",
    "strip_quotes",
    "strip_whitespace",
    "skip_empty_rows",
    "comment_prefixes",
    "strip_time_suffix",
}
_ALLOWED_TIME_KEYS = {
    "col_index",
    "date_col_index",
    "format",
    "timezone_offset_s",
    "default_offset_strategy",
}
_ALLOWED_COL_KEYS = {"index", "name", "unit"}


def recipes_dir() -> Path:
    return Path(preset_store.config_dir()) / "external_recipes"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".rcp-", suffix=".tmp", dir=str(path.parent))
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


def validate_recipe(recipe: Any) -> dict[str, Any]:
    """Validate a declarative external import recipe against `external_recipe_v1.schema.json`."""
    if not isinstance(recipe, dict):
        raise CliError(ERR_BAD_ARGS, "导入配方必须是 JSON 对象")
    extra = set(recipe.keys()) - _ALLOWED_RECIPE_KEYS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"导入配方包含未允许的字段：{sorted(extra)}")
    if recipe.get("schema_version") != RECIPE_SCHEMA_VERSION:
        raise CliError(ERR_BAD_ARGS, f"配方 schema_version 必须为 {RECIPE_SCHEMA_VERSION!r}")

    rid = str(recipe.get("id") or "").strip()
    if not _SAFE_ID_RE.match(rid):
        raise CliError(ERR_BAD_ARGS, f"非法的配方 id：{rid!r}")
    name = str(recipe.get("name") or "").strip()
    if not (1 <= len(name) <= 128):
        raise CliError(ERR_BAD_ARGS, "配方 name 必须为 1..128 字符")
    fk = recipe.get("file_kind")
    if fk not in _VALID_FILE_KINDS:
        raise CliError(ERR_BAD_ARGS, f"配方 file_kind 必须为 {_VALID_FILE_KINDS}")

    hdr_row = recipe.get("header_row")
    if isinstance(hdr_row, bool) or not isinstance(hdr_row, int) or not (0 <= hdr_row <= 1000):
        raise CliError(ERR_BAD_ARGS, "配方 header_row 必须为 0..1000 的整数")
    data_start = recipe.get("data_start_row", hdr_row + 1)
    if isinstance(data_start, bool) or not isinstance(data_start, int) or not (0 <= data_start <= 1000):
        raise CliError(ERR_BAD_ARGS, "配方 data_start_row 必须为 0..1000 的整数")

    hfp = recipe.get("header_fingerprint")
    if not isinstance(hfp, str) or not _HEX64_RE.match(hfp):
        raise CliError(ERR_BAD_ARGS, "配方 header_fingerprint 必须为 64 位小写十六进制 SHA-256")

    enc = recipe.get("encoding", "auto")
    if enc not in _VALID_ENCODINGS:
        raise CliError(ERR_BAD_ARGS, f"不支持的编码选项：{enc!r}")
    delim = recipe.get("delimiter", "auto")
    if delim not in _VALID_DELIMITERS:
        raise CliError(ERR_BAD_ARGS, f"不支持的分隔符选项：{delim!r}")

    # Cleaning
    raw_clean = recipe.get("cleaning")
    if not isinstance(raw_clean, dict):
        raise CliError(ERR_BAD_ARGS, "配方 cleaning 必须为对象")
    c_extra = set(raw_clean.keys()) - _ALLOWED_CLEANING_KEYS
    if c_extra:
        raise CliError(ERR_BAD_ARGS, f"配方 cleaning 包含未允许字段：{sorted(c_extra)}")
    prefixes = raw_clean.get("comment_prefixes", ["#", "//"])
    if not isinstance(prefixes, list) or len(prefixes) > 16 or not all(
        isinstance(p, str) and 1 <= len(p) <= 16 for p in prefixes
    ):
        raise CliError(ERR_BAD_ARGS, "cleaning.comment_prefixes 必须为 <=16 个非空字符串")
    cleaning = {
        "strip_backticks": bool(raw_clean.get("strip_backticks", True)),
        "strip_quotes": bool(raw_clean.get("strip_quotes", True)),
        "strip_whitespace": bool(raw_clean.get("strip_whitespace", True)),
        "skip_empty_rows": bool(raw_clean.get("skip_empty_rows", True)),
        "strip_time_suffix": bool(raw_clean.get("strip_time_suffix", True)),
        "comment_prefixes": list(prefixes),
    }

    # Time config
    raw_tc = recipe.get("time_config")
    if not isinstance(raw_tc, dict):
        raise CliError(ERR_BAD_ARGS, "配方 time_config 必须为对象")
    tc_extra = set(raw_tc.keys()) - _ALLOWED_TIME_KEYS
    if tc_extra:
        raise CliError(ERR_BAD_ARGS, f"配方 time_config 包含未允许字段：{sorted(tc_extra)}")
    tcol = raw_tc.get("col_index")
    if isinstance(tcol, bool) or not isinstance(tcol, int) or not (0 <= tcol <= 512):
        raise CliError(ERR_BAD_ARGS, "time_config.col_index 必须为 0..512 整数")
    dcol = raw_tc.get("date_col_index")
    if dcol is not None and (isinstance(dcol, bool) or not isinstance(dcol, int) or not (0 <= dcol <= 512)):
        raise CliError(ERR_BAD_ARGS, "time_config.date_col_index 必须为 null 或 0..512 整数")
    tfmt = raw_tc.get("format")
    if not isinstance(tfmt, str):
        raise CliError(ERR_BAD_ARGS, f"不支持的时间格式：{tfmt!r}")
    if tfmt.startswith("custom:"):
        if not tfmt[len("custom:"):].strip() or len(tfmt) > 200:
            raise CliError(ERR_BAD_ARGS, "自定义时间格式不能为空且长度须 <= 200")
    elif tfmt not in _VALID_TIME_FORMATS:
        raise CliError(ERR_BAD_ARGS, f"不支持的时间格式：{tfmt!r}")
    tz_off = raw_tc.get("timezone_offset_s", 0)
    if isinstance(tz_off, bool) or not isinstance(tz_off, int) or not (-50400 <= tz_off <= 50400):
        raise CliError(ERR_BAD_ARGS, "time_config.timezone_offset_s 必须为 -50400..50400 整数")
    strat = raw_tc.get("default_offset_strategy", "absolute_origin")
    if strat not in _VALID_OFFSET_STRATEGIES:
        raise CliError(ERR_BAD_ARGS, f"不支持的偏移策略：{strat!r}")
    time_config = {
        "col_index": tcol,
        "date_col_index": dcol,
        "format": tfmt,
        "timezone_offset_s": tz_off,
        "default_offset_strategy": strat,
    }

    # Selected columns
    raw_cols = recipe.get("columns")
    if not isinstance(raw_cols, list) or not (1 <= len(raw_cols) <= 256):
        raise CliError(ERR_BAD_ARGS, "配方 columns 必须包含 1..256 个待导入列")
    cols: list[dict[str, Any]] = []
    seen_idx: set[int] = set()
    for i, c in enumerate(raw_cols):
        if not isinstance(c, dict):
            raise CliError(ERR_BAD_ARGS, f"columns[{i}] 必须为对象")
        ce = set(c.keys()) - _ALLOWED_COL_KEYS
        if ce:
            raise CliError(ERR_BAD_ARGS, f"columns[{i}] 包含未允许字段：{sorted(ce)}")
        cidx = c.get("index")
        if isinstance(cidx, bool) or not isinstance(cidx, int) or not (0 <= cidx <= 512):
            raise CliError(ERR_BAD_ARGS, f"columns[{i}].index 无效")
        if cidx in seen_idx:
            raise CliError(ERR_BAD_ARGS, f"columns 包含重复列索引：{cidx}")
        seen_idx.add(cidx)
        cname = str(c.get("name") or "").strip()
        if not (1 <= len(cname) <= 128):
            raise CliError(ERR_BAD_ARGS, f"columns[{i}].name 必须为 1..128 字符")
        cunit = str(c.get("unit") or "").strip()
        if len(cunit) > 64:
            raise CliError(ERR_BAD_ARGS, f"columns[{i}].unit 超过 64 字符")
        cols.append({"index": cidx, "name": cname, "unit": cunit})

    out: dict[str, Any] = {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "id": rid,
        "name": name,
        "file_kind": fk,
        "encoding": enc,
        "delimiter": delim,
        "header_row": hdr_row,
        "data_start_row": data_start,
        "header_fingerprint": hfp,
        "cleaning": cleaning,
        "time_config": time_config,
        "columns": cols,
    }
    if recipe.get("description") is not None:
        out["description"] = str(recipe["description"])[:512]
    if "sheet_name" in recipe:
        sn = recipe["sheet_name"]
        if sn is not None and (not isinstance(sn, str) or len(sn) > 128):
            raise CliError(ERR_BAD_ARGS, "配方 sheet_name 无效")
        out["sheet_name"] = sn
    if "header_columns" in recipe:
        hc = recipe["header_columns"]
        if not isinstance(hc, list) or len(hc) > 512 or not all(isinstance(x, str) for x in hc):
            raise CliError(ERR_BAD_ARGS, "配方 header_columns 无效")
        out["header_columns"] = [x[:256] for x in hc]
    return out


def parse_recipe_json_text(raw_text: str) -> dict[str, Any]:
    """Parse and validate a user-pasted recipe JSON string (bounded size & nesting)."""
    obj = loads_bounded(str(raw_text or ""), max_bytes=MAX_REQUEST_BYTES)
    return validate_recipe(obj)


def save_recipe(recipe: dict[str, Any]) -> Path:
    validated = validate_recipe(recipe)
    dest = recipes_dir() / f"{validated['id']}.json"
    _atomic_write_json(dest, validated)
    return dest


def load_all_recipes() -> list[dict[str, Any]]:
    root = recipes_dir()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("*.json")):
        try:
            obj = loads_bounded(p.read_text(encoding="utf-8"), max_bytes=MAX_REQUEST_BYTES)
            out.append(validate_recipe(obj))
        except Exception:
            continue
    return out


def delete_recipe(recipe_id: str) -> bool:
    p = recipes_dir() / f"{str(recipe_id).strip()}.json"
    if p.is_file():
        p.unlink()
        return True
    return False


def match_recipes_for_inspect(
    inspect_res: dict[str, Any],
    recipes: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Match saved recipes against an `inspect_external_table` result.

    Returns `(status, matched_recipes, reason)`:
    - `"unique"`: exactly 1 matching recipe passed sample sanity validation -> safe to auto-import!
    - `"ambiguous"`: >= 2 recipes matched -> open C2 preview to pick.
    - `"none"`: 0 recipes matched (or matched recipe failed header/column check) -> open C2 preview.
    """
    pool = load_all_recipes() if recipes is None else list(recipes)
    fk = str(inspect_res.get("file_kind") or "")
    hfp = str(inspect_res.get("header_fingerprint") or "")
    preview = list(inspect_res.get("preview_rows") or [])
    sheets = {str(s.get("name") or "") for s in (inspect_res.get("sheets") or [])}

    candidates: list[dict[str, Any]] = []
    for r in pool:
        if r.get("file_kind") != fk:
            continue
        if r.get("header_fingerprint") != hfp:
            continue
        if fk == "xlsx" and r.get("sheet_name") and sheets and r["sheet_name"] not in sheets:
            continue
        # Sample sanity check: header_row & selected column indices must exist in preview
        hrow = int(r["header_row"])
        if hrow >= len(preview):
            continue
        max_col = max(
            [int(r["time_config"]["col_index"])]
            + ([int(r["time_config"]["date_col_index"])] if r["time_config"].get("date_col_index") is not None else [])
            + [int(c["index"]) for c in r["columns"]]
        )
        row_width = max((len(row) for row in preview[hrow : hrow + 5]), default=0)
        if max_col >= row_width:
            continue
        candidates.append(r)

    if len(candidates) == 1:
        return "unique", candidates, "唯一命中已保存设备配方并通过表头与列索引校验"
    if len(candidates) > 1:
        return "ambiguous", candidates, f"命中 {len(candidates)} 个候选设备配方，请在预览中选择"
    return "none", [], "未命中已有设备配方或表头结构已变化，请预览配置"


def export_ai_sample_payload(inspect_res: dict[str, Any], *, max_rows: int = AI_SAMPLE_MAX_ROWS) -> dict[str, Any]:
    """Build a strictly <= 20 raw row sample payload for external AI recipe authoring (C4)."""
    cap = min(AI_SAMPLE_MAX_ROWS, max(1, int(max_rows)))
    raw_rows = list(inspect_res.get("preview_rows") or [])[:cap]
    return {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "purpose": "fast-blf-converter external bench import recipe sample (strictly <= 20 raw rows)",
        "file_name": Path(str(inspect_res.get("file_path") or "")).name,
        "file_kind": str(inspect_res.get("file_kind") or ""),
        "encoding": str(inspect_res.get("encoding") or ""),
        "delimiter": str(inspect_res.get("delimiter") or ""),
        "date1904": bool(inspect_res.get("date1904", False)),
        "sheets": list(inspect_res.get("sheets") or []),
        "selected_sheet": inspect_res.get("selected_sheet"),
        "suggested_header_row": int(inspect_res.get("suggested_header_row") or 0),
        "header_columns": list(inspect_res.get("header_columns") or []),
        "header_fingerprint": str(inspect_res.get("header_fingerprint") or ""),
        "time_candidates": list(inspect_res.get("time_candidates") or [])[:5],
        "sample_rows_count": len(raw_rows),
        "sample_rows": raw_rows,
        "target_recipe_schema": "docs/schemas/external_recipe_v1.schema.json",
    }


def make_default_recipe_from_inspect(inspect_res: dict[str, Any], *, name: str | None = None) -> dict[str, Any]:
    """Construct a valid initial recipe from an `inspect_external_table` result."""
    fk = str(inspect_res.get("file_kind") or "csv")
    hrow = int(inspect_res.get("suggested_header_row") or 0)
    headers = list(inspect_res.get("header_columns") or [])
    tcands = list(inspect_res.get("time_candidates") or [])
    if tcands:
        t0 = tcands[0]
        tcol = int(t0["col_index"])
        dcol = t0.get("date_col_index")
        tfmt = str(t0.get("format") or "auto")
    else:
        tcol = 0
        dcol = None
        tfmt = "relative_s"

    # Pick all non-time columns as default candidate numeric columns
    exclude = {tcol}
    if dcol is not None:
        exclude.add(int(dcol))
    cols: list[dict[str, Any]] = []
    for idx, hname in enumerate(headers):
        if idx in exclude:
            continue
        clean = str(hname or "").strip() or f"Col{idx + 1}"
        # Extract trailing unit in parentheses e.g. "Voltage (V)" or "Temp[°C]"
        unit = ""
        m = re.search(r"[\(\[]([^\)\]]{1,16})[\)\]]\s*$", clean)
        if m:
            unit = m.group(1).strip()
            clean = clean[: m.start()].strip() or clean
        cols.append({"index": idx, "name": clean[:128], "unit": unit[:64]})
    if not cols:
        cols.append({"index": 1 if len(headers) > 1 else 0, "name": "Value", "unit": ""})

    fname = Path(str(inspect_res.get("file_path") or "bench")).stem
    return validate_recipe(
        {
            "schema_version": RECIPE_SCHEMA_VERSION,
            "id": f"rcp_{uuid.uuid4().hex[:10]}",
            "name": (name or f"{fname} 配方")[:128],
            "file_kind": fk,
            "sheet_name": inspect_res.get("selected_sheet"),
            "encoding": str(inspect_res.get("encoding") or "auto") if fk == "csv" else "auto",
            "delimiter": str(inspect_res.get("delimiter") or "auto") if fk == "csv" else "auto",
            "header_row": hrow,
            "data_start_row": hrow + 1,
            "header_fingerprint": str(inspect_res.get("header_fingerprint") or ("0" * 64)),
            "header_columns": headers,
            "cleaning": {
                "strip_backticks": True,
                "strip_quotes": True,
                "strip_whitespace": True,
                "skip_empty_rows": True,
                "strip_time_suffix": True,
                "comment_prefixes": ["#", "//"],
            },
            "time_config": {
                "col_index": tcol,
                "date_col_index": dcol,
                "format": tfmt,
                "timezone_offset_s": 0,
                "default_offset_strategy": "absolute_origin",
            },
            "columns": cols,
        }
    )


__all__ = [
    "AI_SAMPLE_MAX_ROWS",
    "RECIPE_SCHEMA_VERSION",
    "delete_recipe",
    "export_ai_sample_payload",
    "load_all_recipes",
    "make_default_recipe_from_inspect",
    "match_recipes_for_inspect",
    "parse_recipe_json_text",
    "recipes_dir",
    "save_recipe",
    "validate_recipe",
]
