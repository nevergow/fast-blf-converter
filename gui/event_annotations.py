#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件标注（书签层）。

一条事件标注 = 一个时间范围 + 标签 + 说明 + 颜色，可选附上事件峰值。
它在波形画布上方绘制彩色时间带与标签，点击标签可跳转；标注随 ``.fbc``
工程保存/恢复，并进入离线 HTML 报告的“事件标注”表。

本模块只依赖 Qt 与 i18n，不直接引用主窗口或绘图会话。
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

try:  # 脚本方式运行时 gui/ 已在 sys.path 首位
    import i18n
except ImportError:  # 作为包导入（gui.event_annotations）
    from gui import i18n


DEFAULT_ANNOTATION_COLOR = "#F59E0B"
ANNOTATION_COLORS: tuple[tuple[str, str], ...] = (
    ("琥珀", "#F59E0B"),
    ("蓝色", "#3B82F6"),
    ("绿色", "#10B981"),
    ("粉色", "#EC4899"),
    ("紫色", "#8B5CF6"),
    ("红色", "#EF4444"),
)
MAX_ANNOTATION_LABEL = 120
MAX_ANNOTATION_NOTE = 2000
MAX_ANNOTATIONS = 2000


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def normalize_annotation_color(value: Any) -> str:
    """把颜色归一化为 ``#RRGGBB``；非法值回落到默认琥珀色。"""
    raw = str(value or "").strip()
    if len(raw) == 7 and raw.startswith("#"):
        try:
            int(raw[1:], 16)
        except ValueError:
            pass
        else:
            return raw.upper()
    return DEFAULT_ANNOTATION_COLOR


def format_annotation_time(value: float) -> str:
    return f"{float(value):.3f} s"


def format_annotation_span(start: float, end: float) -> str:
    return f"{format_annotation_time(start)} → {format_annotation_time(end)}"


