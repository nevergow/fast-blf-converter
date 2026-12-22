"""Stage C (C3): Multi-Source Time Alignment & Per-File Δt Offset Dialog.

Supports:
- Per-file manual Δt in seconds (positive shifts external timestamps forward: t_aligned = t_raw + Δt).
- Undo / revert to previous Δt without re-decoding disk or BLF cache.
- Automatic current-edge alignment suggestion via Rust `PlotSession.suggest_external_offset`,
  displaying matched edge counts, candidate Δt, confidence, and polarity/ambiguity warnings.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ExternalAlignDialog(QDialog):
    """Per-file Δt manual adjustment & current-edge auto-alignment suggestion dialog (C3)."""

    def __init__(
        self,
        *,
        source_name: str,
        current_offset_s: float,
        ref_signals: list[dict[str, Any]],
        ext_signals: list[dict[str, Any]],
        session: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"时间对齐与偏移 Δt — {source_name}")
        self.resize(640, 440)
        self._original_offset_s = float(current_offset_s)
        self._session = session
        self._candidates: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Manual Δt row
        m_row = QHBoxLayout()
        m_row.addWidget(QLabel("手动时间偏移 Δt（正值向后平移）：", self))
        self.spin_offset = QDoubleSpinBox(self)
        self.spin_offset.setRange(-86400.0, 86400.0)
        self.spin_offset.setDecimals(4)
        self.spin_offset.setSingleStep(0.1)
        self.spin_offset.setSuffix(" s")
        self.spin_offset.setValue(float(current_offset_s))
        m_row.addWidget(self.spin_offset, 1)

        self.btn_revert = QPushButton("撤销恢复原值", self)
        self.btn_revert.clicked.connect(lambda: self.spin_offset.setValue(self._original_offset_s))
        m_row.addWidget(self.btn_revert)
        root.addLayout(m_row)

        # Edge auto-suggest row
        root.addWidget(QLabel("按电流突变沿自动建议偏移（基于 Rust 斜率突变检测）：", self))
        e_row = QHBoxLayout()
        self.combo_ref = QComboBox(self)
        self.combo_ref.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ref.setMinimumContentsLength(10)
        for s in ref_signals:
            nm = str(s.get("signal") or s.get("label") or s.get("key") or "")
            un = str(s.get("unit") or "").strip()
            self.combo_ref.addItem(f"{nm} ({un})" if un else nm, s.get("key"))
        self.combo_ext = QComboBox(self)
        self.combo_ext.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ext.setMinimumContentsLength(10)
        for s in ext_signals:
            nm = str(s.get("signal") or s.get("label") or s.get("key") or "")
            un = str(s.get("unit") or "").strip()
            self.combo_ext.addItem(f"{nm} ({un})" if un else nm, s.get("key"))
        self.spin_slope = QDoubleSpinBox(self)
        self.spin_slope.setRange(0.1, 100000.0)
        self.spin_slope.setValue(10.0)
        self.spin_slope.setSuffix(" /s")
        self.btn_suggest = QPushButton("检测建议偏移", self)
        self.btn_suggest.setEnabled(session is not None and bool(ref_signals) and bool(ext_signals))
        self.btn_suggest.clicked.connect(self._on_suggest)

        e_row.addWidget(QLabel("主源信号:", self))
        e_row.addWidget(self.combo_ref, 1)
        e_row.addWidget(QLabel("外部信号:", self))
        e_row.addWidget(self.combo_ext, 1)
        e_row.addWidget(self.spin_slope, 0)
        e_row.addWidget(self.btn_suggest, 0)
        root.addLayout(e_row)

        self.lbl_info = QLabel("", self)
        self.lbl_info.setWordWrap(True)
        root.addWidget(self.lbl_info)

        self.tbl = QTableWidget(self)
        self.tbl.setColumnCount(4)
        self.tbl.setHorizontalHeaderLabels(["候选 Δt (s)", "匹配沿数", "置信度", "主源/外部沿时刻 (s)"])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.itemClicked.connect(self._on_candidate_clicked)
        root.addWidget(self.tbl, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        b_cancel = QPushButton("取消", self)
        b_cancel.clicked.connect(self.reject)
        self.btn_apply = QPushButton("应用偏移 Δt", self)
        self.btn_apply.setObjectName("primaryButton")
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self.accept)
        foot.addWidget(b_cancel)
        foot.addWidget(self.btn_apply)
        root.addLayout(foot)

    def _on_suggest(self) -> None:
        if self._session is None:
            return
        rk = str(self.combo_ref.currentData() or "")
        ek = str(self.combo_ext.currentData() or "")
        if not rk or not ek:
            return
        res = self._session.suggest_external_offset(rk, ek, float(self.spin_slope.value()), 5)
        self._candidates = list(res.get("candidates") or [])
        warnings = list(res.get("warnings") or [])
        self.tbl.setRowCount(len(self._candidates))
        for i, c in enumerate(self._candidates):
            self.tbl.setItem(i, 0, QTableWidgetItem(f"{float(c['delta_t_s']):+.4f}"))
            self.tbl.setItem(i, 1, QTableWidgetItem(str(c["matched_edges"])))
            self.tbl.setItem(i, 2, QTableWidgetItem(f"{float(c['confidence']) * 100:.1f}%"))
            self.tbl.setItem(i, 3, QTableWidgetItem(f"{c['ref_edge_t']:.3f} / {c['ext_edge_t']:.3f}"))
        if warnings:
            self.lbl_info.setText("⚠ " + "；".join(warnings))
        elif self._candidates:
            # Click to adopt; auto-fill top candidate only when unambiguous (no warnings)
            self.spin_offset.setValue(self._original_offset_s + float(self._candidates[0]["delta_t_s"]))
            self.lbl_info.setText(
                f"✓ 检测到 {res['ref_edges']}/{res['ext_edges']} 处突变沿，已预填最高置信度候选（可点选或撤销）"
            )
        else:
            self.lbl_info.setText("未找到匹配的突变沿候选，请手动输入 Δt")

    def _on_candidate_clicked(self, item: QTableWidgetItem) -> None:
        r = item.row()
        if 0 <= r < len(self._candidates):
            self.spin_offset.setValue(self._original_offset_s + float(self._candidates[r]["delta_t_s"]))

    def offset_seconds(self) -> float:
        return float(self.spin_offset.value())


__all__ = ["ExternalAlignDialog"]
