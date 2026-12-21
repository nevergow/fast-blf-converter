#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""X-Y 相关性散点/轨迹画布组件（``gui/plot_xy.py``）。

独立渲染器，不访问会话或主窗口私有状态；仅接收由外部传入的 XY 数据字典与样式映射，通过 Qt Signal 回传交互事件。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

try:
    import theme_tokens  # type: ignore
    from plot_xy_readout import XyTimeLookup
    from plot_format import (  # type: ignore
        ReferenceLine,
        _finite,
        _fmt_num,
        _nice_ticks,
        _qt_pen_style,
        _safe_range,
        _scaled_font,
        is_trackpad_wheel_event,
        wheel_zoom_delta,
    )
except ImportError:
    from gui import theme_tokens  # type: ignore
    from gui.plot_xy_readout import XyTimeLookup
    from gui.plot_format import (  # type: ignore
        ReferenceLine,
        _finite,
        _fmt_num,
        _nice_ticks,
        _qt_pen_style,
        _safe_range,
        _scaled_font,
        is_trackpad_wheel_event,
        wheel_zoom_delta,
    )


class XyPlotCanvas(QWidget):
    """自定义 X 轴信号 × Y 轴信号（类 CANalyzer X-Y Mode）交互画布。

    支持：散点云图 / 时序轨迹连线、滚轮双轴缩放、左键平移、右键框选放大、双击复位、
    水平(Y)/垂直(X)平行参考线、以及 PNG 截图导出。
    """

    context_menu_requested = Signal(QPoint)
    sample_hovered = Signal(float)
    y_axis_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("xyPlotCanvas")
        self.setMouseTracking(True)
        self._x_label: str = ""
        self._x_unit: str = ""
        self._y_unit: str = ""
        self._series: list[dict] = []  # [{key, name, unit, color, width, x, y, t, raw_count}]
        self._time_lookup = XyTimeLookup()
        self._last_sample_time: float | None = None
        self._draw_style: str = "scatter"  # "scatter" | "line"
        self._align_mode: str = "zoh"
        self._ref_lines: list[ReferenceLine] = []
        self._full_x: list[float] = [0.0, 1.0]
        self._full_y: list[float] = [0.0, 1.0]
        self._view_x: list[float] = [0.0, 1.0]
        self._view_y: list[float] = [0.0, 1.0]
        self._y_locked: tuple[float, float] | None = None
        self._empty_msg: str = "请在右侧「坐标轴与视图 → X 轴」选择 X 轴信号，并确保至少还有 1 条可见 Y 信号"
        self._hover_pos: QPointF | None = None
        self._drag_anchor: QPointF | None = None
        self._drag_orig_x: list[float] = [0.0, 1.0]
        self._drag_orig_y: list[float] = [0.0, 1.0]
        self._select_anchor: QPointF | None = None
        self._select_pos: QPointF | None = None
        self._last_context_pos: QPointF | None = None

    def set_xy_data(self, *, x_label: str, x_unit: str, series: list[dict],
                    draw_style: str = "scatter", align_mode: str = "zoh",
                    ref_lines: list[ReferenceLine] | None = None,
                    reset_view: bool = True,
                    empty_message: str | None = None) -> None:
        self._x_label = str(x_label or "")
        self._x_unit = str(x_unit or "").strip()
        self._series = list(series or [])
        self._time_lookup.set_data(self._series)
        self.reset_readout_hover()
        self._draw_style = "line" if draw_style == "line" else "scatter"
        self._align_mode = str(align_mode or "zoh")
        if empty_message is not None:
            self._empty_msg = str(empty_message)
        elif not self._series:
            self._empty_msg = "请在上方分别选择 X 轴信号与 Y 轴信号"
        if ref_lines is not None:
            self._ref_lines = list(ref_lines)
        units = {str(s.get("unit") or "").strip() for s in self._series if str(s.get("unit") or "").strip()}
        self._y_unit = next(iter(units)) if len(units) == 1 else ("混合单位" if len(units) > 1 else "")

        xs: list[float] = []
        ys: list[float] = []
        for s in self._series:
            xs.extend(float(v) for v in (s.get("x") or []) if _finite(v))
            ys.extend(float(v) for v in (s.get("y") or []) if _finite(v))
        if xs and ys:
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            xpad = (x1 - x0) * 0.05 if x1 > x0 else max(1.0, abs(x0) * 0.1)
            ypad = (y1 - y0) * 0.06 if y1 > y0 else max(1.0, abs(y0) * 0.1)
            self._full_x = list(_safe_range(x0 - xpad, x1 + xpad))
            self._full_y = list(_safe_range(y0 - ypad, y1 + ypad))
        else:
            self._full_x = [0.0, 1.0]
            self._full_y = [0.0, 1.0]
        if reset_view:
            self._view_x = list(self._full_x)
            self._view_y = list(self._y_locked) if self._y_locked is not None else list(self._full_y)
        self.update()

    def set_draw_style(self, style: str) -> None:
        self._draw_style = "line" if style == "line" else "scatter"
        self.update()

    def set_reference_lines(self, lines: list[ReferenceLine]) -> None:
        self._ref_lines = list(lines or [])
        self.update()

    def series_data(self) -> list[dict]:
        return list(self._series)

    def update_series_color(self, key: str, color: str) -> bool:
        """实时同步 X-Y 视图中匹配信号的曲线颜色（零重解码）。"""
        updated = False
        for item in self._series:
            if str(item.get("key") or "") == key:
                item["color"] = str(color)
                updated = True
        if updated:
            self.update()
        return updated

    def reset_readout_hover(self) -> None:
        self._last_sample_time = None
        self._hover_pos = None

    def set_y_override(self, lo: float | None, hi: float | None) -> None:
        if lo is None or hi is None:
            self._y_locked = None
            self._view_y = list(self._full_y)
            self.update()
            return
        lo_f, hi_f = float(lo), float(hi)
        if not (_finite(lo_f) and _finite(hi_f)) or hi_f <= lo_f:
            return
        self._y_locked = (lo_f, hi_f)
        self._view_y = [lo_f, hi_f]
        self.update()

    def y_override(self) -> tuple[float, float] | None:
        return self._y_locked

    def y_range(self) -> tuple[float, float]:
        if self._y_locked is not None:
            return (float(self._y_locked[0]), float(self._y_locked[1]))
        return (float(self._view_y[0]), float(self._view_y[1]))

    def fit_all(self) -> None:
        self._y_locked = None
        self._view_x = list(self._full_x)
        self._view_y = list(self._full_y)
        self.update()

    def fit_x(self) -> None:
        self._view_x = list(self._full_x)
        self.update()

    def fit_y(self) -> None:
        self._y_locked = None
        self._view_y = list(self._full_y)
        self.update()

    def _plot_area(self) -> QRectF:
        left = 74.0
        top = 34.0
        right = max(left + 20.0, self.width() - 22.0)
        bottom = max(top + 20.0, self.height() - 48.0)
        return QRectF(left, top, right - left, bottom - top)

    def hit_xy_at(self, pos: QPointF | None) -> tuple[float | None, float | None]:
        if pos is None:
            return None, None
        rect = self._plot_area()
        if rect.width() <= 2 or rect.height() <= 2 or not rect.contains(pos):
            return None, None
        fx = (pos.x() - rect.left()) / rect.width()
        fy = (rect.bottom() - pos.y()) / rect.height()
        xv = self._view_x[0] + fx * (self._view_x[1] - self._view_x[0])
        yv = self._view_y[0] + fy * (self._view_y[1] - self._view_y[0])
        return xv, yv

    def paintEvent(self, _event) -> None:  # noqa: N802
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.fillRect(self.rect(), QColor(pal.plot_bg))

        rect = self._plot_area()
        if not self._series or all(not (s.get("x") or []) for s in self._series):
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(self.rect().adjusted(24, 24, -24, -24),
                             int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                             self._empty_msg)
            painter.end()
            return

        painter.fillRect(rect, QColor(pal.plot_lane_even))
        x0, x1 = _safe_range(self._view_x[0], self._view_x[1])
        y0, y1 = _safe_range(self._view_y[0], self._view_y[1])
        xspan = max(1e-12, x1 - x0)
        yspan = max(1e-12, y1 - y0)

        def _px(xv: float) -> float:
            return rect.left() + (xv - x0) / xspan * rect.width()

        def _py(yv: float) -> float:
            return rect.bottom() - (yv - y0) / yspan * rect.height()

        # 网格与刻度
        tick_font = _scaled_font(self.font(), -1.8)
        painter.setFont(tick_font)
        grid_pen = QPen(QColor(pal.plot_grid), 1.0, Qt.PenStyle.DotLine)
        axis_text = QColor(pal.plot_axis_text)

        xticks, xdec = _nice_ticks(x0, x1, max(3, int(rect.width() // 110)))
        for xv in xticks:
            px = _px(xv)
            if rect.left() - 1 <= px <= rect.right() + 1:
                painter.setPen(grid_pen)
                painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
                painter.setPen(axis_text)
                painter.drawText(QRectF(px - 42.0, rect.bottom() + 4.0, 84.0, 16.0),
                                 int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                                 _fmt_num(xv, xdec))

        yticks, ydec = _nice_ticks(y0, y1, max(3, int(rect.height() // 70)))
        for yv in yticks:
            py = _py(yv)
            if rect.top() - 1 <= py <= rect.bottom() + 1:
                painter.setPen(grid_pen)
                painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
                painter.setPen(axis_text)
                painter.drawText(QRectF(4.0, py - 8.0, rect.left() - 10.0, 16.0),
                                 int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                                 _fmt_num(yv, ydec))

        # X 轴底部名称 + 单位
        title_font = _scaled_font(self.font(), -1.2, weight=QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(pal.text_secondary))
        x_title = f"X: {self._x_label}{f' [{self._x_unit}]' if self._x_unit else ''}"
        painter.drawText(QRectF(rect.left(), rect.bottom() + 22.0, rect.width(), 20.0),
                         int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), x_title)

        # 顶部摘要胶囊（Y 信号清单 + 点数 + 对齐模式）
        total_pts = sum(len(s.get("x") or []) for s in self._series)
        raw_pts = sum(int(s.get("raw_count") or len(s.get("x") or [])) for s in self._series)
        hdr_text = (
            f"X-Y 视图 · {'轨迹连线' if self._draw_style == 'line' else '散点'} · "
            f"{'线性插值' if self._align_mode == 'linear' else 'ZOH'} · "
            f"显示 {total_pts:,} / 原始 {raw_pts:,} 点"
        )
        if self._y_unit:
            hdr_text += f" · Y [{self._y_unit}]"
        painter.setFont(_scaled_font(self.font(), -1.8))
        painter.setPen(QColor(pal.text_muted))
        painter.drawText(QRectF(rect.left(), 6.0, rect.width(), 22.0),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), hdr_text)

        # 绘制各 Y 曲线（散点或轨迹）
        painter.save()
        painter.setClipRect(rect)
        for s in self._series:
            xs = s.get("x") or []
            ys = s.get("y") or []
            n = min(len(xs), len(ys))
            if n == 0:
                continue
            col = QColor(str(s.get("color") or pal.accent))
            lw = max(1.0, float(s.get("width", 1.6) or 1.6))
            if self._draw_style == "line" and n >= 2:
                pen = QPen(col, lw)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                path = QPainterPath()
                path.moveTo(_px(xs[0]), _py(ys[0]))
                for i in range(1, n):
                    path.lineTo(_px(xs[i]), _py(ys[i]))
                painter.drawPath(path)
                # 起止点标记：绿点起点、红点终点
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(pal.success))
                painter.drawEllipse(QPointF(_px(xs[0]), _py(ys[0])), 3.6, 3.6)
                painter.setBrush(QColor(pal.error))
                painter.drawEllipse(QPointF(_px(xs[-1]), _py(ys[-1])), 3.6, 3.6)
            else:
                dot_c = QColor(col)
                dot_c.setAlpha(210 if n < 2000 else 165)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(dot_c)
                rad = 2.4 if n < 1500 else (1.9 if n < 5000 else 1.5)
                for i in range(n):
                    px = _px(xs[i])
                    py = _py(ys[i])
                    if rect.left() - 3 <= px <= rect.right() + 3 and rect.top() - 3 <= py <= rect.bottom() + 3:
                        painter.drawEllipse(QPointF(px, py), rad, rad)

        # 绘制平行参考线（同时支持水平 Y 阈值与垂直 X 阈值）
        tag_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        tag_fm = QFontMetrics(tag_font)
        vis_y_keys = {str(s.get("key") or "") for s in self._series}
        for line in self._ref_lines:
            if not line.visible:
                continue
            col = QColor(line.color) if QColor(line.color).isValid() else QColor(pal.error)
            pen = QPen(col, max(0.8, float(line.width)))
            pen.setStyle(_qt_pen_style(line.pen_style))
            bg = QColor(255, 255, 255, 232) if is_light else QColor(22, 26, 33, 224)
            if line.axis == "x":
                if x0 <= line.value <= x1:
                    px = _px(line.value)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
                    txt = f"{line.label} · {_fmt_num(line.value, 6)}" if line.label else _fmt_num(line.value, 6)
                    tw = tag_fm.horizontalAdvance(txt) + 10.0
                    pill = QRectF(min(rect.right() - tw - 4.0, px + 4.0), rect.top() + 6.0, tw, 17.0)
                    painter.setPen(QPen(col, 1.0))
                    painter.setBrush(bg)
                    painter.drawRoundedRect(pill, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(col)
                    painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), txt)
            else:
                if line.target_key and line.target_key not in vis_y_keys:
                    continue
                if y0 <= line.value <= y1:
                    py = _py(line.value)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
                    txt = f"{line.label} · {_fmt_num(line.value, 6)}" if line.label else _fmt_num(line.value, 6)
                    tw = tag_fm.horizontalAdvance(txt) + 10.0
                    pill = QRectF(rect.right() - tw - 6.0, max(rect.top() + 4.0, py - 19.0), tw, 17.0)
                    painter.setPen(QPen(col, 1.0))
                    painter.setBrush(bg)
                    painter.drawRoundedRect(pill, 4.0, 4.0)
                    painter.setFont(tag_font)
                    painter.setPen(col)
                    painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), txt)

        # 悬停十字准星与坐标 HUD
        if self._hover_pos is not None and rect.contains(self._hover_pos) and self._select_anchor is None:
            hx, hy = self._hover_pos.x(), self._hover_pos.y()
            cpen = QPen(QColor(pal.plot_crosshair), 1.0, Qt.PenStyle.DashLine)
            painter.setPen(cpen)
            painter.drawLine(QPointF(hx, rect.top()), QPointF(hx, rect.bottom()))
            painter.drawLine(QPointF(rect.left(), hy), QPointF(rect.right(), hy))
            xv, yv = self.hit_xy_at(self._hover_pos)
            if xv is not None and yv is not None:
                hud = f"X={_fmt_num(xv, 5)}  Y={_fmt_num(yv, 5)}"
                hw = tag_fm.horizontalAdvance(hud) + 14.0
                hr = QRectF(min(rect.right() - hw - 6.0, hx + 10.0),
                            max(rect.top() + 6.0, hy - 26.0), hw, 20.0)
                painter.setPen(QPen(QColor(pal.border_hover), 1.0))
                painter.setBrush(QColor(pal.surface))
                painter.drawRoundedRect(hr, 4.0, 4.0)
                painter.setFont(tag_font)
                painter.setPen(QColor(pal.text_primary))
                painter.drawText(hr, int(Qt.AlignmentFlag.AlignCenter), hud)

        # 框选放大选框
        if self._select_anchor is not None and self._select_pos is not None:
            sel = QRectF(self._select_anchor, self._select_pos).normalized()
            fill = QColor(pal.accent)
            fill.setAlpha(36)
            painter.setPen(QPen(QColor(pal.accent), 1.2))
            painter.setBrush(fill)
            painter.drawRect(sel)

        painter.restore()
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.end()

    def _zoom_at_factor(self, pos: QPointF, factor: float) -> bool:
        rect = self._plot_area()
        y_band = QRectF(0.0, rect.top(), rect.left(), rect.height())
        if y_band.contains(pos):
            fy = max(0.0, min(1.0, (rect.bottom() - pos.y()) / max(1.0, rect.height())))
            cy = self._view_y[0] + fy * (self._view_y[1] - self._view_y[0])
            ny_span = max(1e-12, (self._view_y[1] - self._view_y[0]) * factor)
            lo = cy - fy * ny_span
            hi = cy + (1.0 - fy) * ny_span
            self._view_y = [lo, hi]
            self._y_override = (lo, hi)
            self.update()
            return True
        if not rect.contains(pos):
            return False
        fx = max(0.0, min(1.0, (pos.x() - rect.left()) / max(1.0, rect.width())))
        fy = max(0.0, min(1.0, (rect.bottom() - pos.y()) / max(1.0, rect.height())))
        cx = self._view_x[0] + fx * (self._view_x[1] - self._view_x[0])
        cy = self._view_y[0] + fy * (self._view_y[1] - self._view_y[0])
        nx_span = max(1e-12, (self._view_x[1] - self._view_x[0]) * factor)
        ny_span = max(1e-12, (self._view_y[1] - self._view_y[0]) * factor)
        self._view_x = [cx - fx * nx_span, cx + (1.0 - fx) * nx_span]
        self._view_y = [cy - fy * ny_span, cy + (1.0 - fy) * ny_span]
        self.update()
        return True

    def event(self, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.NativeGesture:
            if getattr(ev, "gestureType", None) and ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                val = max(-0.8, min(2.0, float(ev.value())))
                factor = math.exp(-val * 1.5)
                if self._zoom_at_factor(ev.position(), factor):
                    ev.accept()
                    return True
        return super().event(ev)

    def wheelEvent(self, event) -> None:  # noqa: N802
        rect = self._plot_area()
        pos = event.position()
        mods = event.modifiers()
        if is_trackpad_wheel_event(event) and not (
            mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
        ):
            pdelta = event.pixelDelta()
            dx = pdelta.x() if not pdelta.isNull() else event.angleDelta().x()
            dy = pdelta.y() if not pdelta.isNull() else event.angleDelta().y()
            if (dx != 0 or dy != 0) and rect.width() > 1 and rect.height() > 1:
                xspan = self._view_x[1] - self._view_x[0]
                yspan = self._view_y[1] - self._view_y[0]
                sx = -dx / rect.width() * xspan
                sy = dy / rect.height() * yspan
                self._view_x = [self._view_x[0] + sx, self._view_x[1] + sx]
                self._view_y = [self._view_y[0] + sy, self._view_y[1] + sy]
                self.update()
                event.accept()
            return
        dy = wheel_zoom_delta(event)
        if dy == 0:
            return
        steps = max(0.15, min(2.0, abs(float(dy)) / 120.0))
        factor = (0.82 ** steps) if dy > 0 else (1.22 ** steps)
        if self._zoom_at_factor(pos, factor):
            event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            self._select_anchor = pos
            self._select_pos = pos
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            event.accept()
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._drag_anchor = pos
            self._drag_orig_x = list(self._view_x)
            self._drag_orig_y = list(self._view_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._select_anchor is not None:
            self._select_pos = pos
            self.update()
            return
        if self._drag_anchor is not None:
            rect = self._plot_area()
            dx = pos.x() - self._drag_anchor.x()
            dy = pos.y() - self._drag_anchor.y()
            xspan = self._drag_orig_x[1] - self._drag_orig_x[0]
            yspan = self._drag_orig_y[1] - self._drag_orig_y[0]
            sx = -dx / max(1.0, rect.width()) * xspan
            sy = dy / max(1.0, rect.height()) * yspan
            self._view_x = [self._drag_orig_x[0] + sx, self._drag_orig_x[1] + sx]
            self._view_y = [self._drag_orig_y[0] + sy, self._drag_orig_y[1] + sy]
            self.update()
            return
        self._hover_pos = pos
        x, y = self.hit_xy_at(pos)
        if x is not None and y is not None:
            rect = self._plot_area()
            t = self._time_lookup.nearest(x, y, (self._view_x[1] - self._view_x[0]) / rect.width(),
                                          (self._view_y[1] - self._view_y[0]) / rect.height())
            if t is not None and t != self._last_sample_time:
                self._last_sample_time = t
                self.sample_hovered.emit(t)
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._select_anchor is not None and event.button() == Qt.MouseButton.RightButton:
            anchor = self._select_anchor
            pos = self._select_pos or anchor
            self._select_anchor = None
            self._select_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if abs(pos.x() - anchor.x()) < 4.0 and abs(pos.y() - anchor.y()) < 4.0:
                self._last_context_pos = QPointF(pos)
                self.update()
                self.context_menu_requested.emit(event.globalPosition().toPoint())
                event.accept()
                return
            rect = self._plot_area()
            sel = QRectF(anchor, pos).normalized().intersected(rect)
            if sel.width() >= 6.0 and sel.height() >= 6.0:
                x0, y1 = self.hit_xy_at(sel.topLeft())
                x1, y0 = self.hit_xy_at(sel.bottomRight())
                if x0 is not None and x1 is not None and y0 is not None and y1 is not None:
                    self._view_x = list(_safe_range(min(x0, x1), max(x0, x1)))
                    self._view_y = list(_safe_range(min(y0, y1), max(y0, y1)))
            self.update()
            event.accept()
            return
        if self._drag_anchor is not None and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            anchor = self._drag_anchor
            pos = event.position()
            self._drag_anchor = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if (
                event.button() == Qt.MouseButton.LeftButton
                and abs(pos.x() - anchor.x()) < 4.0
                and abs(pos.y() - anchor.y()) < 4.0
            ):
                rect = self._plot_area()
                if QRectF(0.0, rect.top(), rect.left(), rect.height()).contains(pos):
                    self.y_axis_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            rect = self._plot_area()
            if QRectF(0.0, rect.top(), rect.left(), rect.height()).contains(pos):
                self.fit_y()
            else:
                self.fit_all()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_pos = None
        self.update()
        super().leaveEvent(event)