@dataclass
class Annotation:
    """一条可序列化的区间标注。起止时间使用与波形一致的秒。"""

    start: float
    end: float
    label: str = ""
    note: str = ""
    peak: float | None = None
    color: str = DEFAULT_ANNOTATION_COLOR
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def __post_init__(self) -> None:
        a, b = float(self.start), float(self.end)
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValueError("标注时间必须是有限数字")
        if b < a:
            a, b = b, a
        self.start, self.end = a, b
        self.label = str(self.label or "").strip()[:MAX_ANNOTATION_LABEL]
        self.note = str(self.note or "").strip()[:MAX_ANNOTATION_NOTE]
        self.color = normalize_annotation_color(self.color)
        if self.peak is not None and not _is_number(self.peak):
            self.peak = None
        if self.peak is not None:
            self.peak = float(self.peak)
        self.id = str(self.id or "").strip()[:64] or uuid.uuid4().hex

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def display_label(self) -> str:
        return self.label or i18n.tr("事件标注")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "label": self.label,
            "note": self.note,
            "peak": self.peak,
            "color": self.color,
        }

    def to_report_dict(self) -> dict[str, Any]:
        """离线 HTML 报告沿用的 {start,end,label,note,peak} 结构。"""
        return {
            "start": self.start,
            "end": self.end,
            "label": self.label,
            "note": self.note,
            "peak": self.peak,
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Annotation":
        if not isinstance(data, dict):
            raise ValueError("事件标注必须为 JSON 对象")
        if "start" not in data or "end" not in data:
            raise ValueError("事件标注缺少 start/end")
        if not (_is_number(data.get("start")) and _is_number(data.get("end"))):
            raise ValueError("事件标注的 start/end 必须为有限数字")
        return cls(
            start=float(data["start"]),
            end=float(data["end"]),
            label=str(data.get("label") or ""),
            note=str(data.get("note") or ""),
            peak=data.get("peak"),
            color=str(data.get("color") or DEFAULT_ANNOTATION_COLOR),
            id=str(data.get("id") or uuid.uuid4().hex),
        )


class AnnotationStore:
    """标注集合（由主窗口持有，overlay 与弹窗共享同一实例）。"""

    def __init__(self, changed: Any = None) -> None:
        # 不用 QObject 是为了让本模块也能在纯数据测试中直接使用；
        # changed 是可选回调，主窗口/overlay 可各自挂接。
        self._annotations: list[Annotation] = []
        self._changed = changed
        self._listeners: list[Any] = []

    def subscribe(self, callback: Any) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: Any) -> None:
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    def _emit_changed(self) -> None:
        if self._changed is not None:
            self._changed()
        for callback in list(self._listeners):
            callback()

    def __len__(self) -> int:
        return len(self._annotations)

    def count(self) -> int:
        return len(self._annotations)

    def annotations(self) -> list[Annotation]:
        return list(self._annotations)

    def sorted_annotations(self) -> list[Annotation]:
        return sorted(self._annotations, key=lambda item: (item.start, item.end, item.id))

    def get(self, annotation_id: str) -> Annotation | None:
        for item in self._annotations:
            if item.id == annotation_id:
                return item
        return None

    def add(self, annotation: Annotation) -> Annotation:
        if len(self._annotations) >= MAX_ANNOTATIONS:
            raise ValueError(f"事件标注最多允许 {MAX_ANNOTATIONS} 条")
        if any(item.id == annotation.id for item in self._annotations):
            raise ValueError("事件标注 id 重复")
        self._annotations.append(annotation)
        self._emit_changed()
        return annotation

    def replace(self, annotation: Annotation) -> bool:
        for index, item in enumerate(self._annotations):
            if item.id == annotation.id:
                self._annotations[index] = annotation
                self._emit_changed()
                return True
        return False

    def remove(self, annotation_id: str) -> bool:
        before = len(self._annotations)
        self._annotations = [item for item in self._annotations if item.id != annotation_id]
        if len(self._annotations) != before:
            self._emit_changed()
            return True
        return False

    def clear(self) -> bool:
        if not self._annotations:
            return False
        self._annotations = []
        self._emit_changed()
        return True

    def to_payload(self) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.sorted_annotations()]

    def to_report(self) -> list[dict[str, Any]]:
        return [item.to_report_dict() for item in self.sorted_annotations()]

    def load_payload(self, items: Iterable[Any] | None) -> None:
        parsed: list[Annotation] = []
        seen: set[str] = set()
        for raw in items or []:
            annotation = raw if isinstance(raw, Annotation) else Annotation.from_dict(raw)
            if annotation.id in seen:
                annotation.id = uuid.uuid4().hex
            seen.add(annotation.id)
            parsed.append(annotation)
        if len(parsed) > MAX_ANNOTATIONS:
            parsed = parsed[:MAX_ANNOTATIONS]
        self._annotations = parsed
        self._emit_changed()

    def clear_silently(self) -> None:
        self._annotations = []


