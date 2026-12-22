#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画布外围导航与悬浮条组件（``gui/plot_minimap.py``）。

包含：
* :class:`PlotScrollArea` — 车道滚动容器（通过鸭子类型 ``wheel_at`` 协议与画布解耦）
* :class:`MinimapScrubber` — 顶部 28px 概览缩略条与时间窗拖曳手柄
* :class:`SignalChipStrip` — 信号胶囊快速切换条
* :class:`CursorFloatStrip` — 顶部紧凑 A/B 游标读数悬浮条
* :class:`ViewStylePopover` — 视图/参考线轻量弹出浮层
"""

from __future__ import annotations

import math

from html import escape

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
    import platform_polish  # type: ignore
    import theme_tokens  # type: ignore
    from plot_enum import float_cursor_values  # type: ignore
    from plot_format import (  # type: ignore
        MIN_SPAN_RATIO,
        _finite,
        _format_delta_time,
        _remap_theme_color,
        _safe_range,
        format_tick_time,
        is_trackpad_wheel_event,
        wheel_zoom_delta,
    )
except ImportError:
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore
    from gui import platform_polish  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_enum import float_cursor_values  # type: ignore
    from gui.plot_format import (  # type: ignore
        MIN_SPAN_RATIO,
        _finite,
        _format_delta_time,
        _remap_theme_color,
        _safe_range,
        format_tick_time,
        is_trackpad_wheel_event,
        wheel_zoom_delta,
    )


class PlotScrollArea(QScrollArea):
    """滚轮默认交给画布做缩放；按住 Alt 滚轮或纵向滚动条可上下滚动多车道。"""

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt 命名
        super().scrollContentsBy(dx, dy)
        canvas = self.widget()
        if dy and canvas is not None and getattr(canvas, "mode", None) in ("lanes", "unit_lanes"):
            canvas.viewport_scrolled()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        canvas = self.widget()
        if canvas is not None and hasattr(canvas, "viewport_scrolled"):
            canvas.viewport_scrolled()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        canvas = self.widget()
        if canvas is not None and hasattr(canvas, "wheel_at"):
            mods = event.modifiers()
            if mods & Qt.KeyboardModifier.AltModifier:
                super().wheelEvent(event)
                return
            if is_trackpad_wheel_event(event) and not (
                mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
            ):
                # macOS 触控板双指上下滑默认交给 QScrollArea 纵向滚动多泳道
                super().wheelEvent(event)
                return
            # 竖向滚动条可能把画布推上去：滚轮坐标是 viewport 坐标，必须换算。
            position = canvas.mapFrom(self.viewport(), event.position().toPoint())
            dy = wheel_zoom_delta(event)
            canvas.wheel_at(QPointF(position), dy)
            event.accept()
            return
        super().wheelEvent(event)


class MinimapScrubber(QWidget):
    """28px 高度的时间概览缩略条：淡色波形轮廓 + 视口选框平移/两端缩放/双击复位。"""

    window_requested = Signal(float, float, bool)
    fit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("minimapScrubber")
        self.setFixedHeight(28)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._full: list[float] = [0.0, 1.0]
        self._view: list[float] = [0.0, 1.0]
        self._overview: list[dict] = []
        self._drag_mode: str | None = None  # "move" | "left" | "right"
        self._drag_anchor_x: float = 0.0
        self._drag_start_view: list[float] = [0.0, 1.0]

    def set_range(self, full_t0: float, full_t1: float,
                  view_t0: float, view_t1: float) -> None:
        try:
            f0, f1 = float(full_t0), float(full_t1)
            v0, v1 = float(view_t0), float(view_t1)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(f0) and math.isfinite(f1) and f1 > f0):
            f0, f1 = 0.0, 1.0
        if not (math.isfinite(v0) and math.isfinite(v1) and v1 > v0):
            v0, v1 = f0, f1
        self._full = [f0, f1]
        self._view = [max(f0, min(f1, v0)), max(f0, min(f1, v1))]
        self.update()

    def set_overview(self, series_list: list[dict]) -> None:
        self._overview = list(series_list[:3]) if series_list else []
        self.update()

    def clear_overview(self) -> None:
        self._overview.clear()
        self.update()

    def apply_theme(self) -> None:
        for item in self._overview:
            if item.get("color"):
                item["color"] = _remap_theme_color(str(item["color"]))
        self.update()

    def _track_rect(self) -> QRectF:
        return QRectF(8.0, 3.0, max(16.0, self.width() - 16.0), max(8.0, self.height() - 6.0))

    def _selection_x_bounds(self, track: QRectF) -> tuple[float, float]:
        full_span = max(1e-12, self._full[1] - self._full[0])
        f0 = max(0.0, min(1.0, (self._view[0] - self._full[0]) / full_span))
        f1 = max(0.0, min(1.0, (self._view[1] - self._full[0]) / full_span))
        x0 = track.left() + f0 * track.width()
        x1 = track.left() + f1 * track.width()
        min_w = 12.0
        if x1 - x0 < min_w:
            mid = (x0 + x1) * 0.5
            x0 = max(track.left(), min(track.right() - min_w, mid - min_w * 0.5))
            x1 = min(track.right(), x0 + min_w)
        return x0, x1

    def _hit_mode(self, x: float) -> str:
        track = self._track_rect()
        x0, x1 = self._selection_x_bounds(track)
        handle_tol = 6.0
        if x1 - x0 <= 16.0:
            if x0 - 2.0 <= x <= x1 + 2.0:
                return "move"
            return "jump"
        if abs(x - x0) <= handle_tol:
            return "left"
        if abs(x - x1) <= handle_tol:
            return "right"
        if x0 < x < x1:
            return "move"
        return "jump"

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        del event
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        painter.fillRect(self.rect(), QColor(pal.surface_header))
        painter.setPen(QPen(QColor(pal.border), 1.0))
        painter.drawLine(QPointF(0.0, self.height() - 0.5),
                         QPointF(self.width(), self.height() - 0.5))

        track = self._track_rect()
        if track.width() <= 8:
            painter.end()
            return

        # 底层淡色概览波形（最多前 3 条）
        full_t0, full_t1 = self._full
        full_span = max(1e-12, full_t1 - full_t0)
        painter.save()
        painter.setClipRect(track)
        for item in self._overview:
            times = item.get("times") or []
            means = item.get("means") or []
            mins = item.get("mins") or []
            maxs = item.get("maxs") or []
            if not times:
                continue
            lo, hi = _safe_range(item.get("lo", 0.0), item.get("hi", 1.0))
            span_y = hi - lo
            col = QColor(str(item.get("color") or pal.accent))
            col.setAlpha(92 if is_light else 110)
            pen = QPen(col, 1.0)
            pen.setCosmetic(True)
            painter.setPen(pen)
            path = QPainterPath()
            started = False
            n = len(times)
            step = max(1, n // max(60, int(track.width())))
            for idx in range(0, n, step):
                val = means[idx] if idx < len(means) and _finite(means[idx]) else None
                if val is None:
                    vlo = mins[idx] if idx < len(mins) and _finite(mins[idx]) else None
                    vhi = maxs[idx] if idx < len(maxs) and _finite(maxs[idx]) else None
                    if vlo is not None and vhi is not None:
                        val = (float(vlo) + float(vhi)) * 0.5
                    elif vlo is not None:
                        val = float(vlo)
                    elif vhi is not None:
                        val = float(vhi)
                if val is None or not _finite(val):
                    continue
                px = track.left() + (float(times[idx]) - full_t0) / full_span * track.width()
                py = track.bottom() - (float(val) - lo) / span_y * track.height()
                py = max(track.top() + 1.0, min(track.bottom() - 1.0, py))
                if not started:
                    path.moveTo(px, py)
                    started = True
                else:
                    path.lineTo(px, py)
            if started:
                painter.drawPath(path)
        painter.restore()

        # 选框与两侧淡暗遮罩
        x0, x1 = self._selection_x_bounds(track)
        scrim = QColor(15, 23, 42, 22) if is_light else QColor(0, 0, 0, 86)
        if x0 > track.left():
            painter.fillRect(QRectF(track.left(), track.top(), x0 - track.left(), track.height()), scrim)
        if x1 < track.right():
            painter.fillRect(QRectF(x1, track.top(), track.right() - x1, track.height()), scrim)

        sel_rect = QRectF(x0, track.top(), max(2.0, x1 - x0), track.height())
        accent = QColor(pal.accent)
        sel_fill = QColor(accent)
        sel_fill.setAlpha(28 if is_light else 40)
        painter.setPen(QPen(accent, 1.2))
        painter.setBrush(sel_fill)
        painter.drawRoundedRect(sel_rect, 3.0, 3.0)

        # 左右拉伸把手
        handle_h = min(12.0, max(6.0, track.height() - 6.0))
        handle_y = track.center().y() - handle_h * 0.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(x0 - 1.5, handle_y, 3.5, handle_h), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(x1 - 2.0, handle_y, 3.5, handle_h), 1.5, 1.5)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        track = self._track_rect()
        if track.width() <= 4:
            return
        x = float(event.position().x())
        mode = self._hit_mode(x)
        full_span = max(1e-12, self._full[1] - self._full[0])
        if mode == "jump":
            frac = max(0.0, min(1.0, (x - track.left()) / track.width()))
            center = self._full[0] + frac * full_span
            span = self._view[1] - self._view[0]
            new_t0 = max(self._full[0], min(self._full[1] - span, center - span * 0.5))
            new_t1 = min(self._full[1], new_t0 + span)
            self._view = [new_t0, new_t1]
            self._drag_mode = "move"
            self._drag_anchor_x = x
            self._drag_start_view = [new_t0, new_t1]
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            self.window_requested.emit(new_t0, new_t1, True)
            event.accept()
            return
        self._drag_mode = mode
        self._drag_anchor_x = x
        self._drag_start_view = [self._view[0], self._view[1]]
        if mode == "move":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        track = self._track_rect()
        if track.width() <= 4:
            return
        x = float(event.position().x())
        if self._drag_mode is None:
            mode = self._hit_mode(x)
            if mode in ("left", "right"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif mode == "move":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        full_t0, full_t1 = self._full
        full_span = max(1e-12, full_t1 - full_t0)
        min_span = min(1e-4, full_span * MIN_SPAN_RATIO)
        dt = (x - self._drag_anchor_x) / track.width() * full_span
        s0, s1 = self._drag_start_view
        if self._drag_mode == "move":
            span = s1 - s0
            n0 = max(full_t0, min(full_t1 - span, s0 + dt))
            n1 = min(full_t1, n0 + span)
        elif self._drag_mode == "left":
            n1 = s1
            n0 = max(full_t0, min(n1 - min_span, s0 + dt))
        else:
            n0 = s0
            n1 = min(full_t1, max(n0 + min_span, s1 + dt))
        self._view = [n0, n1]
        self.update()
        self.window_requested.emit(n0, n1, True)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._drag_mode = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.window_requested.emit(self._view[0], self._view[1], False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.fit_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class SignalChipStrip(QFrame):
    """全模式位于画布顶部的可折叠紧凑信号标签条（点击 ··· 打开综合信号菜单）。"""

    signal_selected = Signal(str)
    color_requested = Signal(str)
    style_requested = Signal(str, QPoint)
    menu_requested = Signal(str, QPoint)
    visibility_toggled = Signal(str, bool)
    add_signal_requested = Signal()
    add_computed_requested = Signal()
    collapsed_changed = Signal(bool)

    EXPANDED_H = 42
    COLLAPSED_H = 26

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("signalChipStrip")
        self.setFixedHeight(self.EXPANDED_H)
        self._items: list[dict] = []
        self._selected_key: str | None = None
        self._val_labels: dict[str, QLabel] = {}
        self._chip_frames: dict[str, QFrame] = {}
        self._collapsed: bool = False
        self._dirty_rebuild: bool = False
        self._last_rebuild_sig: tuple | None = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 0, 10, 0)
        outer.setSpacing(6)

        self.btn_collapse = QToolButton(self)
        self.btn_collapse.setObjectName("signalChipCollapseBtn")
        self.btn_collapse.setIcon(ui_icons.icon("chevron-up", size=13))
        self.btn_collapse.setIconSize(QSize(13, 13))
        self.btn_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_collapse.setFixedSize(22, 22)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setToolTip(i18n.tr("收起信号标签栏"))
        self.btn_collapse.clicked.connect(lambda: self.set_collapsed(not self._collapsed, emit=True))
        outer.addWidget(self.btn_collapse, 0, Qt.AlignmentFlag.AlignVCenter)

        self._lbl_collapsed_summary = QLabel("", self)
        self._lbl_collapsed_summary.setObjectName("signalChipSummary")
        self._lbl_collapsed_summary.setVisible(False)
        outer.addWidget(self._lbl_collapsed_summary, 1, Qt.AlignmentFlag.AlignVCenter)

        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._host = QWidget(self._scroll)
        self._host.setStyleSheet("background: transparent;")
        self._row = QHBoxLayout(self._host)
        self._row.setContentsMargins(0, 6, 0, 6)
        self._row.setSpacing(6)
        self._row.addStretch(1)
        self._scroll.setWidget(self._host)
        outer.addWidget(self._scroll, 1)

        self.btn_add_sig = QToolButton(self)
        self.btn_add_sig.setObjectName("signalChipAddBtn")
        self.btn_add_sig.setText("+ 信号")
        self.btn_add_sig.setFixedHeight(26)
        self.btn_add_sig.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_sig.clicked.connect(self.add_signal_requested.emit)
        outer.addWidget(self.btn_add_sig, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_add_calc = QToolButton(self)
        self.btn_add_calc.setObjectName("signalChipAddBtn")
        self.btn_add_calc.setText("ƒ 公式")
        self.btn_add_calc.setFixedHeight(26)
        self.btn_add_calc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_calc.clicked.connect(self.add_computed_requested.emit)
        outer.addWidget(self.btn_add_calc, 0, Qt.AlignmentFlag.AlignVCenter)

    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def _update_collapsed_summary(self) -> None:
        total = len(self._items)
        vis = sum(1 for it in self._items if bool(it.get("visible", True)))
        base = i18n.tr("信号标签")
        if total == vis:
            self._lbl_collapsed_summary.setText(f"{base} ({total})")
        else:
            self._lbl_collapsed_summary.setText(f"{base} ({vis}/{total})")

    def set_collapsed(self, collapsed: bool, *, emit: bool = False) -> None:
        flag = bool(collapsed)
        if flag == self._collapsed:
            return
        self._collapsed = flag
        self._scroll.setVisible(not flag)
        self.btn_add_sig.setVisible(not flag)
        self.btn_add_calc.setVisible(not flag)
        self._lbl_collapsed_summary.setVisible(flag)
        if not flag and self._dirty_rebuild:
            self._dirty_rebuild = False
            self._rebuild()
        self._update_collapsed_summary()
        self.setFixedHeight(self.COLLAPSED_H if flag else self.EXPANDED_H)
        self.btn_collapse.setIcon(ui_icons.icon("chevron-down" if flag else "chevron-up", size=13))
        self.btn_collapse.setToolTip(
            i18n.tr("展开信号标签栏") if flag else i18n.tr("收起信号标签栏")
        )
        if emit:
            self.collapsed_changed.emit(flag)

    def set_items(self, items: list[dict], *, selected_key: str | None = None) -> None:
        self._items = list(items or [])
        self._selected_key = selected_key
        self._update_collapsed_summary()
        pal = theme_tokens.current()
        sig = (
            pal.mode,
            self._selected_key,
            tuple(
                (
                    str(it.get("key") or ""),
                    str(it.get("name") or ""),
                    str(it.get("color") or ""),
                    bool(it.get("visible", True)),
                    str(it.get("value") or ""),
                )
                for it in self._items
            ),
        )
        if sig == self._last_rebuild_sig and not self._dirty_rebuild:
            return
        self._last_rebuild_sig = sig
        if self._collapsed:
            self._dirty_rebuild = True
            return
        self._dirty_rebuild = False
        self._rebuild()

    def set_selected_key(self, key: str | None) -> None:
        self._selected_key = key
        for k, card in self._chip_frames.items():
            card.setProperty("selected", k == key)
            card.style().unpolish(card)
            card.style().polish(card)

    def update_readouts(self, values: dict[str, str]) -> None:
        for k, lbl in self._val_labels.items():
            txt = values.get(k, "")
            lbl.setText(txt)
            lbl.setVisible(bool(txt))

    def _rebuild(self) -> None:
        self._val_labels.clear()
        self._chip_frames.clear()
        self._host.setUpdatesEnabled(False)
        try:
            while self._row.count() > 0:
                it = self._row.takeAt(0)
                w = it.widget() if it is not None else None
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            pal = theme_tokens.current()
            for item in self._items:
                key = str(item.get("key") or "")
                name = str(item.get("name") or key)
                color = str(item.get("color") or pal.accent)
                vis = bool(item.get("visible", True))
                val_txt = str(item.get("value") or "")
                card = QFrame(self._host)
                card.setObjectName("signalChipCard")
                card.setFixedHeight(28)
                card.setProperty("selected", key == self._selected_key)
                card.setProperty("hiddenSig", not vis)
                cl = QHBoxLayout(card)
                cl.setContentsMargins(0, 0, 5, 0)
                cl.setSpacing(6)

                bar = QToolButton(card)
                bar.setObjectName("signalChipColorBtn")
                bar.setFixedSize(8, 26)
                bar.setCursor(Qt.CursorShape.PointingHandCursor)
                bar.setToolTip(i18n.tr("修改曲线颜色"))
                bar.setStyleSheet(
                    f"QToolButton {{ background: {color}; border: none; "
                    f"border-top-left-radius: 6px; border-bottom-left-radius: 6px; }}"
                )
                bar.clicked.connect(lambda _c=False, k=key: self.color_requested.emit(k))
                cl.addWidget(bar, 0)

                btn_name = QToolButton(card)
                btn_name.setObjectName("signalChipNameBtn")
                btn_name.setProperty("hiddenSig", not vis)
                btn_name.setText(f"ƒ {name}" if key.startswith("calc/") else name)
                btn_name.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_name.clicked.connect(lambda _c=False, k=key: self.signal_selected.emit(k))
                cl.addWidget(btn_name, 0)

                lbl_val = QLabel(val_txt, card)
                lbl_val.setObjectName("signalChipValLbl")
                lbl_val.setTextFormat(Qt.TextFormat.PlainText)
                lbl_val.setVisible(bool(val_txt))
                cl.addWidget(lbl_val, 0)
                self._val_labels[key] = lbl_val

                btn_eye = QToolButton(card)
                btn_eye.setObjectName("signalChipIconBtn")
                btn_eye.setIcon(ui_icons.icon("eye" if vis else "eye-off", size=13))
                btn_eye.setIconSize(QSize(13, 13))
                btn_eye.setFixedSize(20, 20)
                btn_eye.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_eye.clicked.connect(lambda _c=False, k=key, nv=(not vis): self.visibility_toggled.emit(k, nv))
                cl.addWidget(btn_eye, 0)

                btn_more = QToolButton(card)
                btn_more.setObjectName("signalChipMoreBtn")
                btn_more.setIcon(ui_icons.icon("more", size=13))
                btn_more.setIconSize(QSize(13, 13))
                btn_more.setFixedSize(20, 20)
                btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_more.setToolTip(i18n.tr("更多信号设置"))
                btn_more.clicked.connect(
                    lambda _c=False, k=key, v=vis, b=btn_more: self._open_chip_menu(
                        k, v, b.mapToGlobal(QPoint(b.width() // 2, b.height() + 4))
                    )
                )
                cl.addWidget(btn_more, 0)

                card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                card.customContextMenuRequested.connect(
                    lambda pos, k=key, v=vis, c=card: self._on_chip_context_menu(k, v, c, pos)
                )
                self._chip_frames[key] = card
                self._row.addWidget(card, 0)
            self._row.addStretch(1)
        finally:
            self._host.setUpdatesEnabled(True)

    def _open_chip_menu(self, key: str, visible: bool, gpos: QPoint) -> None:
        if self.receivers("2menu_requested(QString,QPoint)") > 0:
            self.menu_requested.emit(key, gpos)
            return
        menu = QMenu(self)
        act_color = menu.addAction(ui_icons.icon("sliders-h", size=14), i18n.tr("修改曲线颜色") + "…")
        act_vis = menu.addAction(
            ui_icons.icon("eye-off" if visible else "eye", size=14),
            i18n.tr("在画布中隐藏") if visible else i18n.tr("在画布中显示"),
        )
        act_style = menu.addAction(ui_icons.icon("gear", size=14), i18n.tr("曲线样式设置") + "…")
        try:
            chosen = menu.exec(gpos)
        finally:
            menu.setParent(None)
            menu.deleteLater()
        if chosen is act_color:
            self.color_requested.emit(key)
        elif chosen is act_vis:
            self.visibility_toggled.emit(key, not visible)
        elif chosen is act_style:
            self.style_requested.emit(key, gpos)

    def _on_chip_context_menu(self, key: str, visible: bool, card: QFrame, pos: QPoint) -> None:
        self._open_chip_menu(key, visible, card.mapToGlobal(pos))

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-down" if self._collapsed else "chevron-up", size=13, color=pal.text_secondary)
        )
        self.btn_collapse.setToolTip(i18n.tr("收起信号标签栏"))
        i18n.set_text(self.btn_add_sig, "+ 信号")
        i18n.set_text(self.btn_add_calc, "ƒ 公式")
        self._lbl_collapsed_summary.setStyleSheet(
            f"QLabel#signalChipSummary {{ color: {pal.text_secondary}; font-size: 11.5px; font-weight: 500; background: transparent; }}"
        )
        self._host.setStyleSheet(
            f"QToolButton#signalChipNameBtn {{ background: transparent; border: none; padding: 0px 2px; "
            f"font-size: 12px; font-weight: 600; color: {pal.text_primary}; }}"
            f"QToolButton#signalChipNameBtn[hiddenSig=\"true\"] {{ color: {pal.text_muted}; }}"
            f"QLabel#signalChipValLbl {{ background: transparent; color: {pal.text_secondary}; "
            f"font-size: 11px; font-family: 'SF Mono', Menlo, Consolas, monospace; }}"
            f"QToolButton#signalChipIconBtn, QToolButton#signalChipMoreBtn {{ background: transparent; border: none; }}"
        )
        self._update_collapsed_summary()
        self._last_rebuild_sig = None
        if self._collapsed:
            self._dirty_rebuild = True
        else:
            self._dirty_rebuild = False
            self._rebuild()


class CursorFloatStrip(QFrame):
    """画布顶部居中的轻浮游标读数条（仅在单游尺 C 或 A/B 双游标开启时显身）。"""

    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cursorFloatStrip")
        self.setFixedHeight(28)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 8, 0)
        row.setSpacing(10)

        self.lbl_summary = QLabel("", self)
        self.lbl_summary.setTextFormat(Qt.TextFormat.RichText)
        row.addWidget(self.lbl_summary, 0)

        self.btn_clear = QToolButton(self)
        self.btn_clear.setObjectName("plotIconBtn")
        self.btn_clear.setFixedSize(20, 20)
        self.btn_clear.setIconSize(QSize(12, 12))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setToolTip("清除游标 (Esc)")
        self.btn_clear.clicked.connect(self.clear_requested.emit)
        row.addWidget(self.btn_clear, 0)
        self.setVisible(False)
        self.apply_theme()

    def update_payload(self, payload: dict, *, selected_key: str | None = None) -> bool:
        """Return whether the displayed content or visibility needs repositioning."""
        pal = theme_tokens.current()
        a_col = pal.accent if pal.mode == theme_tokens.DARK_MODE else "#245B7A"
        b_col = pal.warning if pal.mode == theme_tokens.DARK_MODE else "#C24D2C"
        muted = pal.text_muted
        fmt = str(payload.get("time_format") or "relative_s")
        t_min_str = str(payload.get("t_min_str") or "") or None
        raw_min = float(payload.get("raw_min") or 0.0)
        cross_day = bool(payload.get("cross_day", False))

        def _fmt_t(val) -> str:
            if val is None or not _finite(val):
                return ""
            return format_tick_time(
                float(val), fmt, t_min_str, decimals=3, raw_min=raw_min, include_date=cross_day,
            )

        ca = _fmt_t(payload.get("cursor_a"))
        cb = _fmt_t(payload.get("cursor_b"))
        cc = _fmt_t(payload.get("cursor_c"))
        dt_val = payload.get("dt")
        freq_val = payload.get("freq_hz")
        ab_on = bool(payload.get("ab_enabled"))
        c_on = bool(payload.get("single_enabled"))
        parts: list[str] = []
        if ab_on and (ca or cb):
            if ca:
                parts.append(f"<span style='color:{a_col};font-weight:700'>A</span> {ca}")
            if cb:
                parts.append(f"<span style='color:{b_col};font-weight:700'>B</span> {cb}")
            if dt_val is not None and _finite(dt_val):
                parts.append(f"<span style='color:{muted}'>Δt</span> <b>{_format_delta_time(float(dt_val))}</b>")
            if freq_val is not None and _finite(freq_val):
                fv = float(freq_val)
                f_str = f"{fv:.3f} Hz" if fv < 100.0 else f"{fv:.1f} Hz"
                parts.append(f"<span style='color:{muted}'>f</span> {f_str}")
        elif c_on and cc:
            parts.append(f"<span style='color:{a_col};font-weight:700'>C</span> {cc}")
        value, tooltip = float_cursor_values(payload, selected_key)
        if tooltip != self.lbl_summary.toolTip():
            self.lbl_summary.setToolTip(tooltip)
        if value:
            parts.append(escape(value))
        summary = "&nbsp;&nbsp;&nbsp;".join(parts)
        text_changed = summary != self.lbl_summary.text()
        visibility_changed = bool(parts) == self.isHidden()
        if text_changed:
            self.lbl_summary.setText(summary)
        if visibility_changed:
            self.setVisible(bool(parts))
        return text_changed or visibility_changed

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.btn_clear.setIcon(ui_icons.icon("x", size=12, color=pal.text_muted))


class ViewStylePopover(QFrame):
    """点击悬浮条「视图 / 参考线」时弹出的轻量上下文浮层（动态承载 AxisViewPanel，零状态重复）。"""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("viewStylePopover")
        self.setMinimumSize(268, 240)
        self.setMaximumSize(920, 900)
        self._user_resized = False
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)
        self._hosted: QWidget | None = None
        self._resize_ctrl = platform_polish.FramelessResizeController(
            self, on_resized=self._on_user_resized
        )
        self.resize(332, 420)

    def _on_user_resized(self) -> None:
        self._user_resized = True

    def host_widget(self, w: QWidget) -> None:
        if self._hosted is w and w.parentWidget() is self:
            return
        self._hosted = w
        w.setParent(self)
        w.setVisible(True)
        self._lay.addWidget(w, 1)

    def show_above(self, anchor_global: QPoint) -> None:
        if self._user_resized:
            w = max(self.minimumWidth(), self.width())
            h = max(self.minimumHeight(), self.height())
        else:
            self.adjustSize()
            w = max(332, self.width())
            h = min(560, max(360, self.sizeHint().height()))
        self.resize(w, h)
        screen = QApplication.screenAt(anchor_global) or QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen is not None else QRect(0, 0, 1440, 900)
        x = max(geo.left() + 8, min(anchor_global.x() - self.width() // 2, geo.right() - self.width() - 8))
        y = max(geo.top() + 8, anchor_global.y() - self.height() - 8)
        self.move(x, y)
        self.show()
        self.raise_()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.closed.emit()
