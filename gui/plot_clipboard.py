"""High-DPI waveform screenshot rendering & clipboard copy with non-blocking toast (Roadmap 3.7)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication, QLabel, QWidget

try:
    import i18n
    import theme_tokens
    from plot_format import _finite, _format_delta_time, format_tick_time
except ImportError:
    from gui import i18n, theme_tokens
    from gui.plot_format import _finite, _format_delta_time, format_tick_time


def _header_readout_lines(workspace) -> tuple[list[tuple[str, str]], str]:
    """Collect legend entries ``(color_hex, label)`` and cursor summary for clean HD captures."""
    canvas = workspace.canvas
    legend: list[tuple[str, str]] = []
    if workspace._x_mode == "xy":  # noqa: SLF001
        for item in workspace.xy_canvas.series_data():
            key = str(item.get("key") or "")
            name = str(item.get("name") or key)
            unit = str(item.get("unit") or "").strip()
            col = str(item.get("color") or theme_tokens.current().accent)
            legend.append((col, f"{name} [{unit}]" if unit else name))
    elif canvas.mode in ("multi_axis", "single_axis"):
        for key in canvas.visible_keys():
            meta = canvas._signal_meta.get(key) or {}  # noqa: SLF001
            name = str(meta.get("signal") or key)
            unit = canvas.effective_unit(key)
            col = canvas.style(key).color
            legend.append((col, f"{name} [{unit}]" if unit else name))

    payload = canvas._cursor_data_payload()  # noqa: SLF001
    parts: list[str] = []
    tf = str(payload.get("time_format") or "relative_s")
    t_min_str = payload.get("t_min_str") or ""
    raw_min = float(payload.get("raw_min") or 0.0)
    cross_day = bool(payload.get("cross_day", False))
    for tag, field in (("C", "cursor_c"), ("A", "cursor_a"), ("B", "cursor_b")):
        val = payload.get(field)
        if _finite(val):
            txt = format_tick_time(float(val), tf, t_min_str, raw_min=raw_min, include_date=cross_day)
            parts.append(f"{tag}: {txt}")
    dt = payload.get("dt")
    if _finite(dt):
        parts.append(f"Δt: {_format_delta_time(float(dt))}")
    return legend, "   ·   ".join(parts)


def render_waveform_hd(workspace, *, scale: float | None = None) -> QImage | None:
    """Render clean high-DPI waveform image (axes, legend/names, units, ref lines, cursors, readouts; no UI buttons)."""
    if not workspace.has_data():
        return None
    is_xy = workspace._x_mode == "xy"  # noqa: SLF001
    target_widget = workspace.xy_canvas if is_xy else workspace.canvas
    w = max(1, int(target_widget.width()))
    h = max(1, int(target_widget.height()))
    dpr = float(scale) if (scale is not None and scale > 0) else max(2.0, float(target_widget.devicePixelRatioF()))

    legend, cursor_summary = _header_readout_lines(workspace)
    header_h = 0
    if legend:
        header_h += 26
    if cursor_summary:
        header_h += 22
    if header_h > 0:
        header_h += 6

    total_h = h + header_h
    img = QImage(max(1, int(round(w * dpr))), max(1, int(round(total_h * dpr))), QImage.Format.Format_ARGB32)
    img.setDevicePixelRatio(dpr)
    pal = theme_tokens.current()
    img.fill(QColor(pal.plot_bg))

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    try:
        # Optional crisp legend + cursor readout bar (no interactive buttons)
        if header_h > 0:
            painter.fillRect(QRectF(0.0, 0.0, float(w), float(header_h)), QColor(pal.surface_header))
            painter.setPen(QPen(QColor(pal.border), 1.0))
            painter.drawLine(QPointF(0.0, float(header_h) - 0.5), QPointF(float(w), float(header_h) - 0.5))
            y_cursor = 4.0
            if legend:
                font = QFont(target_widget.font())
                font.setPointSizeF(max(8.0, font.pointSizeF() - 1.0))
                font.setWeight(QFont.Weight.DemiBold)
                painter.setFont(font)
                fm = QFontMetrics(font)
                x_cursor = 12.0
                for col_hex, label in legend:
                    tw = float(fm.horizontalAdvance(label))
                    if x_cursor + 14.0 + tw > w - 12.0:
                        break
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(col_hex))
                    painter.drawRoundedRect(QRectF(x_cursor, y_cursor + 5.0, 9.0, 9.0), 2.0, 2.0)
                    painter.setPen(QColor(pal.text_primary))
                    painter.drawText(
                        QRectF(x_cursor + 13.0, y_cursor, tw + 4.0, 20.0),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                        label,
                    )
                    x_cursor += 13.0 + tw + 14.0
                y_cursor += 24.0
            if cursor_summary:
                font = QFont(target_widget.font())
                font.setPointSizeF(max(8.0, font.pointSizeF() - 1.2))
                painter.setFont(font)
                painter.setPen(QColor(pal.text_secondary))
                painter.drawText(
                    QRectF(12.0, y_cursor, max(20.0, float(w) - 24.0), 20.0),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    cursor_summary,
                )

        painter.save()
        if is_xy:
            target_widget.render(painter, QPoint(0, header_h))
        else:
            canvas = workspace.canvas
            old_cache = canvas._cache  # noqa: SLF001
            old_full = canvas._full_render  # noqa: SLF001
            old_ss = getattr(canvas, "_screenshot_mode", False)
            canvas._cache = canvas.full_window_caches()  # noqa: SLF001
            canvas._full_render = True  # noqa: SLF001
            canvas._screenshot_mode = True  # noqa: SLF001
            canvas._geometry.clear()  # noqa: SLF001
            canvas._backing_pixmap = None  # noqa: SLF001
            try:
                canvas.render(painter, QPoint(0, header_h))
            finally:
                canvas._screenshot_mode = old_ss  # noqa: SLF001
                canvas._full_render = old_full  # noqa: SLF001
                canvas._cache = old_cache  # noqa: SLF001
                canvas._invalidate_layout()  # noqa: SLF001
        painter.restore()
    finally:
        painter.end()
    return img


def copy_waveform_to_clipboard(workspace, *, scale: float | None = None) -> QImage | None:
    """Render the active waveform at high DPI and write it to the system clipboard."""
    img = render_waveform_hd(workspace, scale=scale)
    if img is None or img.isNull():
        return None
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setImage(img)
    return img


class ClipboardToast(QLabel):
    """Lightweight non-blocking toast shown briefly after copying a screenshot."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("clipboardToast")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setVisible(False)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.apply_theme()

    def show_message(self, text: str, *, duration_ms: int = 1500) -> None:
        self.setText(text)
        self.adjustSize()
        self.resize(self.width() + 24, max(28, self.height() + 10))
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(max(200, int(duration_ms)))

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(12, (parent.width() - self.width()) // 2)
        y = 14
        self.move(x, y)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.setStyleSheet(
            f"QLabel#clipboardToast {{ background: {pal.surface_header}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.accent}; border-radius: 14px; padding: 4px 12px; "
            f"font-size: 12px; font-weight: 600; }}"
        )
