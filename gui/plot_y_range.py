"""Custom Y-axis range dialog and axis-band hit-testing across all plot views (Roadmap 3.4)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n
    import theme_tokens
    from plot_format import _fmt_num, _safe_range
except ImportError:
    from gui import i18n, theme_tokens
    from gui.plot_format import _fmt_num, _safe_range


def format_bound(val: float) -> str:
    """Format a Y-axis min/max numeric bound cleanly for line-edit inputs."""
    return _fmt_num(float(val), 8)


def parse_y_range(min_text: str, max_text: str) -> tuple[tuple[float, float] | None, str]:
    """Parse and validate user-entered ``min`` / ``max`` strings (strictly ``min < max``)."""
    raw_min = str(min_text or "").strip()
    raw_max = str(max_text or "").strip()
    try:
        lo = float(raw_min)
        hi = float(raw_max)
    except ValueError:
        return None, i18n.tr("请输入有效的数字")
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return None, i18n.tr("请输入有效的数字")
    if lo >= hi:
        return None, i18n.tr("最小值必须严格小于最大值")
    return (lo, hi), ""


class YAxisRangeDialog(QDialog):
    """Compact modal dialog to set a locked manual Y-axis range or restore automatic scaling."""

    def __init__(
        self,
        *,
        axis_label: str,
        current_lo: float,
        current_hi: float,
        is_locked: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("yAxisRangeDialog")
        self.setWindowTitle(i18n.tr("设置 Y 轴范围"))
        self.setMinimumWidth(300)
        self._result_action: str = "cancel"
        self._result_range: tuple[float, float] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl_axis = QLabel(axis_label, self)
        lbl_axis.setObjectName("yRangeAxisLabel")
        lbl_axis.setWordWrap(True)
        lay.addWidget(lbl_axis)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.edit_min = QLineEdit(_fmt_num(float(current_lo), 8), self)
        self.edit_min.setObjectName("yRangeMinEdit")
        self.edit_max = QLineEdit(_fmt_num(float(current_hi), 8), self)
        self.edit_max.setObjectName("yRangeMaxEdit")
        form.addRow(i18n.tr("最小值"), self.edit_min)
        form.addRow(i18n.tr("最大值"), self.edit_max)
        lay.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setObjectName("yRangeErrorLabel")
        self.lbl_error.setVisible(False)
        lay.addWidget(self.lbl_error)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_auto = QPushButton(i18n.tr("恢复自动"), self)
        self.btn_auto.setObjectName("yRangeAutoBtn")
        self.btn_auto.setEnabled(bool(is_locked))
        self.btn_auto.clicked.connect(self._on_auto)
        btn_row.addWidget(self.btn_auto)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton(i18n.tr("取消"), self)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_ok = QPushButton(i18n.tr("确定"), self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        btn_row.addWidget(self.btn_ok)
        lay.addLayout(btn_row)

        self.edit_min.textChanged.connect(self._validate_live)
        self.edit_max.textChanged.connect(self._validate_live)
        self._apply_theme()
        self._validate_live()

    def _apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.setStyleSheet(
            f"QDialog#yAxisRangeDialog {{ background: {pal.surface}; color: {pal.text_primary}; }}"
            f"QLabel#yRangeAxisLabel {{ color: {pal.text_secondary}; font-size: 12px; font-weight: 600; }}"
            f"QLabel#yRangeErrorLabel {{ color: {pal.error}; font-size: 11px; }}"
        )

    def _validate_live(self) -> bool:
        parsed, err = parse_y_range(self.edit_min.text(), self.edit_max.text())
        ok = parsed is not None
        self.lbl_error.setText(err)
        self.lbl_error.setVisible(bool(err))
        self.btn_ok.setEnabled(ok)
        return ok

    def _on_ok(self) -> None:
        parsed, err = parse_y_range(self.edit_min.text(), self.edit_max.text())
        if parsed is None:
            self.lbl_error.setText(err)
            self.lbl_error.setVisible(True)
            self.btn_ok.setEnabled(False)
            return
        self._result_action = "set"
        self._result_range = parsed
        self.accept()

    def _on_auto(self) -> None:
        self._result_action = "auto"
        self._result_range = None
        self.accept()

    def result_action(self) -> str:
        return self._result_action

    def result_range(self) -> tuple[float, float] | None:
        return self._result_range

    @classmethod
    def prompt(
        cls,
        parent: QWidget | None,
        *,
        axis_label: str,
        current_lo: float,
        current_hi: float,
        is_locked: bool = False,
    ) -> tuple[str, tuple[float, float] | None]:
        dlg = cls(
            axis_label=axis_label,
            current_lo=current_lo,
            current_hi=current_hi,
            is_locked=is_locked,
            parent=parent,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return dlg.result_action(), dlg.result_range()
        return "cancel", None


def hit_y_axis(canvas, pos: QPointF | None) -> tuple[str, list[str], tuple[float, float], bool] | None:
    """Detect whether *pos* falls on any Y-axis band of *canvas* (all time-series modes)."""
    if pos is None:
        return None
    for axis_id, keys, band in canvas._y_axis_bands():  # noqa: SLF001
        if not keys or band.width() <= 1 or band.height() <= 1:
            continue
        if band.contains(pos):
            lo, hi = _safe_range(*canvas._y_range(keys[0]))  # noqa: SLF001
            is_locked = any(canvas.y_override(k) is not None for k in keys)
            if len(keys) == 1:
                meta = canvas._signal_meta.get(keys[0]) or {}  # noqa: SLF001
                sig = str(meta.get("signal") or keys[0])
                unit = canvas.effective_unit(keys[0])
                label = f"{sig} [{unit}]" if unit else sig
            else:
                unit = canvas.effective_unit(keys[0])
                label = f"{axis_id} ({len(keys)})" if not unit else f"{unit} ({len(keys)})"
            return label, list(keys), (lo, hi), is_locked
    return None


def hit_xy_y_axis(xy_canvas, pos: QPointF | None) -> tuple[str, tuple[float, float], bool] | None:
    """Detect whether *pos* falls on the Y-axis area of *xy_canvas*."""
    if pos is None:
        return None
    rect = xy_canvas._plot_area()  # noqa: SLF001
    band = QRectF(0.0, rect.top(), rect.left(), rect.height())
    if band.width() <= 1 or band.height() <= 1 or not band.contains(pos):
        return None
    lo, hi = _safe_range(float(xy_canvas._view_y[0]), float(xy_canvas._view_y[1]))  # noqa: SLF001
    unit = str(getattr(xy_canvas, "_y_unit", "") or "").strip()
    label = f"Y [{unit}]" if unit else "Y"
    return label, (lo, hi), xy_canvas.y_override() is not None
