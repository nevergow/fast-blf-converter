"""第5项：多段外部数据「按时间纵向拼接」的确认对话框与关系预估。

- 拖入始终各自独立；本模块只在用户通过右键显式触发合并时使用。
- 合并的实际拼接由 Rust 核心 `external_merge.rs` 完成（同一套清洗 / 时间格式口径）；
  这里只做轻量的顺序调整、重叠策略选择与重叠 / 断档预估展示。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    from gui import i18n
except ImportError:  # pragma: no cover - script-style launch
    import i18n

POLICY_PREFER_LATER = "prefer_later"
POLICY_PREFER_EARLIER = "prefer_earlier"
POLICY_KEEP_ALL = "keep_all"

POLICY_LABELS: list[tuple[str, str, str]] = [
    (POLICY_PREFER_LATER, "保留后一段（默认）", "Keep the later segment (default)"),
    (POLICY_PREFER_EARLIER, "保留前一段", "Keep the earlier segment"),
    (POLICY_KEEP_ALL, "全部保留（仅去除完全重复时间戳）", "Keep all (drop exact duplicates only)"),
]


def policy_label(policy: str, en: bool = False) -> str:
    for key, zh, en_txt in POLICY_LABELS:
        if key == policy:
            return en_txt if en else zh
    return policy


def _range_of(rec: Any) -> tuple[float | None, float | None]:
    start = getattr(rec, "start_s", None)
    end = getattr(rec, "end_s", None)
    try:
        start = None if start is None else float(start)
        end = None if end is None else float(end)
    except (TypeError, ValueError):
        return None, None
    return start, end


def format_range(start: float | None, end: float | None) -> str:
    if start is None or end is None:
        return "时间范围未知"
    lo, hi = (start, end) if start <= end else (end, start)
    return f"{lo:.3f}s → {hi:.3f}s（{max(0.0, hi - lo):.3f}s）"


def preview_relations(records: list[Any]) -> list[dict[str, Any]]:
    """按当前顺序估算相邻两段的 重叠 / 断档（仅当各段带有 start_s/end_s 时可算）。"""
    out: list[dict[str, Any]] = []
    prev_end: float | None = None
    for rec in records:
        start, end = _range_of(rec)
        if start is None or end is None:
            out.append({"source_id": getattr(rec, "source_id", ""), "overlap_s": None, "gap_s": None})
            prev_end = None
            continue
        if start > end:
            start, end = end, start
        if prev_end is None:
            out.append({"source_id": getattr(rec, "source_id", ""), "overlap_s": 0.0, "gap_s": 0.0})
        else:
            out.append(
                {
                    "source_id": getattr(rec, "source_id", ""),
                    "overlap_s": max(0.0, prev_end - start),
                    "gap_s": max(0.0, start - prev_end),
                }
            )
        prev_end = end
    return out


def plan_summary(records: list[Any], gap_threshold_s: float) -> dict[str, Any]:
    rel = preview_relations(records)
    overlaps = [r for r in rel if r.get("overlap_s") and r["overlap_s"] > 1e-9]
    gaps = [
        r
        for r in rel
        if r.get("gap_s") is not None
        and r["gap_s"] > max(0.0, float(gap_threshold_s)) + 1e-9
    ]
    known = all(_range_of(r)[0] is not None for r in records)
    return {
        "known": known,
        "relations": rel,
        "overlap_count": len(overlaps),
        "overlap_total_s": float(sum(r["overlap_s"] for r in overlaps)),
        "gap_count": len(gaps),
        "gap_total_s": float(sum(r["gap_s"] for r in gaps)),
    }


def summary_text(summary: dict[str, Any], gap_threshold_s: float, en: bool = False) -> str:
    if not summary.get("known"):
        if en:
            return "Some segments have no loaded time range yet; overlap/gap estimate is unavailable."
        return "部分分段尚未载入时间范围，暂无法预估重叠 / 断档。"
    if en:
        return (
            f"Estimated: {summary['overlap_count']} overlap(s) totaling "
            f"{summary['overlap_total_s']:.3f}s; {summary['gap_count']} gap(s) > "
            f"{gap_threshold_s:g}s totaling {summary['gap_total_s']:.3f}s."
        )
    return (
        f"预估：{summary['overlap_count']} 处重叠，共 {summary['overlap_total_s']:.3f}s；"
        f"{summary['gap_count']} 处明显断档（>{gap_threshold_s:g}s），共 {summary['gap_total_s']:.3f}s。"
    )


def segment_tooltip(rec: Any, en: bool = False) -> str:
    """合并条目的 tooltip：列出来源文件明细（名称、行数、时间范围）。"""
    lines: list[str] = []
    if getattr(rec, "is_merged", False):
        lines.append("Merged from:" if en else "合并来源：")
        for i, snap in enumerate(getattr(rec, "merged_from", []) or [], 1):
            try:
                p = str(snap.get("path") or "")
            except AttributeError:
                p = ""
            info = ""
            for seg in getattr(rec, "segments_info", []) or []:
                if str(seg.get("source_id") or "") == str(snap.get("source_id") or ""):
                    info = (
                        f"  · {format_range(seg.get('start_s'), seg.get('end_s'))}"
                        f" · {int(seg.get('parsed_rows') or 0)} 行"
                    )
                    break
            lines.append(f"{i}. {Path(p).name}{info}")
    gaps = getattr(rec, "gaps", None) or []
    if gaps:
        lines.append(f"Gaps: {len(gaps)}" if en else f"断档：{len(gaps)} 处")
    return "\n".join(lines)


class ExternalMergeDialog(QDialog):
    """轻量确认框：调整分段顺序、选择重叠策略与断档阈值，并显示预估。"""

    def __init__(
        self,
        parent: QWidget | None,
        records: list[Any],
        *,
        en: bool | None = None,
        gap_threshold_s: float = 1.0,
        policy: str = POLICY_PREFER_LATER,
    ) -> None:
        super().__init__(parent)
        self._en = (i18n.current_language() == "en") if en is None else bool(en)
        self._records: dict[str, Any] = {str(r.source_id): r for r in records}
        # 默认按时间范围起点升序；没有范围的保持传入顺序排在后面。
        def _sort_key(item: tuple[int, Any]) -> tuple[int, float, int]:
            idx, rec = item
            start, _ = _range_of(rec)
            return (0, float(start), idx) if start is not None else (1, 0.0, idx)

        self._order_ids: list[str] = [str(r.source_id) for _, r in sorted(enumerate(records), key=_sort_key)]
        self.setWindowTitle("按时间合并为一个数据源" if not self._en else "Merge external files by time")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        hint = QLabel(
            "把选中的文件按清洗后的时间戳升序拼接为一个数据源；未选中的文件保持独立。"
            "合并后可随时右键「拆分回独立文件」。"
            if not self._en
            else "Concatenate the selected files by cleaned timestamp into one source. "
            "Other files stay independent; you can split it back anytime.",
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self._list_widget = QWidget(self)
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(4)
        root.addWidget(self._list_widget)

        opts = QHBoxLayout()
        lbl_policy = QLabel("时间重叠时：" if not self._en else "On overlap:")
        self.policy_combo = QComboBox(self)
        self.policy_combo.setObjectName("mergePolicyCombo")
        for key, zh, en_txt in POLICY_LABELS:
            self.policy_combo.addItem(en_txt if self._en else zh, key)
        idx = self.policy_combo.findData(policy)
        self.policy_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.policy_combo.currentIndexChanged.connect(self._update_summary)
        opts.addWidget(lbl_policy)
        opts.addWidget(self.policy_combo, 1)
        root.addLayout(opts)

        opt2 = QHBoxLayout()
        lbl_gap = QLabel("断档阈值：" if not self._en else "Gap threshold:")
        self.gap_spin = QDoubleSpinBox(self)
        self.gap_spin.setObjectName("mergeGapThreshold")
        self.gap_spin.setDecimals(3)
        self.gap_spin.setRange(0.0, 360000.0)
        self.gap_spin.setSingleStep(0.5)
        self.gap_spin.setSuffix(" s")
        self.gap_spin.setValue(max(0.0, float(gap_threshold_s)))
        self.gap_spin.valueChanged.connect(self._update_summary)
        gap_tip = QLabel(
            "相邻段间隔超过该值记为断档，绘图时断开折线不跨缺口连线。"
            if not self._en
            else "Intervals longer than this are recorded as gaps; plot lines will not bridge them.",
            self,
        )
        gap_tip.setWordWrap(True)
        opt2.addWidget(lbl_gap)
        opt2.addWidget(self.gap_spin)
        opt2.addWidget(gap_tip, 1)
        root.addLayout(opt2)

        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("mergeSummaryLabel")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        self.buttons = QDialogButtonBox(self)
        self.ok_button = self.buttons.addButton(
            "合并" if not self._en else "Merge", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.buttons.addButton(
            "取消" if not self._en else "Cancel", QDialogButtonBox.ButtonRole.RejectRole
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self._build_rows()

    # ------------------------------------------------------------- helpers
    def ordered_ids(self) -> list[str]:
        return list(self._order_ids)

    def ordered_records(self) -> list[Any]:
        return [self._records[sid] for sid in self._order_ids if sid in self._records]

    def policy(self) -> str:
        return str(self.policy_combo.currentData() or POLICY_PREFER_LATER)

    def gap_threshold_s(self) -> float:
        return float(self.gap_spin.value())

    def move_source(self, source_id: str, delta: int) -> None:
        try:
            idx = self._order_ids.index(source_id)
        except ValueError:
            return
        new_idx = max(0, min(len(self._order_ids) - 1, idx + delta))
        if new_idx == idx:
            return
        self._order_ids.insert(new_idx, self._order_ids.pop(idx))
        self._build_rows()

    def _build_rows(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        summary = preview_relations(self.ordered_records())
        for i, sid in enumerate(self._order_ids):
            rec = self._records.get(sid)
            if rec is None:
                continue
            row = QFrame(self._list_widget)
            row.setObjectName("mergeSegmentRow")
            row.setProperty("mergeSid", sid)
            hl = QHBoxLayout(row)
            hl.setContentsMargins(6, 4, 6, 4)
            hl.setSpacing(4)
            num = QLabel(f"{i + 1}.", row)
            num.setFixedWidth(20)
            hl.addWidget(num)
            name = QLabel(Path(str(getattr(rec, "path", ""))).name, row)
            name.setStyleSheet("font-weight: 600;")
            name.setToolTip(str(getattr(rec, "path", "")))
            hl.addWidget(name, 1)
            start, end = _range_of(rec)
            rng = QLabel(format_range(start, end), row)
            hl.addWidget(rng, 0)
            rel = summary[i] if i < len(summary) else {}
            if i > 0 and rel.get("gap_s") is not None:
                gap_s = float(rel.get("gap_s") or 0.0)
                ov = float(rel.get("overlap_s") or 0.0)
                if gap_s > max(0.0, self.gap_threshold_s()) + 1e-9:
                    rel_txt = f"↑ 断档 {gap_s:.3f}s"
                elif ov > 1e-9:
                    rel_txt = f"↔ 重叠 {ov:.3f}s"
                else:
                    rel_txt = "→ 接续"
                rel_lbl = QLabel(rel_txt, row)
                rel_lbl.setStyleSheet("color: #B26A00; font-size: 11px;" if "断档" in rel_txt else "font-size: 11px;")
                hl.addWidget(rel_lbl, 0)
            b_up = QToolButton(row)
            b_up.setObjectName("mergeMoveUpBtn")
            b_up.setText("↑")
            b_up.setToolTip("上移" if not self._en else "Move up")
            b_up.setEnabled(i > 0)
            b_up.clicked.connect(lambda _c=False, s=sid: self.move_source(s, -1))
            hl.addWidget(b_up)
            b_dn = QToolButton(row)
            b_dn.setObjectName("mergeMoveDownBtn")
            b_dn.setText("↓")
            b_dn.setToolTip("下移" if not self._en else "Move down")
            b_dn.setEnabled(i < len(self._order_ids) - 1)
            b_dn.clicked.connect(lambda _c=False, s=sid: self.move_source(s, 1))
            hl.addWidget(b_dn)
            self._list_layout.addWidget(row)
        self._update_summary()

    def _update_summary(self) -> None:
        summary = plan_summary(self.ordered_records(), self.gap_threshold_s())
        self.summary_label.setText(summary_text(summary, self.gap_threshold_s(), self._en))


def run_merge_dialog(parent: QWidget | None, records: list[Any], **kwargs: Any) -> dict[str, Any] | None:
    """弹窗确认；取消返回 None，确认返回 {source_ids, policy, gap_threshold_s}。"""
    dlg = ExternalMergeDialog(parent, records, **kwargs)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return {
        "source_ids": dlg.ordered_ids(),
        "policy": dlg.policy(),
        "gap_threshold_s": dlg.gap_threshold_s(),
    }


__all__ = [
    "POLICY_PREFER_LATER",
    "POLICY_PREFER_EARLIER",
    "POLICY_KEEP_ALL",
    "ExternalMergeDialog",
    "format_range",
    "plan_summary",
    "policy_label",
    "preview_relations",
    "run_merge_dialog",
    "segment_tooltip",
    "summary_text",
]