class AnnotationOverlay(QWidget):
    """画在画布上方的透明标注层：时间带、标签徽章、点击与悬停提示。"""

    annotation_activated = Signal(object)

    def __init__(self, canvas: QWidget, store: AnnotationStore) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._store = store
        self._highlight: tuple[float, float] | None = None
        self._hit_rects: list[tuple[QRectF, Annotation]] = []
        self._hover_id: str | None = None
        self.setObjectName("annotationOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(canvas.rect())
        canvas.installEventFilter(self)
        store.subscribe(self.update)
        for signal_name in ("viewport_changed", "view_refreshed"):
            sig = getattr(canvas, signal_name, None)
            if sig is not None:
                try:
                    sig.connect(self._on_view_changed)
                except (RuntimeError, TypeError):
                    pass
        self.show()
        self.raise_()

    # ---- 公共 API ----
    def set_highlight(self, start: float, end: float) -> None:
        try:
            a, b = float(start), float(end)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(a) and math.isfinite(b)):
            return
        self._highlight = (min(a, b), max(a, b))
        self.update()

    def clear_highlight(self) -> None:
        if self._highlight is None:
            return
        self._highlight = None
        self.update()

    def highlight(self) -> tuple[float, float] | None:
        return self._highlight

    def marker_rects(self) -> list[tuple[QRectF, Annotation]]:
        """当前绘制出的标签徽章矩形（供测试与无障碍/自动化使用）。"""
        return list(self._hit_rects)

    def annotation_at(self, point: Any) -> Annotation | None:
        if isinstance(point, QPointF):
            pos = point
        else:
            pos = QPointF(point)
        for rect, annotation in reversed(self._hit_rects):
            if rect.contains(pos):
                return annotation
        return None

    def annotation_near(self, point: Any, tolerance: float = 8.0) -> Annotation | None:
        """右键命中：徽章矩形（含容差）或标注时间带本体。"""
        hit = self.annotation_at(point)
        if hit is not None:
            return hit
        try:
            pos = QPointF(point) if not isinstance(point, QPointF) else point
        except (TypeError, ValueError):
            return None
        for rect, annotation in reversed(self._hit_rects):
            if rect.adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(pos):
                return annotation
        plot = self._plot_rect()
        if plot is not None and plot.contains(pos):
            for annotation in reversed(self._store.sorted_annotations()):
                x0 = self._time_to_x(annotation.start, plot)
                x1 = self._time_to_x(annotation.end, plot)
                if x0 is None or x1 is None:
                    continue
                if min(x0, x1) - tolerance <= pos.x() <= max(x0, x1) + tolerance:
                    return annotation
        return None

    # ---- 事件 ----
    def _on_view_changed(self, *_args: Any) -> None:
        self.update()

    def eventFilter(self, watched: Any, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        if watched is self._canvas:
            etype = event.type()
            if etype in (
                QEvent.Type.Resize,
                QEvent.Type.Show,
                QEvent.Type.LayoutRequest,
            ):
                self.setGeometry(self._canvas.rect())
                self.raise_()
                self.update()
            elif etype == QEvent.Type.MouseMove:
                self._update_tooltip(event)
            elif etype == QEvent.Type.Leave:
                if self._hover_id is not None:
                    self._hover_id = None
                    QToolTip.hideText()
            elif etype == QEvent.Type.MouseButtonPress:
                try:
                    left = event.button() == Qt.MouseButton.LeftButton
                except AttributeError:
                    left = False
                if left:
                    annotation = self.annotation_at(event.position())
                    if annotation is not None:
                        self.annotation_activated.emit(annotation)
                        return True
        return super().eventFilter(watched, event)

    def _update_tooltip(self, event: Any) -> None:
        try:
            pos = event.position()
        except AttributeError:
            return
        annotation = self.annotation_at(pos)
        if annotation is None:
            if self._hover_id is not None:
                self._hover_id = None
                QToolTip.hideText()
            return
        if annotation.id == self._hover_id:
            return
        self._hover_id = annotation.id
        text = annotation.display_label
        text += "\n" + format_annotation_span(annotation.start, annotation.end)
        if annotation.note:
            text += "\n" + annotation.note[:300]
        try:
            QToolTip.showText(event.globalPosition().toPoint(), text, self)
        except (AttributeError, RuntimeError):
            pass

    # ---- 绘制 ----
    def _plot_rect(self) -> QRectF | None:
        rect = getattr(self._canvas, "_plot_rect", None)
        if rect is None:
            return None
        rect = QRectF(rect)
        if rect.width() <= 2 or rect.height() <= 2:
            return None
        return rect

    def _time_to_x(self, value: float, rect: QRectF) -> float | None:
        view = getattr(self._canvas, "_view", None)
        if not view or len(view) < 2:
            return None
        span = float(view[1]) - float(view[0])
        if span <= 0:
            return None
        return rect.left() + (float(value) - float(view[0])) / span * rect.width()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hit_rects = []
        rect = self._plot_rect()
        if rect is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            self._paint_highlight(painter, rect)
            self._paint_annotations(painter, rect)
        finally:
            painter.end()

    def _paint_highlight(self, painter: QPainter, rect: QRectF) -> None:
        if self._highlight is None:
            return
        x1 = self._time_to_x(self._highlight[0], rect)
        x2 = self._time_to_x(self._highlight[1], rect)
        if x1 is None or x2 is None:
            return
        left = max(rect.left(), min(x1, x2))
        right = min(rect.right(), max(x1, x2))
        if right < rect.left() or left > rect.right():
            return
        if right - left < 2.0:
            center = (left + right) / 2.0
            left = max(rect.left(), center - 1.5)
            right = min(rect.right(), center + 1.5)
        band = QRectF(left, rect.top(), max(2.0, right - left), rect.height())
        fill = QColor("#38BDF8")
        fill.setAlpha(44)
        painter.fillRect(band, fill)
        pen = QPen(QColor("#38BDF8"))
        pen.setWidthF(1.4)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(band)

    def _paint_annotations(self, painter: QPainter, rect: QRectF) -> None:
        view = getattr(self._canvas, "_view", None)
        if not view or len(view) < 2:
            return
        font = QFont(self.font())
        font.setPixelSize(11)
        metrics = QFontMetrics(font)
        for annotation in self._store.sorted_annotations():
            x1 = self._time_to_x(annotation.start, rect)
            x2 = self._time_to_x(annotation.end, rect)
            if x1 is None or x2 is None:
                continue
            left = max(rect.left(), min(x1, x2))
            right = min(rect.right(), max(x1, x2))
            if right < rect.left() or left > rect.right():
                continue
            if right - left < 2.0:
                center = (left + right) / 2.0
                left = max(rect.left(), center - 1.0)
                right = min(rect.right(), center + 1.0)
            if right < left:
                continue
            color = QColor(normalize_annotation_color(annotation.color))
            fill = QColor(color)
            fill.setAlpha(34)
            band = QRectF(left, rect.top() + 19.0, max(2.0, right - left),
                          max(4.0, rect.height() - 20.0))
            painter.fillRect(band, fill)
            pen = QPen(color)
            pen.setWidthF(1.2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(band)

            text = f"◆ {annotation.display_label}"
            max_width = int(max(40.0, min(260.0, rect.width() - 4.0)))
            width = min(max_width, metrics.horizontalAdvance(text) + 14)
            elided = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(1, width - 10))
            badge_x = min(left, rect.right() - width)
            badge_x = max(rect.left(), badge_x)
            badge = QRectF(badge_x, rect.top() + 1.0, float(width), 18.0)
            badge_color = QColor(color)
            badge_color.setAlpha(232)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge_color)
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF") if color.lightnessF() < 0.72 else QColor("#0B1220"))
            painter.drawText(
                badge.adjusted(5.0, 0.0, -4.0, 0.0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                elided,
            )
            self._hit_rects.append((badge.adjusted(-2.0, -2.0, 2.0, 2.0), annotation))


class AnnotationEditDialog(QDialog):
    """新增 / 编辑单条事件标注。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        start: float = 0.0,
        end: float = 0.0,
        label: str = "",
        note: str = "",
        peak: float | None = None,
        color: str | None = None,
        annotation: Annotation | None = None,
    ) -> None:
        super().__init__(parent)
        self._annotation_id: str | None = None
        self._peak = peak
        if annotation is not None:
            start, end = annotation.start, annotation.end
            label, note = annotation.label, annotation.note
            color, self._peak = annotation.color, annotation.peak
            self._annotation_id = annotation.id
            self.setWindowTitle(i18n.tr("编辑事件标注"))
        else:
            self.setWindowTitle(i18n.tr("添加事件标注"))
        self._result: Annotation | None = None
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.start_spin = _time_spin(start)
        self.end_spin = _time_spin(end)
        form.addRow(i18n.tr("开始时间 (s)"), self.start_spin)
        form.addRow(i18n.tr("结束时间 (s)"), self.end_spin)

        self.label_edit = QLineEdit()
        self.label_edit.setMaxLength(MAX_ANNOTATION_LABEL)
        self.label_edit.setText(str(label or ""))
        self.label_edit.setPlaceholderText(i18n.tr("例如：欠压触发，需复查 BMS 策略"))
        form.addRow(i18n.tr("标签"), self.label_edit)

        self.note_edit = QPlainTextEdit()
        self.note_edit.setPlainText(str(note or ""))
        self.note_edit.setMaximumHeight(90)
        self.note_edit.setPlaceholderText(i18n.tr("补充说明（可选）"))
        form.addRow(i18n.tr("说明"), self.note_edit)

        self.color_combo = QComboBox()
        for color_name, hex_color in ANNOTATION_COLORS:
            self.color_combo.addItem(i18n.tr(color_name), hex_color)
            self.color_combo.setItemData(
                self.color_combo.count() - 1, QColor(hex_color), Qt.ItemDataRole.DecorationRole
            )
        normalized = normalize_annotation_color(color)
        found = self.color_combo.findData(normalized)
        if found < 0:
            self.color_combo.addItem(normalized, normalized)
            found = self.color_combo.count() - 1
        self.color_combo.setCurrentIndex(max(0, found))
        form.addRow(i18n.tr("颜色"), self.color_combo)
        if self._peak is not None:
            peak_label = QLabel(f"{float(self._peak):.6g}")
            peak_label.setToolTip(i18n.tr("来自事件检索的峰值，不需要手工填写"))
            form.addRow(i18n.tr("峰值"), peak_label)
        layout.addLayout(form)

        hint = QLabel(i18n.tr("标注会随 .fbc 工程保存，并显示在时间轴和导出的 HTML 报告中。"))
        hint.setWordWrap(True)
        hint.setObjectName("annotationHint")
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_btn = QPushButton(i18n.tr("确定"))
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton(i18n.tr("取消"))
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.ok_btn)
        layout.addLayout(buttons)

    def accept(self) -> None:  # noqa: D401 - Qt override
        start = float(self.start_spin.value())
        end = float(self.end_spin.value())
        if end < start:
            QMessageBox.warning(
                self, self.windowTitle(), i18n.tr("结束时间不能早于开始时间。")
            )
            return
        self._result = Annotation(
            start=start,
            end=end,
            label=self.label_edit.text(),
            note=self.note_edit.toPlainText(),
            peak=self._peak,
            color=str(self.color_combo.currentData() or DEFAULT_ANNOTATION_COLOR),
            id=self._annotation_id or uuid.uuid4().hex,
        )
        super().accept()

    def annotation(self) -> Annotation | None:
        return self._result


def _time_spin(value: float) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setDecimals(3)
    spin.setRange(-1.0e12, 1.0e12)
    spin.setSingleStep(0.1)
    spin.setSuffix(" s")
    spin.setKeyboardTracking(False)
    try:
        spin.setValue(float(value))
    except (TypeError, ValueError):
        spin.setValue(0.0)
    return spin


class AnnotationManagerDialog(QDialog):
    """标注列表：新增、编辑、删除，选中后跳转并高亮。"""

    def __init__(
        self,
        store: AnnotationStore,
        parent: QWidget | None = None,
        *,
        default_range: tuple[float, float] | None = None,
        quiet_dialogs: bool = False,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._default_range = default_range or (0.0, 1.0)
        self._quiet_dialogs = quiet_dialogs
        self.chosen_annotation: Annotation | None = None
        self.setWindowTitle(i18n.tr("管理事件标注"))
        self.setMinimumWidth(560)
        self.setMinimumHeight(360)

        layout = QVBoxLayout(self)
        self.list_widget = QListWidget()
        self.list_widget.setWordWrap(True)
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list_widget.currentItemChanged.connect(lambda *_: self._sync_buttons())
        self.list_widget.itemDoubleClicked.connect(lambda *_: self.accept_selected())
        layout.addWidget(self.list_widget, 1)

        self.empty_label = QLabel(i18n.tr("还没有事件标注。选择一段波形后，通过「添加事件标注…」记录发现。"))
        self.empty_label.setWordWrap(True)
        self.empty_label.setObjectName("annotationEmptyHint")
        layout.addWidget(self.empty_label)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton(i18n.tr("添加…"))
        self.edit_btn = QPushButton(i18n.tr("编辑…"))
        self.delete_btn = QPushButton(i18n.tr("删除"))
        self.jump_btn = QPushButton(i18n.tr("跳转并高亮"))
        self.jump_btn.setDefault(True)
        self.clear_btn = QPushButton(i18n.tr("清空全部"))
        close_btn = QPushButton(i18n.tr("关闭"))
        for button in (self.add_btn, self.edit_btn, self.delete_btn, self.jump_btn, self.clear_btn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

        self.add_btn.clicked.connect(self.add_annotation)
        self.edit_btn.clicked.connect(self.edit_selected)
        self.delete_btn.clicked.connect(self.delete_selected)
        self.jump_btn.clicked.connect(self.accept_selected)
        self.clear_btn.clicked.connect(self.clear_all)
        close_btn.clicked.connect(self.reject)
        self._store.subscribe(self._rebuild)
        self._rebuild()

    def _selected(self) -> Annotation | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return self._store.get(str(item.data(Qt.ItemDataRole.UserRole) or ""))

    def _rebuild(self) -> None:
        current = self._selected()
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for annotation in self._store.sorted_annotations():
            duration = annotation.duration
            kind = i18n.tr("点") if duration <= 0.0 else i18n.tr("区间")
            text = f"{annotation.display_label}   [{i18n.tr('类型')}: {kind}]"
            text += "\n" + format_annotation_span(annotation.start, annotation.end)
            text += f"   ({duration:.3f} s)"
            if annotation.note:
                text += "\n" + annotation.note[:120]
            if annotation.peak is not None:
                text += f"   · {i18n.tr('峰值')} {annotation.peak:.6g}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, annotation.id)
            tip = annotation.note or annotation.display_label
            item.setToolTip(tip)
            self.list_widget.addItem(item)
            if current is not None and annotation.id == current.id:
                self.list_widget.setCurrentItem(item)
            elif current is None and self.list_widget.currentItem() is None:
                self.list_widget.setCurrentItem(item)
        self.list_widget.blockSignals(False)
        self.empty_label.setVisible(self.list_widget.count() == 0)
        self.list_widget.setVisible(self.list_widget.count() > 0)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has_selection = self._selected() is not None
        for button in (self.edit_btn, self.delete_btn, self.jump_btn):
            button.setEnabled(has_selection)
        self.clear_btn.setEnabled(self._store.count() > 0)

    def add_annotation(self) -> None:
        dialog = AnnotationEditDialog(
            self, start=self._default_range[0], end=self._default_range[1]
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        annotation = dialog.annotation()
        if annotation is None:
            return
        try:
            self._store.add(annotation)
        except ValueError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        self._select(annotation.id)

    def edit_selected(self) -> None:
        annotation = self._selected()
        if annotation is None:
            return
        dialog = AnnotationEditDialog(self, annotation=annotation)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dialog.annotation()
        if updated is not None:
            self._store.replace(updated)
            self._select(updated.id)

    def delete_selected(self) -> None:
        annotation = self._selected()
        if annotation is None:
            return
        if not self._quiet_dialogs:
            answer = QMessageBox.question(
                self,
                self.windowTitle(),
                i18n.tr("确定删除这条事件标注吗？"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._store.remove(annotation.id)

    def clear_all(self) -> None:
        if self._store.count() == 0:
            return
        if not self._quiet_dialogs:
            answer = QMessageBox.question(
                self,
                self.windowTitle(),
                i18n.tr("确定清空全部事件标注吗？此操作不可撤销。"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._store.clear()

    def accept_selected(self) -> None:
        annotation = self._selected()
        if annotation is None:
            return
        self.chosen_annotation = annotation
        self.accept()

    def _select(self, annotation_id: str) -> None:
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == annotation_id:
                self.list_widget.setCurrentItem(item)
                return

    def done(self, result: int) -> None:  # noqa: D401 - Qt override
        try:
            self._store.unsubscribe(self._rebuild)
        except Exception:  # noqa: BLE001
            pass
        super().done(result)


__all__ = [
    "ANNOTATION_COLORS",
    "DEFAULT_ANNOTATION_COLOR",
    "Annotation",
    "AnnotationEditDialog",
    "AnnotationManagerDialog",
    "AnnotationOverlay",
    "AnnotationStore",
    "format_annotation_span",
    "format_annotation_time",
    "normalize_annotation_color",
]
