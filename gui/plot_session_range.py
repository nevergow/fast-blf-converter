"""会话时间范围的统一探测：把 Rust ``PlotSession`` 的真实时间边界同步回画布。

背景：``PlotCanvas._full`` 等范围字段在 ``set_session`` 时只初始化一次。外部数据在
同一会话内后续加载、合并、拆分、调整偏移、删除，或切换时间口径后，会话边界会变化；
若不回写，画布会用旧边界做适配/平移夹取（曲线被推离视口、无法向左拖动）。

本模块只做 O(1) 的元数据探测（``time_bounds()``，不读盘、不序列化信号目录），并把
会话恢复到调用方指定的时间口径：

* ``relative_s / relative_ms / absolute``：``time_bounds()`` 返回 ``(0, span)``；
  画布 ``_full = [0, span]``，显示坐标 = 相对秒（absolute 另用 ``t_min_str`` 转墙钟）。
* ``unix_s``：``time_bounds()`` 返回原始 Unix 秒 ``(raw_min, raw_max)``；
  画布 ``_full = [0, raw_max - raw_min]`` 且 ``_raw_min = raw_min``，
  显示坐标 = 原始秒 − raw_min（与 Rust ``to_raw_seconds`` 互为逆运算）。
* raw 基准（``raw_min/raw_max``）与绝对时间字符串（``abs_min_str/abs_max_str``）
  按需通过临时切换口径探测，结束后恢复调用方口径，避免口径与画布不一致。
"""
from __future__ import annotations

import math

TIME_FORMAT_UNIX = "unix_s"
TIME_FORMAT_ABSOLUTE = "absolute"


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _set_format(session, fmt: str) -> bool:
    fn = getattr(session, "set_time_format", None)
    if not callable(fn):
        return False
    try:
        fn(fmt)
        return True
    except Exception:  # noqa: BLE001 - 探测失败必须保持画布现状
        return False


def _read_bounds(session):
    """优先 O(1) 的 ``time_bounds()``，退回到 ``info()``；无有效数值返回 None。"""
    for name in ("time_bounds", "info"):
        fn = getattr(session, name, None)
        if not callable(fn):
            continue
        try:
            result = fn()
        except Exception:  # noqa: BLE001
            result = None
        if isinstance(result, dict):
            t0 = _finite(result.get("t_min"))
            t1 = _finite(result.get("t_max"))
            if t0 is not None and t1 is not None:
                return result
    return None


def snapshot_session_range(session, time_format: str, format_meta: dict | None = None):
    """返回 ``{"info": dict, "format_meta": dict}``；探测失败返回 ``None``（不改画布）。

    成功后会话处于 ``time_format`` 口径，``info`` 是该口径下最新的 ``time_bounds()``。
    ``format_meta`` 含 ``raw_min/raw_max/abs_min_str/abs_max_str``，供画布刷新
    ``_raw_min`` / ``_t_*_str``，保证切换口径后显示坐标与原始时间戳仍一致。
    """
    if session is None:
        return None
    fmt = str(time_format or "relative_s")
    meta = dict(format_meta or {})
    if not _set_format(session, fmt):
        # 没有 set_time_format 的会话（静态数据等）直接读当前范围。
        info = _read_bounds(session)
        return None if info is None else {"info": info, "format_meta": meta}
    try:
        info = _read_bounds(session)
        if info is None:
            return None
        raw_min = _finite(meta.get("raw_min"))
        raw_max = _finite(meta.get("raw_max"))
        abs_min = meta.get("abs_min_str")
        abs_max = meta.get("abs_max_str")
        if fmt == TIME_FORMAT_UNIX:
            # unix_s 下 time_bounds() 的 t_min/t_max 本身就是最新原始时间戳。
            raw_min = _finite(info.get("t_min"))
            raw_max = _finite(info.get("t_max"))
        else:
            # 始终重新探测 raw 基准：范围可能已随外部数据增删/偏移而变化，旧值不可信。
            if _set_format(session, TIME_FORMAT_UNIX):
                raw = _read_bounds(session)
                _set_format(session, fmt)
                if raw is not None:
                    raw_min = _finite(raw.get("t_min"))
                    raw_max = _finite(raw.get("t_max"))
        if fmt == TIME_FORMAT_ABSOLUTE:
            abs_min = info.get("t_min_str") or abs_min
            abs_max = info.get("t_max_str") or abs_max
        else:
            if _set_format(session, TIME_FORMAT_ABSOLUTE):
                absolute = _read_bounds(session)
                _set_format(session, fmt)
                if absolute is not None:
                    abs_min = absolute.get("t_min_str") or abs_min
                    abs_max = absolute.get("t_max_str") or abs_max
        # 探测期间可能切换过口径，最终以调用方口径重新读取一次范围。
        info = _read_bounds(session) or info
        if raw_min is not None:
            meta["raw_min"] = raw_min
        if raw_max is not None:
            meta["raw_max"] = raw_max
        if abs_min:
            meta["abs_min_str"] = abs_min
        if abs_max:
            meta["abs_max_str"] = abs_max
        return {"info": info, "format_meta": meta}
    finally:
        # 无论成功与否都恢复调用方口径，绝不把探测用的临时口径留给会话。
        _set_format(session, fmt)
