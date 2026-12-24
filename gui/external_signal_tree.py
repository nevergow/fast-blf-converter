"""把“其他数据”（外部台架 CSV / Excel）的信号注册进下方信号树。

独立子模块：不依赖 ``main.py``，只通过 ``make_node`` 回调复用主窗口的
节点工厂，避免主文件继续膨胀。树结构：

    其他数据 (NODE_CHANNEL, CH_ROLE=-1, 三态)
      └─ 文件名 (NODE_MESSAGE, MSG_ROLE=文件名, MSG_FRAMES_ROLE=有效行数)
           └─ 信号名 [单位] (NODE_SIGNAL, KEY_ROLE=ext/<source_id>/<slug>)

外部信号没有 DBC 的 ``ch<ch>/<msg>/<sig>`` 组合 key，因此叶子通过
``KEY_ROLE`` 携带规范 key，``MainWindow._signal_item_key`` 优先读取它。
外部数据不进 ``build_selection``（那是 BLF → DBC 的转换选择），但会作为
独立的 ``ext/`` key 保留在预览会话的 allowed keys 中，因此可参与画布显隐、
图例、实时读数与公式计算。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem

try:
    from check_delegate import PLOT_COLOR_ROLE, PLOT_VIS_ROLE
    from signal_tree import (
        CH_ROLE,
        KEY_ROLE,
        MSG_FRAMES_ROLE,
        MSG_ROLE,
        NODE_CHANNEL,
        NODE_MESSAGE,
        NODE_SIGNAL,
    )
except ImportError:  # pragma: no cover - 作为包导入
    from gui.check_delegate import PLOT_COLOR_ROLE, PLOT_VIS_ROLE  # type: ignore
    from gui.signal_tree import (  # type: ignore
        CH_ROLE,
        KEY_ROLE,
        MSG_FRAMES_ROLE,
        MSG_ROLE,
        NODE_CHANNEL,
        NODE_MESSAGE,
        NODE_SIGNAL,
    )

#: 外部数据顶层节点 / 叶子的占位通道号（真实通道为 1..64，0 为未知）。
EXTERNAL_GROUP_CHANNEL = -1
EXTERNAL_KEY_PREFIX = "ext/"
ZERO_COLUMNS_HINT = "当前配方未勾选任何数据列，右键改配方添加"
ZERO_COLUMNS_HINT_EN = "No data columns selected in this recipe — right-click to edit it"
STATUS_LABEL_ZH = {"ready": "已加载", "pending": "待配置", "missing": "文件缺失", "error": "错误"}
STATUS_LABEL_EN = {"ready": "Loaded", "pending": "Pending", "missing": "Missing", "error": "Error"}


def is_external_key(key: Any) -> bool:
    """``ext/<source_id>/<slug>`` 形式的外部数据信号 key。"""
    return str(key or "").startswith(EXTERNAL_KEY_PREFIX)


def is_zero_columns_error(rec: Any) -> bool:
    """配方没勾选任何数值列时 Rust 会报 BAD_CONFIG（至少需要选择 1 个数值列）。"""
    msg = str(getattr(rec, "error_message", "") or "")
    low = msg.lower()
    return any(t in msg for t in ("未勾选", "至少需要选择", "未选择任何")) or any(
        t in low for t in ("select at least one", "no data columns", "no numeric columns")
    )


def zero_columns_hint(rec: Any, lang: str = "zh") -> str | None:
    """信号数为 0 且明显是“没勾选数据列”时返回明确提示，否则返回 ``None``。"""
    if getattr(rec, "signals", None):
        return None
    if getattr(rec, "status", "ready") == "ready" or is_zero_columns_error(rec):
        return ZERO_COLUMNS_HINT_EN if lang == "en" else ZERO_COLUMNS_HINT
    return None


def external_group_title(lang: str = "zh") -> str:
    return "Other data" if lang == "en" else "其他数据"


def _checked_from_snapshot(key: str, snapshot: dict | None) -> bool:
    """外部表格信号在重建信号树时的勾选态：**只恢复已勾选的 key，新信号默认不勾选**。

    首次导入或新解析出的列不应自动加入当前视图 / 自动绘制波形；已经勾选的
    外部信号（``ext/<source_id>/<slug>``）在重建树时仍保持勾选。旧版快照
    （只有 ``(channel, msg, sig)`` 集合）按旧键名匹配已勾选信号，同样不默认
    全选。时间列由配方单独映射，不在此叶节点集合内。
    """
    snap = snapshot or {}
    checked_keys = snap.get("checked_keys")
    if checked_keys is not None:
        return key in checked_keys
    checked_signals = snap.get("checked_signals") or set()
    if not checked_signals:
        return False
    return any(
        k[0] == EXTERNAL_GROUP_CHANNEL and k[2] and key.endswith(f"/{k[2]}")
        for k in checked_signals
    )


def external_source_labels(records: Iterable[Any]) -> list[str]:
    """返回每个外部数据源的显示标签；同名文件追加父目录（仍冲突则用完整目录）。

    同名文件（不同目录 / 不同来源的 bench.csv 等）必须在显示层可区分，
    否则用户无法判断勾选的信号来自哪个文件。返回顺序与 ``records`` 一致。
    """
    recs = list(records or [])
    base_names = [
        str(getattr(rec, "display_name", "") or "") or Path(rec.path).name
        for rec in recs
    ]
    name_counts: dict[str, int] = {}
    for _name in base_names:
        name_counts[_name] = name_counts.get(_name, 0) + 1
    labels = list(base_names)
    if any(c > 1 for c in name_counts.values()):
        for _i, _rec in enumerate(recs):
            if name_counts[base_names[_i]] > 1:
                _parent = Path(_rec.path).parent
                labels[_i] = f"{base_names[_i]} · {_parent.name or str(_parent)}"
        _label_counts: dict[str, int] = {}
        for _label in labels:
            _label_counts[_label] = _label_counts.get(_label, 0) + 1
        for _i, _rec in enumerate(recs):
            if _label_counts[labels[_i]] > 1:
                labels[_i] = f"{base_names[_i]} · {Path(_rec.path).parent}"
    return labels


def build_external_group(
    make_node: Callable[..., QStandardItem],
    sources: Iterable[Any],
    snapshot: dict | None = None,
    *,
    lang: str = "zh",
) -> QStandardItem | None:
    """构造“其他数据”顶层节点；没有外部数据源时返回 ``None``。

    ``sources`` 为 ``ExternalSourceRecord`` 序列（鸭子类型：path/status/
    error_message/signals/recipe/sheet_name/parsed_rows/time_offset_s/source_id）。
    """
    records = list(sources or [])
    if not records:
        return None
    en = lang == "en"
    hint = ZERO_COLUMNS_HINT_EN if en else ZERO_COLUMNS_HINT
    status_map = STATUS_LABEL_EN if en else STATUS_LABEL_ZH
    total_signals = sum(len(getattr(r, "signals", None) or []) for r in records)
    group = make_node(
        external_group_title(lang),
        NODE_CHANNEL,
        "其他数据 other data external",
        f"其他数据（外部 CSV / Excel）：{len(records)} 个文件 · {total_signals} 路信号",
        tristate=True,
        channel=EXTERNAL_GROUP_CHANNEL,
    )
    labels = external_source_labels(records)
    for rec, fname in zip(records, labels):
        signals = list(getattr(rec, "signals", None) or [])
        status = str(getattr(rec, "status", "ready") or "ready")
        err = str(getattr(rec, "error_message", "") or "")
        st_txt = status_map.get(status, status)
        tip_lines = [str(rec.path), "来源：其他数据（CSV / Excel）", f"状态：{st_txt}"]
        if getattr(rec, "sheet_name", None):
            tip_lines.append(f"Sheet：{rec.sheet_name}")
        tip_lines.append(f"信号数：{len(signals)}")
        if abs(float(getattr(rec, "time_offset_s", 0.0) or 0.0)) > 1e-9:
            tip_lines.append(f"偏移 Δt = {float(rec.time_offset_s):+.3f} s")
        if err:
            tip_lines.append(err)
        zero_hint = zero_columns_hint(rec, lang)
        if not signals and zero_hint:
            tip_lines.append(zero_hint)
        match_parts = [fname, st_txt, "其他数据", "external"]
        for s in signals:
            match_parts.append(str(s.get("name") or ""))
            match_parts.append(str(s.get("unit") or ""))
        file_item = make_node(
            f"{fname} · {st_txt}" if status != "ready" else fname,
            NODE_MESSAGE,
            " ".join(p for p in match_parts if p),
            "\n".join(tip_lines),
            tristate=True,
            channel=EXTERNAL_GROUP_CHANNEL,
            message=fname,
        )
        file_item.setData(int(getattr(rec, "parsed_rows", 0) or 0) or len(signals),
                          MSG_FRAMES_ROLE)
        for s in signals:
            key = str(s.get("key") or "")
            if not key:
                continue
            name = str(s.get("name") or "")
            unit = str(s.get("unit") or "")
            label = f"{name} [{unit}]" if unit else name
            sig_tip = f"{name}\n来源文件：{rec.path}"
            if unit:
                sig_tip += f"\n单位：{unit}"
            if s.get("count"):
                sig_tip += f"\n有效点数：{int(s.get('count') or 0)}"
            sig_tip += "\n勾选即可在画布显示（外部数据不受 BLF / DBC 影响）"
            leaf = make_node(
                label,
                NODE_SIGNAL,
                " ".join(p for p in (name, unit, fname) if p),
                sig_tip,
                channel=EXTERNAL_GROUP_CHANNEL,
                message=fname,
                signal=name,
            )
            leaf.setData(key, KEY_ROLE)
            leaf.setData(None, PLOT_COLOR_ROLE)
            leaf.setData(None, PLOT_VIS_ROLE)
            checked = _checked_from_snapshot(key, snapshot)
            leaf.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            file_item.appendRow(leaf)
        if not signals:
            hint_text = zero_hint or ("待配置：右键改配方…" if not en else "Not configured — right-click to edit the recipe")
            info = make_node(
                hint_text,
                NODE_MESSAGE,
                hint_text,
                hint_text + ("\n右键该文件 → 改配方…" if not en else "\nRight-click the file → Edit Recipe…"),
                checkable=False,
                channel=EXTERNAL_GROUP_CHANNEL,
                message=f"{fname}::hint",
            )
            file_item.appendRow(info)
        group.appendRow(file_item)
    return group


__all__ = [
    "EXTERNAL_GROUP_CHANNEL",
    "ZERO_COLUMNS_HINT",
    "ZERO_COLUMNS_HINT_EN",
    "build_external_group",
    "external_group_title",
    "external_source_labels",
    "is_external_key",
    "is_zero_columns_error",
    "zero_columns_hint",
]
