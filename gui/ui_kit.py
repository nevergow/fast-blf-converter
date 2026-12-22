#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零外部依赖的 PySide6 精密 UI 组件与动效套件。

所有组件实时从 :mod:`gui.theme_tokens` 读取颜色与动效令牌，并提供
``apply_theme()`` 以便深浅主题热切换，同时全程遵循 ``reduce_motion``。

包含组件：
* :class:`ModeSwitch` — 双态/多态胶囊切换开关（预览 / 转换）
* :class:`ProgressButton` — 原地变形进度主按钮（双层裁剪文字，无布局跳动）
* :class:`MagicMoveOverlay` — 共享元素 FLIP 过渡遮罩
* :class:`ThemeWipeOverlay` — 圆形扩散主题切换遮罩
* :class:`SlideDrawer` — Excel 风格右侧滑出抽屉容器
* :class:`ToastBanner` — 右下角轻量浮动通知条
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import icons as app_icons  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import icons as app_icons  # type: ignore
    from gui import theme_tokens  # type: ignore


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else float(value))


# ---------------------------------------------------------------------------
# 1. ModeSwitch
# ---------------------------------------------------------------------------
class ModeSwitch(QWidget):
    """紧凑型胶囊切换控件（默认 ``预览`` / ``转换``，支持平滑滑块与键盘操作）。"""

    mode_changed = Signal(str)

    def __init__(
        self,
        items: list[tuple[str, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, str]] = (
            list(items) if items else [("preview", "预览"), ("convert", "转换")]
        )
        self._index: int = 0
        self._thumb_pos: float = 0.0
        self._hover_index: int = -1

        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("工作区模式切换")

    def sizeHint(self) -> QSize:  # noqa: N802
        n = max(1, len(self._items))
        fm = self.fontMetrics()
        max_lbl = max((fm.horizontalAdvance(str(lbl)) for _k, lbl in self._items), default=32)
        seg_w = max(54, max_lbl + 22)
        return QSize(max(108, seg_w * n + 8), 28)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def current_key(self) -> str:
        return self._items[self._index][0]

    def set_current_key(
        self,
        key: str,
        *,
        animate: bool = True,
        emit: bool = False,
    ) -> None:
        for idx, (item_key, _) in enumerate(self._items):
            if item_key == key:
                self._select_index(idx, animate=animate, emit=emit)
                return

    def apply_theme(self) -> None:
        self.update()

    def _select_index(self, idx: int, *, animate: bool, emit: bool) -> None:
        if idx < 0 or idx >= len(self._items):
            return
        changed = idx != self._index
        self._index = idx
        dur = theme_tokens.effective_duration(180) if animate else 0
        self._anim.stop()
        if dur <= 0:
            self._thumb_pos = float(idx)
            self.update()
        else:
            self._anim.setStartValue(float(self._thumb_pos))
            self._anim.setEndValue(float(idx))
            self._anim.setDuration(dur)
            self._anim.start()
        if changed and emit:
            self.mode_changed.emit(self._items[self._index][0])

    def _on_anim_value(self, value) -> None:
        self._thumb_pos = float(value)
        self.update()

    def _segment_at(self, x: float) -> int:
        n = len(self._items)
        if n <= 1 or self.width() <= 0:
            return 0
        seg_w = self.width() / float(n)
        return min(n - 1, max(0, int(x / seg_w)))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        idx = self._segment_at(event.position().x())
        if idx != self._hover_index:
            self._hover_index = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        if self._hover_index != -1:
            self._hover_index = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            n = len(self._items)
            if n == 2:
                target = 1 - self._index
            else:
                target = self._segment_at(event.position().x())
            self._select_index(target, animate=True, emit=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self.isEnabled():
            super().keyPressEvent(event)
            return
        key = event.key()
        n = len(self._items)
        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._select_index((self._index + 1) % n, animate=True, emit=True)
            event.accept()
            return
        if key == Qt.Key.Key_Left:
            self._select_index(max(0, self._index - 1), animate=True, emit=True)
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            self._select_index(min(n - 1, self._index + 1), animate=True, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 8.0
        is_dark = pal.mode == theme_tokens.DARK_MODE

        # 轨道底色与描边
        track_fill = QColor("#131312" if is_dark else "#E7E4DC")
        track_border = QColor(pal.accent if self.hasFocus() else pal.border)
        painter.setPen(QPen(track_border, 1.2 if self.hasFocus() else 1.0))
        painter.setBrush(track_fill)
        painter.drawRoundedRect(rect, radius, radius)

        n = max(1, len(self._items))
        pad = 2.5
        inner_w = max(0.0, rect.width() - pad * 2.0)
        seg_w = inner_w / float(n)
        thumb_h = max(0.0, rect.height() - pad * 2.0)
        thumb_x = rect.left() + pad + self._thumb_pos * seg_w
        thumb_rect = QRectF(thumb_x, rect.top() + pad, seg_w, thumb_h)
        thumb_r = 6.0

        # 滑块微阴影
        shadow_color = QColor(0, 0, 0, 64) if is_dark else QColor(28, 27, 25, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_color)
        painter.drawRoundedRect(thumb_rect.translated(0.0, 0.8), thumb_r, thumb_r)

        # 滑块主体
        thumb_fill = QColor("#2A2926" if is_dark else pal.surface)
        thumb_border = QColor(pal.border_hover if is_dark else pal.border)
        painter.setPen(QPen(thumb_border, 0.9))
        painter.setBrush(thumb_fill)
        painter.drawRoundedRect(thumb_rect, thumb_r, thumb_r)

        # 文字标签
        base_font = QFont(self.font())
        if base_font.pixelSize() <= 0 and base_font.pointSizeF() > 0:
            base_font.setPointSizeF(min(base_font.pointSizeF(), 12.0))
        else:
            base_font.setPixelSize(12)

        for idx, (_, label) in enumerate(self._items):
            seg_rect = QRectF(
                rect.left() + pad + idx * seg_w,
                rect.top(),
                seg_w,
                rect.height(),
            )
            active = idx == self._index
            hovered = idx == self._hover_index and not active
            f = QFont(base_font)
            f.setWeight(QFont.Weight.DemiBold if active else QFont.Weight.Medium)
            painter.setFont(f)
            if not self.isEnabled():
                text_color = QColor(pal.icon_disabled)
            elif active or hovered:
                text_color = QColor(pal.text_primary)
            else:
                text_color = QColor(pal.text_secondary)
            painter.setPen(text_color)
            painter.drawText(seg_rect, Qt.AlignmentFlag.AlignCenter, label)

        painter.end()


# ---------------------------------------------------------------------------
# 2. ProgressButton
# ---------------------------------------------------------------------------
class ProgressButton(QPushButton):
    """原地变形主按钮：支持 ``idle`` / ``running``（双层裁剪进度条）/ ``done`` 三态。"""

    def __init__(self, text: str = "开始转换", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._state: str = "idle"
        self._idle_text: str = text
        self._display_text: str = text
        self._progress: float = 0.0
        self._display_progress: float = 0.0
        self._hovered: bool = False
        self._running_hint_w: int = 0
        self._saved_idle_tooltip: str | None = None

        self._prog_anim = QVariantAnimation(self)
        self._prog_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._prog_anim.valueChanged.connect(self._on_progress_anim)

        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._on_auto_reset)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumWidth(136)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def _effective_font(self) -> QFont:
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        if font.pixelSize() <= 0 and font.pointSizeF() <= 0:
            font.setPixelSize(13)
        return font

    def _desired_width(self) -> int:
        fm = QFontMetrics(self._effective_font())
        text_w = int(fm.horizontalAdvance(self._display_text or ""))
        if self._state == "running":
            # 左右各留 14px 余量，并按 16px 阶梯向上取整，防止数字跳动导致按钮频繁抖动
            raw = text_w + 28
            stepped = ((raw + 15) // 16) * 16
            self._running_hint_w = max(self._running_hint_w, stepped)
            return max(self.minimumWidth(), self._running_hint_w)
        # idle / done 含左侧 14px 图标 + 6px 间距 + 左右留白
        icon_extra = 20 if self._display_text else 14
        return max(self.minimumWidth(), text_w + icon_extra + 24)

    def sizeHint(self) -> QSize:  # noqa: N802
        h = self.height() if self.height() > 0 else 32
        return QSize(self._desired_width(), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        h = self.height() if self.height() > 0 else 32
        return QSize(max(92, self.minimumWidth()), h)

    def state(self) -> str:
        return self._state

    def progress(self) -> float:
        return self._progress

    def set_idle(self, text: str = "开始转换") -> None:
        self._reset_timer.stop()
        self._prog_anim.stop()
        self._state = "idle"
        self._idle_text = text
        self._display_text = text
        self._progress = 0.0
        self._display_progress = 0.0
        self._running_hint_w = 0
        if self._saved_idle_tooltip is not None:
            self.setToolTip(self._saved_idle_tooltip)
            self._saved_idle_tooltip = None
        self.setText(text)
        self.updateGeometry()
        self.update()

    def set_progress(self, fraction: float, text: str = "") -> None:
        self._reset_timer.stop()
        frac = _clamp01(fraction)
        was_running = self._state == "running"
        if not was_running:
            self._running_hint_w = 0
            if self._saved_idle_tooltip is None:
                self._saved_idle_tooltip = self.toolTip()
        self._state = "running"
        self._progress = frac
        self._display_text = text if text else f"转换中 {int(round(frac * 100))}%"
        prev_w = self._running_hint_w
        self.setText(self._display_text)
        self.setToolTip(self._display_text)
        if not was_running or self._desired_width() != prev_w:
            self.updateGeometry()

        dur = theme_tokens.effective_duration(theme_tokens.MOTION.instant_ms)
        self._prog_anim.stop()
        if not was_running or dur <= 0 or frac < self._display_progress:
            self._display_progress = frac
            self.update()
        else:
            self._prog_anim.setStartValue(float(self._display_progress))
            self._prog_anim.setEndValue(float(frac))
            self._prog_anim.setDuration(dur)
            self._prog_anim.start()

    def set_done(self, text: str = "打开输出目录", auto_reset_ms: int = 0) -> None:
        self._reset_timer.stop()
        self._prog_anim.stop()
        self._state = "done"
        self._progress = 1.0
        self._display_progress = 1.0
        self._display_text = text
        self._running_hint_w = 0
        self.setText(text)
        self.updateGeometry()
        self.update()
        if auto_reset_ms > 0:
            self._reset_timer.start(int(auto_reset_ms))

    def apply_theme(self) -> None:
        self.update()

    def _on_progress_anim(self, value) -> None:
        self._display_progress = _clamp01(float(value))
        self.update()

    def _on_auto_reset(self) -> None:
        if self._state == "done":
            self.set_idle(self._idle_text)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 6.0
        enabled = self.isEnabled()
        pressed = self.isDown() and enabled
        hovered = self._hovered and enabled
        y_nudge = 1.0 if pressed else 0.0

        font = self._effective_font()
        painter.setFont(font)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(r, radius, radius)

        if self._state == "running":
            # 浅底 + 边框
            painter.setPen(QPen(QColor(pal.accent_soft_border), 1.0))
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawPath(clip_path)

            fill_w = r.width() * _clamp01(self._display_progress)
            fill_color = QColor(
                pal.accent_pressed if pressed else (pal.accent_hover if hovered else pal.accent)
            )

            # 左侧已填充进度条
            painter.save()
            painter.setClipPath(clip_path)
            if fill_w > 0.0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill_color)
                painter.drawRect(QRectF(r.left(), r.top(), fill_w, r.height()))

            text_rect = r.adjusted(8.0, y_nudge, -8.0, y_nudge)
            fm = QFontMetrics(font)
            draw_text = fm.elidedText(
                self._display_text,
                Qt.TextElideMode.ElideRight,
                max(20, int(text_rect.width())),
            )

            # 未填充区文字（accent_soft_text）
            if fill_w < r.width():
                painter.save()
                painter.setClipRect(
                    QRectF(r.left() + fill_w, r.top(), r.width() - fill_w, r.height()),
                    Qt.ClipOperation.IntersectClip,
                )
                painter.setPen(QColor(pal.accent_soft_text))
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, draw_text)
                painter.restore()

            # 已填充区文字（纯白）
            if fill_w > 0.0:
                painter.save()
                painter.setClipRect(
                    QRectF(r.left(), r.top(), fill_w, r.height()),
                    Qt.ClipOperation.IntersectClip,
                )
                painter.setPen(QColor(pal.icon_on_primary))
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, draw_text)
                painter.restore()

            painter.restore()

        elif self._state == "done":
            base = QColor(pal.success)
            if not enabled:
                bg = QColor(pal.hover)
                fg = pal.icon_disabled
                border = QColor(pal.border)
            else:
                bg = base.darker(112) if pressed else (base.lighter(108) if hovered else base)
                fg = pal.icon_on_primary
                border = bg
            painter.setPen(QPen(border, 1.0))
            painter.setBrush(bg)
            painter.drawPath(clip_path)
            self._paint_icon_and_text(painter, r.translated(0.0, y_nudge), "check", fg)

        else:  # "idle"
            is_dark = pal.mode == theme_tokens.DARK_MODE
            if not enabled:
                bg = QColor(pal.hover)
                fg = pal.icon_disabled
                border = QColor(pal.border)
            else:
                if is_dark:
                    base_hex = "#D6D3CB" if pressed else ("#F5F3EE" if hovered else "#ECEAE4")
                    fg = "#181816"
                else:
                    base_hex = "#11100F" if pressed else ("#32302C" if hovered else "#1C1B19")
                    fg = "#FCFBF9"
                bg = QColor(base_hex)
                border = bg
            painter.setPen(QPen(border, 1.0))
            painter.setBrush(bg)
            painter.drawPath(clip_path)
            self._paint_icon_and_text(painter, r.translated(0.0, y_nudge), "play", fg)

        if self.hasFocus() and enabled:
            painter.setPen(QPen(QColor(pal.accent_soft_border), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), radius - 1.0, radius - 1.0)

        painter.end()

    def _paint_icon_and_text(
        self,
        painter: QPainter,
        rect: QRectF,
        icon_name: str,
        color_hex: str,
    ) -> None:
        icon_sz = 14
        gap = 6.0
        fm = QFontMetrics(painter.font())
        text_w = float(fm.horizontalAdvance(self._display_text))
        total_w = icon_sz + (gap + text_w if self._display_text else 0.0)
        start_x = rect.left() + (rect.width() - total_w) * 0.5
        icon_y = rect.top() + (rect.height() - icon_sz) * 0.5

        pm = app_icons.pixmap(icon_name, size=icon_sz, color=color_hex)
        painter.drawPixmap(QPointF(start_x, icon_y), pm)

        if self._display_text:
            painter.setPen(QColor(color_hex))
            text_rect = QRectF(
                start_x + icon_sz + gap,
                rect.top(),
                max(0.0, rect.right() - (start_x + icon_sz + gap)),
                rect.height(),
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._display_text,
            )


# ---------------------------------------------------------------------------
# 3. MagicMoveOverlay
# ---------------------------------------------------------------------------
class MagicMoveOverlay(QWidget):
    """共享元素 FLIP 过渡遮罩（旧背景淡出 + 新背景淡入 + 共享信号树面板平滑位移缩放）。"""

    def __init__(
        self,
        host: QWidget,
        before_bg: QPixmap | None = None,
        after_bg: QPixmap | None = None,
        shared_from: QRect | None = None,
        shared_to: QRect | None = None,
        shared_from_pix: QPixmap | None = None,
        shared_to_pix: QPixmap | None = None,
        duration_ms: int | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(host)
        self._host: QWidget = host
        self._before_bg: QPixmap = before_bg if before_bg is not None else QPixmap()
        self._after_bg: QPixmap = after_bg if after_bg is not None else QPixmap()
        self._shared_from: QRect = QRect(shared_from) if shared_from is not None else QRect()
        self._shared_to: QRect = QRect(shared_to) if shared_to is not None else QRect()
        self._shared_from_pix: QPixmap = (
            shared_from_pix if shared_from_pix is not None else QPixmap()
        )
        self._shared_to_pix: QPixmap = (
            shared_to_pix if shared_to_pix is not None else QPixmap()
        )
        self._duration_ms: int = (
            theme_tokens.MOTION.magic_move_ms if duration_ms is None else int(duration_ms)
        )
        self._on_finished: Callable[[], None] | None = on_finished

        self._t: float = 0.0
        self._anim: QVariantAnimation | None = None
        self._finished: bool = False
        self._filter_installed: bool = False

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def start(
        self,
        *,
        before_bg: QPixmap | None = None,
        after_bg: QPixmap | None = None,
        shared_from: QRect | None = None,
        shared_to: QRect | None = None,
        shared_from_pix: QPixmap | None = None,
        shared_to_pix: QPixmap | None = None,
        duration_ms: int | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        if before_bg is not None:
            self._before_bg = before_bg
        if after_bg is not None:
            self._after_bg = after_bg
        if shared_from is not None:
            self._shared_from = QRect(shared_from)
        if shared_to is not None:
            self._shared_to = QRect(shared_to)
        if shared_from_pix is not None:
            self._shared_from_pix = shared_from_pix
        if shared_to_pix is not None:
            self._shared_to_pix = shared_to_pix
        if duration_ms is not None:
            self._duration_ms = int(duration_ms)
        if on_finished is not None:
            self._on_finished = on_finished

        if self._finished:
            return

        dur = theme_tokens.effective_duration(self._duration_ms)
        if dur <= 0:
            self._finish()
            return

        self.setGeometry(self._host.rect())
        if not self._filter_installed:
            self._host.installEventFilter(self)
            self._filter_installed = True

        self._t = 0.0
        self.show()
        self.raise_()

        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(dur)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_tick)
        anim.finished.connect(self._finish)
        self._anim = anim
        anim.start()

    def cancel(self) -> None:
        self._finish()

    def apply_theme(self) -> None:
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._host and event.type() == QEvent.Type.Resize:
            self.cancel()
        return super().eventFilter(watched, event)

    def _on_tick(self, value) -> None:
        self._t = _clamp01(float(value))
        self.update()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if self._anim is not None:
            self._anim.stop()
            self._anim = None
        if self._filter_installed and self._host is not None:
            try:
                self._host.removeEventFilter(self)
            except RuntimeError:
                pass
            self._filter_installed = False
        self.hide()
        self.deleteLater()
        cb = self._on_finished
        self._on_finished = None
        if cb is not None:
            cb()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        target_rect = QRectF(self.rect())
        painter.fillRect(target_rect, QColor(pal.canvas))

        t = self._t
        old_alpha = _clamp01(1.0 - (t / 0.55))
        new_alpha = _clamp01((t - 0.25) / 0.75)

        if old_alpha > 0.0 and not self._before_bg.isNull():
            painter.save()
            painter.setOpacity(old_alpha)
            painter.drawPixmap(target_rect, self._before_bg, QRectF(self._before_bg.rect()))
            painter.restore()

        if new_alpha > 0.0 and not self._after_bg.isNull():
            painter.save()
            painter.setOpacity(new_alpha)
            painter.drawPixmap(target_rect, self._after_bg, QRectF(self._after_bg.rect()))
            painter.restore()

        if not self._shared_from.isNull() and not self._shared_to.isNull():
            x = self._shared_from.x() + (self._shared_to.x() - self._shared_from.x()) * t
            y = self._shared_from.y() + (self._shared_to.y() - self._shared_from.y()) * t
            w = self._shared_from.width() + (self._shared_to.width() - self._shared_from.width()) * t
            h = self._shared_from.height() + (self._shared_to.height() - self._shared_from.height()) * t
            cur = QRectF(x, y, max(1.0, w), max(1.0, h))
            card_radius = 4.0

            # 飞行中段轻微浮起阴影，起止归零
            lift = math.sin(math.pi * t)
            if lift > 0.01:
                is_dark = pal.mode == theme_tokens.DARK_MODE
                alpha = int((68 if is_dark else 26) * lift)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(
                    cur.adjusted(-2.0 * lift, -1.0 * lift, 2.0 * lift, 4.0 * lift),
                    card_radius + 2.0,
                    card_radius + 2.0,
                )

            card_path = QPainterPath()
            card_path.addRoundedRect(cur, card_radius, card_radius)

            painter.save()
            painter.setClipPath(card_path)
            painter.fillRect(cur, QColor(pal.surface))

            # 1:1 逻辑像素绘制（保留 HiDPI 锐度，不拉伸文字），在共享卡片内平滑交叉淡化
            if not self._shared_from_pix.isNull() and (1.0 - t) > 0.0:
                painter.save()
                painter.setOpacity(1.0 - t)
                painter.drawPixmap(QPointF(cur.left(), cur.top()), self._shared_from_pix)
                painter.restore()

            if not self._shared_to_pix.isNull() and t > 0.0:
                painter.save()
                painter.setOpacity(t)
                painter.drawPixmap(QPointF(cur.left(), cur.top()), self._shared_to_pix)
                painter.restore()

            painter.restore()

            painter.setPen(QPen(QColor(pal.border), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(card_path)

        painter.end()


# ---------------------------------------------------------------------------
# 4. ThemeWipeOverlay
# ---------------------------------------------------------------------------
class ThemeWipeOverlay(QWidget):
    """主题切换圆形扩散遮罩（OddEven 圆形镂空自点击原点向外展开）。"""

    def __init__(
        self,
        window: QWidget,
        old_pixmap: QPixmap | None = None,
        origin: QPoint | None = None,
        duration_ms: int | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(window)
        self._window: QWidget = window
        self._old_pixmap: QPixmap = old_pixmap if old_pixmap is not None else QPixmap()
        self._origin: QPoint = (
            QPoint(origin) if origin is not None else window.rect().center()
        )
        self._duration_ms: int = (
            theme_tokens.MOTION.slow_ms if duration_ms is None else int(duration_ms)
        )
        self._on_finished: Callable[[], None] | None = on_finished

        self._radius: float = 0.0
        self._max_radius: float = 0.0
        self._anim: QVariantAnimation | None = None
        self._finished: bool = False
        self._filter_installed: bool = False

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()

    @staticmethod
    def capture(window: QWidget) -> QPixmap:
        """在应用新主题前抓取窗口快照。"""
        return window.grab()

    def start(
        self,
        *,
        old_pixmap: QPixmap | None = None,
        origin: QPoint | None = None,
        duration_ms: int | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        if old_pixmap is not None:
            self._old_pixmap = old_pixmap
        if origin is not None:
            self._origin = QPoint(origin)
        if duration_ms is not None:
            self._duration_ms = int(duration_ms)
        if on_finished is not None:
            self._on_finished = on_finished

        if self._finished:
            return

        dur = theme_tokens.effective_duration(self._duration_ms)
        if dur <= 0 or self._old_pixmap.isNull():
            self._finish()
            return

        self.setGeometry(self._window.rect())
        if not self._filter_installed:
            self._window.installEventFilter(self)
            self._filter_installed = True

        w = float(self.width())
        h = float(self.height())
        ox = float(self._origin.x())
        oy = float(self._origin.y())
        self._max_radius = (
            max(
                math.hypot(ox, oy),
                math.hypot(w - ox, oy),
                math.hypot(ox, h - oy),
                math.hypot(w - ox, h - oy),
            )
            + 2.0
        )
        self._radius = 0.0
        self.show()
        self.raise_()

        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(self._max_radius)
        anim.setDuration(dur)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.valueChanged.connect(self._on_tick)
        anim.finished.connect(self._finish)
        self._anim = anim
        anim.start()

    def cancel(self) -> None:
        self._finish()

    def apply_theme(self) -> None:
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._window and event.type() == QEvent.Type.Resize:
            self.cancel()
        return super().eventFilter(watched, event)

    def _on_tick(self, value) -> None:
        self._radius = max(0.0, float(value))
        self.update()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if self._anim is not None:
            self._anim.stop()
            self._anim = None
        if self._filter_installed and self._window is not None:
            try:
                self._window.removeEventFilter(self)
            except RuntimeError:
                pass
            self._filter_installed = False
        self.hide()
        self.deleteLater()
        cb = self._on_finished
        self._on_finished = None
        if cb is not None:
            cb()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        if self._old_pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        clip.setFillRule(Qt.FillRule.OddEvenFill)
        clip.addRect(QRectF(self.rect()))
        if self._radius > 0.0:
            clip.addEllipse(QPointF(self._origin), self._radius, self._radius)
        painter.setClipPath(clip)
        painter.drawPixmap(QRectF(self.rect()), self._old_pixmap, QRectF(self._old_pixmap.rect()))
        painter.end()


# ---------------------------------------------------------------------------
# 5. SlideDrawer
# ---------------------------------------------------------------------------
class SlideDrawer(QWidget):
    """右侧上下文滑出抽屉（支持单内容或命名多页堆叠、平滑宽动画与零残影收起）。"""

    close_requested = Signal()
    visibility_changed = Signal(bool)
    page_changed = Signal(str)
    width_changed = Signal(int)
    pinned_changed = Signal(bool)

    _DEFAULT_PAGE = "__content__"

    def __init__(
        self,
        target_width: int = 304,
        parent: QWidget | None = None,
        *,
        pinnable: bool = False,
    ) -> None:
        super().__init__(parent)
        self._target_width: int = max(160, int(target_width))
        self._open: bool = False
        self._pinnable: bool = bool(pinnable)
        self._pinned: bool = False
        self._active_page: str | None = None
        self._pages: dict[str, tuple[str, QWidget]] = {}

        self.setMinimumWidth(0)
        self.setMaximumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        # 内层容器保持固定目标宽度，外层仅通过 maximumWidth 裁剪，避免动画期间内容挤压重排
        self._inner = QWidget(self)
        self._inner.setObjectName("SlideDrawerInner")
        inner_layout = QVBoxLayout(self._inner)
        inner_layout.setContentsMargins(0, 0, 0, 0)
        inner_layout.setSpacing(0)

        # 顶栏（42px 高 + 底部边线 + 标题 + 关闭按钮）
        self._header = QWidget(self._inner)
        self._header.setObjectName("SlideDrawerHeader")
        self._header.setFixedHeight(42)
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(14, 0, 8, 0)
        header_layout.setSpacing(8)

        self._title_label = QLabel("", self._header)
        self._title_label.setObjectName("SlideDrawerTitle")
        header_layout.addWidget(self._title_label, 1)

        self._pin_btn = QToolButton(self._header)
        self._pin_btn.setObjectName("SlideDrawerPinBtn")
        self._pin_btn.setCheckable(True)
        self._pin_btn.setChecked(self._pinned)
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setIconSize(QSize(14, 14))
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.setToolTip("固定右侧栏（固定后点击外部不自动关闭）")
        self._pin_btn.toggled.connect(self._on_pin_toggled)
        self._pin_btn.setVisible(self._pinnable)
        header_layout.addWidget(self._pin_btn, 0)

        self._close_btn = QToolButton(self._header)
        self._close_btn.setObjectName("SlideDrawerCloseBtn")
        self._close_btn.setFixedSize(26, 26)
        self._close_btn.setIconSize(QSize(14, 14))
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setToolTip("关闭面板")
        self._close_btn.clicked.connect(self._on_close_clicked)
        header_layout.addWidget(self._close_btn, 0)

        inner_layout.addWidget(self._header, 0)

        self._stack = QStackedWidget(self._inner)
        self._stack.setObjectName("SlideDrawerStack")
        inner_layout.addWidget(self._stack, 1)

        self._anim = QPropertyAnimation(self, b"maximumWidth", self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_width_step)
        self._anim.finished.connect(self._on_anim_finished)

        self.apply_theme()
        self.hide()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._target_width, 400)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, 0)

    def target_width(self) -> int:
        return self._target_width

    def set_target_width(self, width: int) -> None:
        self._target_width = max(160, int(width))
        if self._open and not self.is_animating():
            self.setMaximumWidth(self._target_width)
            self.width_changed.emit(int(self.maximumWidth()))
        self._sync_inner_geometry()
        self.updateGeometry()

    def set_title(self, title: str) -> None:
        self._title_label.setText(title)

    def set_content(self, widget: QWidget, title: str = "") -> None:
        self.register_page(self._DEFAULT_PAGE, title or self._title_label.text(), widget)
        self._stack.setCurrentWidget(widget)
        self._active_page = self._DEFAULT_PAGE
        if title:
            self._title_label.setText(title)

    def register_page(self, name: str, title: str, widget: QWidget) -> None:
        old = self._pages.get(name)
        if old is not None:
            _, old_widget = old
            if old_widget is not widget:
                self._stack.removeWidget(old_widget)
        if self._stack.indexOf(widget) < 0:
            self._stack.addWidget(widget)
        self._pages[name] = (title, widget)
        if self._active_page == name:
            self._title_label.setText(title)
            self._stack.setCurrentWidget(widget)

    def open_page(self, name: str, *, animate: bool = True) -> None:
        entry = self._pages.get(name)
        if entry is None:
            return
        title, widget = entry
        prev_active = self.active_page()
        self._active_page = name
        self._title_label.setText(title)
        self._stack.setCurrentWidget(widget)
        self.open_drawer(animate=animate)
        if prev_active != name:
            self.page_changed.emit(name)

    def open_drawer(self, *, animate: bool = True) -> None:
        if getattr(self, "_applied_theme_mode", None) != theme_tokens.get_mode():
            self.apply_theme()
        if self._active_page is None and self._pages:
            first_name = next(iter(self._pages))
            title, widget = self._pages[first_name]
            self._active_page = first_name
            self._title_label.setText(title)
            self._stack.setCurrentWidget(widget)

        was_open = self._open
        self._anim.stop()
        start_w = self.width() if was_open else self.maximumWidth()
        self._open = True
        self.show()
        self._sync_inner_geometry()

        dur = (
            theme_tokens.effective_duration(theme_tokens.MOTION.base_ms)
            if animate
            else 0
        )
        if dur <= 0:
            self.setMaximumWidth(self._target_width)
            self._sync_inner_geometry()
            self.updateGeometry()
            self.width_changed.emit(int(self.maximumWidth()))
        else:
            self._anim.setStartValue(int(start_w))
            self._anim.setEndValue(self._target_width)
            self._anim.setDuration(dur)
            self._anim.start()
            self.width_changed.emit(int(self.maximumWidth()))

        if not was_open:
            self.visibility_changed.emit(True)

    def close_drawer(self, *, animate: bool = True) -> None:
        was_open = self._open
        self._open = False
        dur = (
            theme_tokens.effective_duration(theme_tokens.MOTION.base_ms)
            if animate
            else 0
        )
        self._anim.stop()
        if dur <= 0:
            self.setMaximumWidth(0)
            self.hide()
            self.updateGeometry()
            self.width_changed.emit(int(self.maximumWidth()))
        else:
            start_w = self.width() if self.isVisible() else self.maximumWidth()
            if start_w <= 0:
                self.setMaximumWidth(0)
                self.hide()
                self.updateGeometry()
                self.width_changed.emit(int(self.maximumWidth()))
            else:
                self._anim.setStartValue(int(start_w))
                self._anim.setEndValue(0)
                self._anim.setDuration(dur)
                self._anim.start()
                self.width_changed.emit(int(self.maximumWidth()))

        if was_open:
            self.visibility_changed.emit(False)

    def toggle_page(self, name: str, *, animate: bool = True) -> None:
        if self._open and self._active_page == name:
            self.close_drawer(animate=animate)
        else:
            self.open_page(name, animate=animate)

    def active_page(self) -> str | None:
        return self._active_page if self._open else None

    def is_open(self) -> bool:
        return self._open

    def is_animating(self) -> bool:
        return self._anim.state() == QAbstractAnimation.State.Running

    def set_pinnable(self, enabled: bool) -> None:
        self._pinnable = bool(enabled)
        self._pin_btn.setVisible(self._pinnable)

    def is_pinned(self) -> bool:
        return self._pinned

    def set_pinned(self, pinned: bool, *, emit: bool = True) -> None:
        target = bool(pinned)
        if target == self._pinned and self._pin_btn.isChecked() == target:
            return
        self._pinned = target
        self._pin_btn.blockSignals(True)
        try:
            self._pin_btn.setChecked(target)
        finally:
            self._pin_btn.blockSignals(False)
        self._refresh_pin_visual()
        if emit:
            self.pinned_changed.emit(self._pinned)

    def _refresh_pin_visual(self) -> None:
        pal = theme_tokens.current()
        self._pin_btn.setIcon(
            app_icons.icon(
                "pin-filled" if self._pinned else "pin",
                size=14,
                color=pal.accent_soft_text if self._pinned else None,
            )
        )
        self._pin_btn.setToolTip(
            "已固定右侧栏（点击取消固定）"
            if self._pinned
            else "固定右侧栏（固定后点击外部不自动关闭）"
        )

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = bool(checked)
        self._refresh_pin_visual()
        self.pinned_changed.emit(self._pinned)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._applied_theme_mode = pal.mode
        self._inner.setStyleSheet(
            f"#SlideDrawerInner {{"
            f"  background-color: {pal.surface};"
            f"  border-left: 1px solid {pal.border};"
            f"}}"
            f"#SlideDrawerHeader {{"
            f"  background-color: {pal.surface_header};"
            f"  border-bottom: 1px solid {pal.border};"
            f"}}"
            f"#SlideDrawerTitle {{"
            f"  color: {pal.text_primary};"
            f"  font-size: 13px;"
            f"  font-weight: 600;"
            f"  background: transparent;"
            f"}}"
            f"#SlideDrawerPinBtn {{"
            f"  background: transparent;"
            f"  border: 1px solid transparent;"
            f"  border-radius: 5px;"
            f"}}"
            f"#SlideDrawerPinBtn:hover {{"
            f"  background-color: {pal.hover};"
            f"}}"
            f"#SlideDrawerPinBtn:checked {{"
            f"  background-color: {pal.accent_soft_bg};"
            f"  border-color: {pal.accent_soft_border};"
            f"}}"
            f"#SlideDrawerCloseBtn {{"
            f"  background: transparent;"
            f"  border: none;"
            f"  border-radius: 5px;"
            f"}}"
            f"#SlideDrawerCloseBtn:hover {{"
            f"  background-color: {pal.hover};"
            f"}}"
            f"#SlideDrawerStack {{"
            f"  background-color: {pal.surface};"
            f"}}"
        )
        self._refresh_pin_visual()
        self._close_btn.setIcon(app_icons.icon("x", size=14))
        self.update()

    def _on_close_clicked(self) -> None:
        self.close_requested.emit()
        self.close_drawer()

    def _on_width_step(self, _value) -> None:
        self._sync_inner_geometry()
        self.updateGeometry()
        self.width_changed.emit(int(self.maximumWidth()))

    def _on_anim_finished(self) -> None:
        if not self._open:
            self.setMaximumWidth(0)
            self.hide()
            self.updateGeometry()
        else:
            self._sync_inner_geometry()
        self.width_changed.emit(int(self.maximumWidth()))

    def _sync_inner_geometry(self) -> None:
        w = max(self._target_width, self.width())
        self._inner.setGeometry(0, 0, w, self.height())

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        self._sync_inner_geometry()
        super().resizeEvent(event)


# ---------------------------------------------------------------------------
# 6. ToastBanner
# ---------------------------------------------------------------------------
class ToastBanner(QWidget):
    """右下角轻量浮动通知条（支持 info / warning / error / success 与可选操作按钮）。"""

    _MARGIN_RIGHT = 18
    _MARGIN_BOTTOM = 18
    _SLIDE_OFFSET = 10

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._host: QWidget = parent
        self._level: str = "info"
        self._on_action: Callable[[], None] | None = None
        self._closing: bool = False

        self.setObjectName("ToastBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 10, 10)
        layout.setSpacing(10)

        self._accent_bar = QWidget(self)
        self._accent_bar.setFixedSize(3, 18)
        layout.addWidget(self._accent_bar, 0, Qt.AlignmentFlag.AlignVCenter)

        self._msg_label = QLabel("", self)
        self._msg_label.setWordWrap(True)
        self._msg_label.setMaximumWidth(340)
        layout.addWidget(self._msg_label, 1)

        self._action_btn = QPushButton("", self)
        self._action_btn.setObjectName("ToastActionBtn")
        self._action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action_btn.setFlat(True)
        self._action_btn.clicked.connect(self._handle_action)
        self._action_btn.hide()
        layout.addWidget(self._action_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._close_btn = QToolButton(self)
        self._close_btn.setObjectName("ToastCloseBtn")
        self._close_btn.setFixedSize(22, 22)
        self._close_btn.setIconSize(QSize(12, 12))
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.clicked.connect(lambda: self.dismiss(animate=True))
        layout.addWidget(self._close_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._opacity_effect = QGraphicsOpacityEffect(self)
        self._opacity_effect.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity_effect)

        self._fade_anim = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)

        self._pos_anim = QPropertyAnimation(self, b"pos", self)
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(lambda: self.dismiss(animate=True))

        self._host.installEventFilter(self)
        self.apply_theme()
        self.hide()

    def show_message(
        self,
        text: str,
        *,
        level: str = "info",
        action_text: str = "",
        on_action: Callable[[], None] | None = None,
        duration_ms: int = 4500,
    ) -> None:
        normalized = str(level or "info").strip().lower()
        self._level = normalized if normalized in ("info", "warning", "error", "success") else "info"
        self._on_action = on_action
        self._closing = False

        self._dismiss_timer.stop()
        self._fade_anim.stop()
        self._pos_anim.stop()

        self._msg_label.setText(text)
        if action_text:
            self._action_btn.setText(action_text)
            self._action_btn.show()
        else:
            self._action_btn.hide()

        self.apply_theme()
        self.adjustSize()
        target_pos = self._anchored_pos()

        dur = theme_tokens.effective_duration(theme_tokens.MOTION.fast_ms)
        self.show()
        self.raise_()

        if dur <= 0:
            self.move(target_pos)
            self._opacity_effect.setOpacity(1.0)
        else:
            start_pos = QPoint(target_pos.x(), target_pos.y() + self._SLIDE_OFFSET)
            self.move(start_pos)
            self._opacity_effect.setOpacity(0.0)

            self._pos_anim.setStartValue(start_pos)
            self._pos_anim.setEndValue(target_pos)
            self._pos_anim.setDuration(dur)
            self._pos_anim.start()

            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.setDuration(dur)
            self._fade_anim.start()

        if duration_ms > 0:
            self._dismiss_timer.start(int(duration_ms))

    def dismiss(self, *, animate: bool = True) -> None:
        self._dismiss_timer.stop()
        if not self.isVisible():
            return
        dur = (
            theme_tokens.effective_duration(theme_tokens.MOTION.instant_ms)
            if animate
            else 0
        )
        self._fade_anim.stop()
        self._pos_anim.stop()
        if dur <= 0:
            self._closing = False
            self.hide()
            return
        self._closing = True
        self._fade_anim.setStartValue(float(self._opacity_effect.opacity()))
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setDuration(dur)
        self._fade_anim.start()

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        level_color = {
            "info": pal.accent,
            "success": pal.success,
            "warning": pal.warning,
            "error": pal.error,
        }.get(self._level, pal.accent)

        self._accent_bar.setStyleSheet(
            f"background-color: {level_color}; border-radius: 1.5px;"
        )
        self._msg_label.setStyleSheet(
            f"color: {pal.text_primary}; font-size: 12.5px; background: transparent;"
        )
        self._action_btn.setStyleSheet(
            f"#ToastActionBtn {{"
            f"  color: {pal.accent};"
            f"  font-size: 12.5px;"
            f"  font-weight: 600;"
            f"  padding: 2px 6px;"
            f"  border: none;"
            f"  border-radius: 4px;"
            f"  background: transparent;"
            f"}}"
            f"#ToastActionBtn:hover {{"
            f"  background-color: {pal.accent_soft_bg};"
            f"  color: {pal.accent_soft_text};"
            f"}}"
        )
        self._close_btn.setStyleSheet(
            f"#ToastCloseBtn {{"
            f"  background: transparent;"
            f"  border: none;"
            f"  border-radius: 4px;"
            f"}}"
            f"#ToastCloseBtn:hover {{"
            f"  background-color: {pal.hover};"
            f"}}"
        )
        self._close_btn.setIcon(app_icons.icon("x", size=12))
        self.update()

    def _anchored_pos(self) -> QPoint:
        pw = self._host.width()
        ph = self._host.height()
        x = max(self._MARGIN_RIGHT, pw - self.width() - self._MARGIN_RIGHT)
        y = max(self._MARGIN_BOTTOM, ph - self.height() - self._MARGIN_BOTTOM)
        return QPoint(x, y)

    def _handle_action(self) -> None:
        cb = self._on_action
        self._on_action = None
        self.dismiss(animate=True)
        if cb is not None:
            cb()

    def _on_fade_finished(self) -> None:
        if self._closing:
            self._closing = False
            self.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._host and event.type() == QEvent.Type.Resize and self.isVisible():
            self.move(self._anchored_pos())
        return super().eventFilter(watched, event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.5)
        radius = 8.0
        is_dark = pal.mode == theme_tokens.DARK_MODE

        # 轻微底影
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 90) if is_dark else QColor(15, 23, 42, 26))
        painter.drawRoundedRect(rect.translated(0.0, 1.2), radius, radius)

        # 卡片表面与边框
        painter.setPen(QPen(QColor(pal.border_hover), 1.0))
        painter.setBrush(QColor(pal.surface))
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


# ---------------------------------------------------------------------------
# 7. TimelineRangeSlider — CANalyzer 风格双滑块时间轴切片控件
# ---------------------------------------------------------------------------
class TimelineRangeSlider(QWidget):
    """CANalyzer 风格双滑块时间轴：支持左/右端拖拽缩放区间、中段拖拽平移、双击重置全段。

    坐标统一用相对起点的秒数 ``[0.0, duration_s]`` 表示，若已知录制墙钟起点 ``origin_epoch``
    且 ``absolute_mode=True``，刻度与选区端点自动以 ``HH:MM:SS.mmm`` 绝对墙钟格式呈现。
    """

    range_changed = Signal(float, float)  # (rel_start_s, rel_end_s)

    _PAD_X = 9.0
    _HANDLE_W = 10.0
    _TRACK_Y = 22.0
    _TRACK_H = 14.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("timelineRangeSlider")
        self.setFixedHeight(56)
        self.setMinimumWidth(180)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._duration: float = 0.0
        self._origin_epoch: float | None = None
        self._absolute_mode: bool = False
        self._sel_start: float = 0.0
        self._sel_end: float = 0.0
        self._drag_mode: str | None = None  # "left" | "right" | "move"
        self._drag_anchor_x: float = 0.0
        self._drag_init_range: tuple[float, float] = (0.0, 0.0)
        self._hover_part: str | None = None

    def duration(self) -> float:
        return self._duration

    def origin_epoch(self) -> float | None:
        return self._origin_epoch

    def has_bounds(self) -> bool:
        return self._duration > 1e-6

    def set_bounds(
        self,
        duration_s: float,
        *,
        origin_epoch: float | None = None,
        reset_selection: bool = False,
    ) -> None:
        dur = max(0.0, float(duration_s)) if math.isfinite(duration_s) else 0.0
        old_dur = self._duration
        self._duration = dur
        self._origin_epoch = (
            float(origin_epoch)
            if (origin_epoch is not None and math.isfinite(origin_epoch) and origin_epoch > 946_684_800.0)
            else None
        )
        if dur <= 1e-6:
            self._sel_start = 0.0
            self._sel_end = 0.0
        elif reset_selection or old_dur <= 1e-6 or self._sel_end <= 1e-6 or self._sel_end > dur:
            self._sel_start = max(0.0, min(self._sel_start, dur))
            self._sel_end = dur if (reset_selection or self._sel_end <= 1e-6) else min(self._sel_end, dur)
            if self._sel_end <= self._sel_start:
                self._sel_start, self._sel_end = 0.0, dur
        self.update()

    def set_range(self, rel_start: float, rel_end: float, *, emit: bool = False) -> None:
        if self._duration <= 1e-6:
            self._sel_start = max(0.0, float(rel_start))
            self._sel_end = max(self._sel_start, float(rel_end))
            self.update()
            return
        s = max(0.0, min(float(rel_start), self._duration))
        e = self._duration if rel_end <= 0.0 else max(0.0, min(float(rel_end), self._duration))
        if e < s:
            s, e = e, s
        self._sel_start = s
        self._sel_end = e
        self.update()
        if emit:
            self.range_changed.emit(round(self._sel_start, 3), round(self._sel_end, 3))

    def set_absolute_mode(self, absolute: bool) -> None:
        self._absolute_mode = bool(absolute)
        self.update()

    def apply_theme(self) -> None:
        self.update()

    def _track_rect(self) -> QRectF:
        w = max(20.0, float(self.width()) - 2.0 * self._PAD_X)
        return QRectF(self._PAD_X, self._TRACK_Y, w, self._TRACK_H)

    def _t_to_x(self, t_s: float) -> float:
        tr = self._track_rect()
        if self._duration <= 1e-6:
            return tr.left()
        frac = max(0.0, min(1.0, t_s / self._duration))
        return tr.left() + frac * tr.width()

    def _x_to_t(self, x: float) -> float:
        tr = self._track_rect()
        if self._duration <= 1e-6 or tr.width() <= 1e-6:
            return 0.0
        frac = max(0.0, min(1.0, (x - tr.left()) / tr.width()))
        return frac * self._duration

    def _hit_part(self, pos: QPointF) -> str | None:
        if self._duration <= 1e-6:
            return None
        tr = self._track_rect()
        if pos.y() < tr.top() - 8.0 or pos.y() > tr.bottom() + 8.0:
            return None
        xl = self._t_to_x(self._sel_start)
        xr = self._t_to_x(self._sel_end)
        tol = 8.0
        if abs(pos.x() - xl) <= tol and abs(pos.x() - xl) <= abs(pos.x() - xr):
            return "left"
        if abs(pos.x() - xr) <= tol:
            return "right"
        if xl < pos.x() < xr:
            return "move"
        return "jump"

    def _fmt_tick(self, rel_s: float, *, compact: bool = False) -> str:
        if self._absolute_mode and self._origin_epoch is not None:
            dt = datetime.fromtimestamp(self._origin_epoch + rel_s, tz=timezone.utc)
            if compact:
                return dt.strftime("%H:%M:%S")
            return dt.strftime("%H:%M:%S.%f")[:-3]
        if rel_s >= 3600.0:
            h = int(rel_s // 3600)
            m = int((rel_s % 3600) // 60)
            s = rel_s % 60.0
            return f"{h}:{m:02d}:{s:04.1f}" if compact else f"{h}:{m:02d}:{s:06.3f}"
        return f"{rel_s:.1f}s" if compact else f"{rel_s:.3f}s"

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._duration <= 1e-6:
            super().mousePressEvent(event)
            return
        pos = event.position()
        part = self._hit_part(pos)
        if part in ("left", "right", "move"):
            self._drag_mode = part
            self._drag_anchor_x = pos.x()
            self._drag_init_range = (self._sel_start, self._sel_end)
            if part == "move":
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if part == "jump":
            t = self._x_to_t(pos.x())
            if abs(t - self._sel_start) <= abs(t - self._sel_end):
                self._sel_start = min(t, max(0.0, self._sel_end - 0.001))
                self._drag_mode = "left"
            else:
                self._sel_end = max(t, min(self._duration, self._sel_start + 0.001))
                self._drag_mode = "right"
            self._drag_anchor_x = pos.x()
            self._drag_init_range = (self._sel_start, self._sel_end)
            self.update()
            self.range_changed.emit(round(self._sel_start, 3), round(self._sel_end, 3))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        if self._drag_mode is not None and self._duration > 1e-6:
            min_span = max(0.001, self._duration * 0.002)
            t = self._x_to_t(pos.x())
            if self._drag_mode == "left":
                self._sel_start = max(0.0, min(t, self._sel_end - min_span))
            elif self._drag_mode == "right":
                self._sel_end = min(self._duration, max(t, self._sel_start + min_span))
            elif self._drag_mode == "move":
                tr = self._track_rect()
                dt = ((pos.x() - self._drag_anchor_x) / max(1.0, tr.width())) * self._duration
                s0, e0 = self._drag_init_range
                span = e0 - s0
                ns = max(0.0, min(s0 + dt, self._duration - span))
                self._sel_start = ns
                self._sel_end = ns + span
            self.update()
            self.range_changed.emit(round(self._sel_start, 3), round(self._sel_end, 3))
            event.accept()
            return
        part = self._hit_part(pos)
        if part != self._hover_part:
            self._hover_part = part
            if part in ("left", "right"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif part == "move":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.PointingHandCursor if self._duration > 1e-6 else Qt.CursorShape.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_mode is not None:
            self._drag_mode = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._duration > 1e-6:
            self._sel_start = 0.0
            self._sel_end = self._duration
            self.update()
            self.range_changed.emit(0.0, round(self._duration, 3))
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        del event
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tr = self._track_rect()

        # 顶行：起止总范围刻度
        font = QFont(self.font())
        font.setPointSizeF(8.5)
        painter.setFont(font)
        painter.setPen(QColor(pal.text_muted))
        if self._duration > 1e-6:
            painter.drawText(QRectF(tr.left(), 1.0, tr.width() * 0.45, 16.0),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             self._fmt_tick(0.0, compact=True))
            painter.drawText(QRectF(tr.left() + tr.width() * 0.55, 1.0, tr.width() * 0.45, 16.0),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             self._fmt_tick(self._duration, compact=True))
            # 居中显示总时长或已选跨度
            span = max(0.0, self._sel_end - self._sel_start)
            painter.setPen(QColor(pal.accent_soft_text))
            painter.drawText(QRectF(tr.left(), 1.0, tr.width(), 16.0),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                             f"Δ {span:.2f}s")
        else:
            painter.drawText(QRectF(tr.left(), 1.0, tr.width(), 16.0),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                             "添加并扫描日志文件后即可拖拽时间轴")

        # 轨道底槽
        painter.setPen(QPen(QColor(pal.border), 1.0))
        painter.setBrush(QColor(pal.surface_header))
        painter.drawRoundedRect(tr, 4.0, 4.0)

        # 轨道内刻度短线（5 等分）
        painter.setPen(QPen(QColor(pal.border_hover), 1.0))
        for frac in (0.2, 0.4, 0.6, 0.8):
            tx = tr.left() + tr.width() * frac
            painter.drawLine(QPointF(tx, tr.top() + 3.0), QPointF(tx, tr.bottom() - 3.0))

        if self._duration > 1e-6:
            xl = self._t_to_x(self._sel_start)
            xr = self._t_to_x(self._sel_end)
            band = QRectF(xl, tr.top(), max(2.0, xr - xl), tr.height())
            fill = QColor(pal.accent)
            fill.setAlpha(68 if pal.mode == theme_tokens.DARK_MODE else 52)
            painter.setPen(QPen(QColor(pal.accent), 1.2))
            painter.setBrush(fill)
            painter.drawRoundedRect(band, 3.0, 3.0)

            # 左右双向把手（CANalyzer 风格卡尺游标）
            for x_pos, active in (
                (xl, self._drag_mode == "left" or self._hover_part == "left"),
                (xr, self._drag_mode == "right" or self._hover_part == "right"),
            ):
                hw = 8.0 if active else 6.0
                hr = QRectF(x_pos - hw / 2.0, tr.top() - 2.0, hw, tr.height() + 4.0)
                painter.setPen(QPen(QColor(pal.surface), 1.0))
                painter.setBrush(QColor(pal.accent_hover if active else pal.accent))
                painter.drawRoundedRect(hr, 3.0, 3.0)

            # 底行：选区精确起止读数
            painter.setPen(QColor(pal.text_secondary))
            bottom_rect = QRectF(tr.left(), tr.bottom() + 4.0, tr.width(), 16.0)
            painter.drawText(
                bottom_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                f"{self._fmt_tick(self._sel_start)}  →  {self._fmt_tick(self._sel_end)}",
            )
        painter.end()


__all__ = [
    "MagicMoveOverlay",
    "ModeSwitch",
    "ProgressButton",
    "SlideDrawer",
    "ThemeWipeOverlay",
    "TimelineRangeSlider",
    "ToastBanner",
]
