"""Independent pop-out window for a single lane reusing the active PlotSession & pyramid cache (Roadmap 3.9)."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n
    import theme_tokens
    from plot_format import SeriesStyle
    from plot_live_readouts import LiveReadoutPanel
except ImportError:
    from gui import i18n, theme_tokens
    from gui.plot_format import SeriesStyle
    from gui.plot_live_readouts import LiveReadoutPanel


def _copy_style(style: SeriesStyle) -> SeriesStyle:
    return SeriesStyle(
        color=style.color,
        line_style=style.line_style,
        line_width=style.line_width,
        pen_style=style.pen_style,
        custom_color=style.custom_color,
    )


class LanePopupWindow(QDialog):
    """Resizable, multi-monitor-friendly pop-out view for one lane with zero re-decoding."""

    closed = Signal(object)
    sync_changed = Signal(bool)

    def __init__(
        self,
        *,
        title: str,
        keys: list[str],
        main_canvas,
        canvas_factory,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("lanePopupWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowTitle(title)
        self.resize(980, 520)

        self._title = str(title)
        self._keys = [str(k) for k in keys if k]
        self._main = main_canvas
        self._synced: bool = True
        self._sync_guard: bool = False
        self._disconnected: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Compact control bar
        bar = QFrame(self)
        bar.setObjectName("lanePopupBar")
        bar.setFixedHeight(36)
        hdr = QHBoxLayout(bar)
        hdr.setContentsMargins(12, 0, 10, 0)
        hdr.setSpacing(8)

        self.lbl_title = QLabel(self._title, bar)
        self.lbl_title.setObjectName("lanePopupTitle")
        hdr.addWidget(self.lbl_title, 1)

        self.btn_sync = QToolButton(bar)
        self.btn_sync.setObjectName("lanePopupSyncBtn")
        self.btn_sync.setCheckable(True)
        self.btn_sync.setChecked(True)
        self.btn_sync.setFixedHeight(26)
        self.btn_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync.toggled.connect(self.set_synced)
        hdr.addWidget(self.btn_sync, 0)

        self.btn_ab = QToolButton(bar)
        self.btn_ab.setObjectName("lanePopupBtn")
        self.btn_ab.setText(i18n.tr("双游标"))
        self.btn_ab.setCheckable(True)
        self.btn_ab.setFixedHeight(26)
        self.btn_ab.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr.addWidget(self.btn_ab, 0)

        self.btn_fit = QToolButton(bar)
        self.btn_fit.setObjectName("lanePopupBtn")
        self.btn_fit.setText(i18n.tr("复位"))
        self.btn_fit.setFixedHeight(26)
        self.btn_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr.addWidget(self.btn_fit, 0)

        self.btn_fullscreen = QToolButton(bar)
        self.btn_fullscreen.setObjectName("lanePopupBtn")
        self.btn_fullscreen.setCheckable(True)
        self.btn_fullscreen.setFixedHeight(26)
        self.btn_fullscreen.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        hdr.addWidget(self.btn_fullscreen, 0)

        self.btn_close = QToolButton(bar)
        self.btn_close.setObjectName("lanePopupBtn")
        self.btn_close.setText(i18n.tr("关闭"))
        self.btn_close.setFixedHeight(26)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)
        hdr.addWidget(self.btn_close, 0)
        outer.addWidget(bar, 0)

        self.canvas = canvas_factory(self)
        self.canvas.set_mode("lanes" if len(self._keys) == 1 else "unit_lanes")
        outer.addWidget(self.canvas, 1)

        self.live_readouts = LiveReadoutPanel(self)
        self.live_readouts.capture_requested.connect(self.canvas.set_cursor_time)
        self.canvas.cursor_data_changed.connect(self.live_readouts.update_payload)
        outer.addWidget(self.live_readouts, 0)

        self.btn_ab.toggled.connect(self._on_ab_toggled)
        self.btn_fit.clicked.connect(self.canvas.fit_all)

        # Shortcuts: Esc closes quickly, F11 toggles fullscreen, R/F fit
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.close)
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence("R"), self, activated=self.canvas.fit_all)
        QShortcut(QKeySequence("F"), self, activated=self.canvas.fit_all)

        self._attach_shared_data()
        self._connect_sync()
        self._sync_from_main()
        self._refresh_sync_button()
        self._refresh_fullscreen_button()
        self.apply_theme()

    @property
    def lane_keys(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def is_synced(self) -> bool:
        return bool(self._synced)

    def set_synced(self, enabled: bool) -> None:
        flag = bool(enabled)
        if flag == self._synced:
            return
        self._synced = flag
        if self.btn_sync.isChecked() != flag:
            self.btn_sync.blockSignals(True)
            try:
                self.btn_sync.setChecked(flag)
            finally:
                self.btn_sync.blockSignals(False)
        self._refresh_sync_button()
        if flag:
            self._sync_from_main()
        self.sync_changed.emit(flag)

    def _refresh_sync_button(self) -> None:
        if self._synced:
            self.btn_sync.setText(i18n.tr("同步主视图"))
            self.btn_sync.setToolTip(i18n.tr("已与主视图同步时间范围、缩放和游标；点击解除联动"))
        else:
            self.btn_sync.setText(i18n.tr("解除联动"))
            self.btn_sync.setToolTip(i18n.tr("已解除联动，可独立缩放与测量；点击重新同步主视图"))

    def _refresh_fullscreen_button(self) -> None:
        fs = self.isFullScreen()
        self.btn_fullscreen.setChecked(fs)
        self.btn_fullscreen.setText(i18n.tr("退出全屏") if fs else i18n.tr("全屏"))

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._refresh_fullscreen_button()

    def _attach_shared_data(self) -> None:
        """Bind directly to the main canvas's PlotSession / pyramid cache (or shallow static refs) with zero re-decode."""
        main = self._main
        styles = {k: _copy_style(main.style(k)) for k in self._keys if k in main._styles}  # noqa: SLF001
        if main._session is not None:  # noqa: SLF001
            stats = [main._stats[k] for k in self._keys if k in main._stats]  # noqa: SLF001
            fmt_meta = {
                "time_format": main._time_format,  # noqa: SLF001
                "t_min_str": main._t_min_str,  # noqa: SLF001
                "t_max_str": main._t_max_str,  # noqa: SLF001
                "raw_min": main._raw_min,  # noqa: SLF001
                "raw_max": main._raw_max,  # noqa: SLF001
            }
            self.canvas.set_session(
                main._session,  # noqa: SLF001 - intentionally shared, never closed by popup
                main._info,  # noqa: SLF001
                stats=stats,
                allowed_keys=list(self._keys),
                initial_keys=list(self._keys),
                format_meta=fmt_meta,
                styles=styles,
                max_initial=max(1, len(self._keys)),
            )
        elif main._static_data is not None:  # noqa: SLF001
            key_set = set(self._keys)
            src = main._static_data  # noqa: SLF001
            # Shallow reference to existing series dicts (no array copy)
            filtered = dict(src)
            filtered["series"] = [
                s for s in (src.get("series") or [])
                if f"ch{s.get('channel')}/{s.get('message')}/{s.get('signal')}" in key_set
                or str(s.get("key") or "") in key_set
            ]
            self.canvas.set_static_data(filtered, time_format=main._time_format, max_initial=max(1, len(self._keys)))  # noqa: SLF001
            for k, st in styles.items():
                if k in self.canvas._styles:  # noqa: SLF001
                    self.canvas._styles[k] = st  # noqa: SLF001

        # Copy Y overrides & reference lines affecting this lane
        for k in self._keys:
            ov = main.y_override(k)
            if ov is not None:
                self.canvas.set_y_override(k, ov[0], ov[1])
        if hasattr(main, "reference_lines") and hasattr(self.canvas, "set_reference_lines"):
            self.canvas.set_reference_lines(list(main.reference_lines()))

    def _connect_sync(self) -> None:
        self._main.viewport_changed.connect(self._on_main_viewport_changed)
        self._main.cursor_data_changed.connect(self._on_main_cursor_changed)
        self.canvas.viewport_changed.connect(self._on_popup_viewport_changed)
        self.canvas.cursor_data_changed.connect(self._on_popup_cursor_changed)

    def _disconnect_sync(self) -> None:
        if self._disconnected:
            return
        self._disconnected = True
        for sig, slot in (
            (self._main.viewport_changed, self._on_main_viewport_changed),
            (self._main.cursor_data_changed, self._on_main_cursor_changed),
            (self.canvas.viewport_changed, self._on_popup_viewport_changed),
            (self.canvas.cursor_data_changed, self._on_popup_cursor_changed),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _apply_view_to(self, target, v0: float, v1: float) -> None:
        cur0, cur1 = float(target._view[0]), float(target._view[1])  # noqa: SLF001
        if math.isclose(cur0, v0, rel_tol=1e-9, abs_tol=1e-9) and math.isclose(cur1, v1, rel_tol=1e-9, abs_tol=1e-9):
            return
        target.set_view_window(v0, v1, coarse=False, push_undo=False)

    def _apply_cursors_to(self, target, payload: dict) -> None:
        ab_on = bool(payload.get("ab_enabled"))
        ca = payload.get("cursor_a")
        cb = payload.get("cursor_b")
        c_on = bool(payload.get("single_enabled"))
        cc = payload.get("cursor_c")
        changed = (
            bool(target._ab_enabled) != ab_on  # noqa: SLF001
            or target._cursor_a != ca  # noqa: SLF001
            or target._cursor_b != cb  # noqa: SLF001
            or bool(target._single_cursor_enabled) != c_on  # noqa: SLF001
            or target._cursor_c != cc  # noqa: SLF001
        )
        if not changed:
            return
        target._ab_enabled = ab_on  # noqa: SLF001
        target._cursor_a = float(ca) if ca is not None else None  # noqa: SLF001
        target._cursor_b = float(cb) if cb is not None else None  # noqa: SLF001
        target._single_cursor_enabled = c_on  # noqa: SLF001
        target._cursor_c = float(cc) if cc is not None else None  # noqa: SLF001
        target._publish_readout()  # noqa: SLF001
        target.update()

    def _sync_from_main(self) -> None:
        if self._sync_guard:
            return
        self._sync_guard = True
        try:
            v0, v1 = float(self._main._view[0]), float(self._main._view[1])  # noqa: SLF001
            self._apply_view_to(self.canvas, v0, v1)
            payload = self._main._cursor_data_payload()  # noqa: SLF001
            self._apply_cursors_to(self.canvas, payload)
            self._sync_ab_button()
        finally:
            self._sync_guard = False

    def _sync_ab_button(self) -> None:
        ab_on = bool(self.canvas._ab_enabled)  # noqa: SLF001
        if self.btn_ab.isChecked() != ab_on:
            self.btn_ab.blockSignals(True)
            try:
                self.btn_ab.setChecked(ab_on)
            finally:
                self.btn_ab.blockSignals(False)

    def _on_ab_toggled(self, checked: bool) -> None:
        self.canvas.set_ab_mode(bool(checked))

    def _on_main_viewport_changed(self, _f0: float, _f1: float, v0: float, v1: float) -> None:
        if not self._synced or self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._apply_view_to(self.canvas, v0, v1)
        finally:
            self._sync_guard = False

    def _on_main_cursor_changed(self, payload: dict) -> None:
        if not self._synced or self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._apply_cursors_to(self.canvas, payload)
            self._sync_ab_button()
        finally:
            self._sync_guard = False

    def _on_popup_viewport_changed(self, _f0: float, _f1: float, v0: float, v1: float) -> None:
        if not self._synced or self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._apply_view_to(self._main, v0, v1)
        finally:
            self._sync_guard = False

    def _on_popup_cursor_changed(self, payload: dict) -> None:
        self._sync_ab_button()
        if not self._synced or self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._apply_cursors_to(self._main, payload)
        finally:
            self._sync_guard = False

    def closeEvent(self, event) -> None:  # noqa: N802
        self._disconnect_sync()
        # Detach session reference cleanly WITHOUT closing the shared PlotSession
        self.canvas._cancel_refinement()  # noqa: SLF001
        self.canvas._session = None  # noqa: SLF001
        super().closeEvent(event)
        self.closed.emit(self)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._refresh_sync_button()
        self._refresh_fullscreen_button()
        self.btn_ab.setText(i18n.tr("双游标"))
        self.btn_fit.setText(i18n.tr("复位"))
        self.btn_close.setText(i18n.tr("关闭"))
        self.live_readouts.apply_theme()
        self.setStyleSheet(
            f"QDialog#lanePopupWindow {{ background: {pal.plot_bg}; }}"
            f"QFrame#lanePopupBar {{ background: {pal.surface_header}; border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#lanePopupTitle {{ color: {pal.text_primary}; font-size: 12.5px; font-weight: 600; }}"
            f"QToolButton#lanePopupBtn, QToolButton#lanePopupSyncBtn {{ background: {pal.control}; "
            f"color: {pal.text_secondary}; border: 1px solid {pal.border}; border-radius: 5px; "
            f"font-size: 11px; padding: 0px 9px; }}"
            f"QToolButton#lanePopupBtn:hover, QToolButton#lanePopupSyncBtn:hover {{ color: {pal.text_primary}; "
            f"border-color: {pal.border_hover}; }}"
            f"QToolButton#lanePopupSyncBtn:checked, QToolButton#lanePopupBtn:checked {{ "
            f"background: {pal.accent_soft_bg}; color: {pal.accent}; border-color: {pal.accent_soft_border}; "
            f"font-weight: 600; }}"
        )
