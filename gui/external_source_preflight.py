"""无活动 PlotSession 时对外部数据源做真实解析校验（「待配置」立即刷新）。

Rust 端 `load_external_table_standalone` 复用与 `session.load_external_source`
完全相同的 `load_external_table_impl`；这里只把结果写回记录并维护状态。
"""
from __future__ import annotations

import json
from typing import Any

import fast_blf_core as core


def refresh_record_without_session(rec: Any) -> dict[str, Any]:
    """解析 rec 当前配方并更新 rec 的 status/signals/parsed_rows 等字段。

    返回 ``{"ok": bool, "error": str}``；失败不抛异常，状态置为 error 并保留原因。
    """
    source_id = str(getattr(rec, "source_id", ""))
    try:
        spec = rec.build_load_spec()
        res = core.load_external_table_standalone(
            json.dumps(spec, ensure_ascii=False),
            getattr(rec, "origin_unix_s", None),
            None,
        )
    except Exception as exc:  # noqa: BLE001
        rec.status = "error"
        rec.error_message = str(exc)
        rec.signals = []
        rec.parsed_rows = 0
        rec.failed_time_rows = 0
        return {"ok": False, "error": str(exc), "source_id": source_id}

    rec.file_sha256 = str(res.get("file_sha256") or getattr(rec, "file_sha256", "") or "")
    rec.sheet_name = res.get("sheet_name") or getattr(rec, "sheet_name", None)
    rec.is_relative = bool(res.get("is_relative", False))
    if res.get("origin_unix_s") is not None:
        rec.origin_unix_s = float(res["origin_unix_s"])
    rec.parsed_rows = int(res.get("parsed_rows") or 0)
    rec.failed_time_rows = int(res.get("failed_time_rows") or 0)
    rec.signals = list(res.get("signals") or [])
    rec.status = "ready"
    rec.error_message = ""
    return {"ok": True, "error": "", "source_id": source_id, "result": dict(res)}


__all__ = ["refresh_record_without_session"]
