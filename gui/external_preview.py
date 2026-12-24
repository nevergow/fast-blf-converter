"""外部数据导入弹窗的「所见即所得」预览求值封装。

所有清洗与时间解析都交给 Rust 核心的 `evaluate_external_preview`，
它内部复用与真实导入完全相同的 `clean_cell` / `parse_timestamp_cell`，
Python 侧不再保留任何一份「差不多」的解析规则。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

import fast_blf_core as core

CUSTOM_FORMAT_OPTION = "custom"
CUSTOM_FORMAT_PREFIX = "custom:"

# 常用 Excel 风格自定义时间格式预设。
PREVIEW_TIME_FORMAT_PRESETS: tuple[str, ...] = (
    'yyyy/MM/dd HH:mm:ss.f"s"',
    "yyyy-MM-dd HH:mm:ss.fff",
    "yyyy/MM/dd HH:mm:ss",
)


def split_time_format(fmt: str) -> tuple[str, str]:
    """把配方里的 format 拆成 (下拉项 id, 自定义格式文本)。"""
    text = str(fmt or "auto")
    if text.startswith(CUSTOM_FORMAT_PREFIX):
        return CUSTOM_FORMAT_OPTION, text[len(CUSTOM_FORMAT_PREFIX):]
    return text, ""


def combine_time_format(combo_value: str, custom_text: str) -> str:
    """把下拉项 + 自定义输入框合并成配方里的 format 字符串。"""
    value = str(combo_value or "auto")
    if value == CUSTOM_FORMAT_OPTION:
        return CUSTOM_FORMAT_PREFIX + str(custom_text or "").strip()
    return value


def build_preview_spec(
    *,
    header_row: int,
    data_start_row: int | None = None,
    time_col_index: int = 0,
    date_col_index: int | None = None,
    time_format: str = "auto",
    timezone_offset_s: int = 0,
    date1904: bool = False,
    cleaning: dict[str, Any] | None = None,
    selected_columns: Iterable[int] | None = None,
) -> dict[str, Any]:
    selected = None
    if selected_columns is not None:
        selected = sorted({int(c) for c in selected_columns})
    return {
        "header_row": int(header_row),
        "data_start_row": int(data_start_row) if data_start_row is not None else None,
        "time_col_index": int(time_col_index),
        "date_col_index": int(date_col_index) if date_col_index is not None else None,
        "time_format": str(time_format or "auto"),
        "timezone_offset_s": int(timezone_offset_s),
        "date1904": bool(date1904),
        "cleaning": dict(cleaning or {}),
        "selected_columns": selected,
    }


def header_fingerprint(file_kind: str, headers: Iterable[str]) -> str:
    """与 Rust ``compute_header_fingerprint`` 相同的表头指纹算法。"""
    norm = str(file_kind)
    for h in headers:
        norm += "\x1f" + str(h).strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def evaluate_preview(rows: Iterable[Iterable[str]], spec: dict[str, Any]) -> dict[str, Any]:
    """调用 Rust 核心求值前 N 行预览，返回每行分类/每格红绿/成功解析条数。"""
    payload = [list(r) for r in rows]
    return core.evaluate_external_preview(
        json.dumps(payload, ensure_ascii=False),
        json.dumps(spec, ensure_ascii=False),
    )


__all__ = [
    "CUSTOM_FORMAT_OPTION",
    "CUSTOM_FORMAT_PREFIX",
    "PREVIEW_TIME_FORMAT_PRESETS",
    "build_preview_spec",
    "combine_time_format",
    "evaluate_preview",
    "header_fingerprint",
    "split_time_format",
]
