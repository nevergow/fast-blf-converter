"""Independent pop-out window for a single lane reusing the active PlotSession & pyramid cache (Roadmap 3.9)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n
    import icons as ui_icons
    import plot_signal_menu
    import plot_y_range
    import theme_tokens
    from plot_format import SeriesStyle
    from plot_live_readouts import LiveReadoutPanel
    from plot_view_panel_window import ViewRefFloatingWindow
except ImportError:
    from gui import i18n, icons as ui_icons, plot_signal_menu, plot_y_range, theme_tokens
    from gui.plot_format import SeriesStyle
    from gui.plot_live_readouts import LiveReadoutPanel
    from gui.plot_view_panel_window import ViewRefFloatingWindow


def _copy_style(style: SeriesStyle) -> SeriesStyle:
    return SeriesStyle(
        color=style.color,
        line_style=style.line_style,
        line_width=style.line_width,
        show_mean=style.show_mean,
        pen_style=style.pen_style,
        custom_color=style.custom_color,
    )


class LanePopupWindow(QDialog):
    """Resizable, multi-monitor-friendly pop-out view for one lane with zero re-decoding."""

    closed = Signal(object)
    sync_changed = Signal(bool)
    signal_menu_requested = Signal(str, QPoint)
    computed_edit_requested = Signal(str)
    computed_delete_requested = Signal(str)
    color_requested = Signal(str)
    visibility_toggled = Signal(str, bool)
    y_range_requested = Signal(list)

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
        self.canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        self.canvas.lane_style_requested.connect(self._on_signal_menu_requested)
        self.canvas.lane_color_requested.connect(self.color_requested.emit)
        outer.addWidget(self.canvas, 1)

        self._outer_layout = outer
        self.live_readouts = LiveReadoutPanel(self)
        self.live_readouts.popout_requested.connect(self._popout_live_readouts)
        self.live_readouts.capture_requested.connect(self.canvas.set_cursor_time)
        self.live_readouts.color_requested.connect(self.color_requested.emit)
        self.live_readouts.menu_requested.connect(self._on_signal_menu_requested)
        self.live_readouts.computed_edit_requested.connect(self.computed_edit_requested.emit)
        self.live_readouts.computed_delete_requested.connect(self.computed_delete_requested.emit)
        self.live_readouts.visibility_toggled.connect(self._on_readout_visibility_toggled)
        self.canvas.cursor_data_changed.connect(self.live_readouts.update_payload)
        outer.addWidget(self.live_readouts, 0)
        self.readout_popover = ViewRefFloatingWindow(
            self, title_key="实时读数", default_width=760, default_height=280
        )
        self.readout_popover.closed.connect(self._on_readout_popover_closed)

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

    def refresh_shared_data(self) -> None:
        """重新从主画布同步样式、Y 范围与共享会话数据（如编辑计算信号公式后）。"""
        v0, v1 = float(self.canvas._view[0]), float(self.canvas._view[1])  # noqa: SLF001
        self._attach_shared_data()
        self._apply_view_to(self.canvas, v0, v1)
        self.canvas.update()

    def refresh_shared_metadata(self) -> None:
        """同步主画布最新的完整信号元数据，不重建共享会话、不重复取数。"""
        if self._disconnected:
            return
        changed = self._sync_signal_metadata()
        if changed:
            self.canvas._invalidate_layout()  # noqa: SLF001
            self.canvas._update_min_height()  # noqa: SLF001
            self.canvas._publish_readout()  # noqa: SLF001
            self.canvas.update()

    def _on_signal_menu_requested(self, key: str, global_pos: QPoint) -> None:
        if self.receivers("2signal_menu_requested(QString,QPoint)") > 0:
            self.signal_menu_requested.emit(key, global_pos)
            return
        menu = QMenu(self)
        acts = plot_signal_menu.populate_signal_menu(
            menu,
            key=key,
            visible=self.canvas.is_key_visible(key),
            can_style=False,
            can_y_range=True,
            can_display=False,
            can_solo=False,
            can_hide=False,
            can_xy=False,
            can_remove=False,
        )
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is acts.get("color"):
            self.color_requested.emit(key)
        elif chosen is acts.get("y_range"):
            self._prompt_y_range_for_keys([key])
        elif chosen is acts.get("edit_computed"):
            self.computed_edit_requested.emit(key)
        elif chosen is acts.get("delete_computed"):
            self.computed_delete_requested.emit(key)

    def _prompt_y_range_for_keys(self, y_keys: list[str]) -> None:
        if not y_keys:
            return
        cur_lo, cur_hi = self.canvas._y_range(y_keys[0])  # noqa: SLF001
        is_locked = any(self.canvas.y_override(k) is not None for k in y_keys)
        meta = self.canvas._signal_meta.get(y_keys[0]) or {}  # noqa: SLF001
        label = str(meta.get("signal") or y_keys[0])
        action, rng = plot_y_range.YAxisRangeDialog.prompt(
            self, axis_label=label, current_lo=cur_lo, current_hi=cur_hi, is_locked=is_locked
        )
        if action == "set" and rng is not None:
            self.canvas.set_y_override_keys(y_keys, rng[0], rng[1])
        elif action == "auto":
            self.canvas.set_y_override_keys(y_keys, None, None)

    def _on_canvas_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        y_hit = plot_y_range.hit_y_axis(self.canvas, self.canvas._last_context_pos)  # noqa: SLF001
        act_set_yrange = None
        act_auto_yrange = None
        if y_hit is not None:
            act_set_yrange = menu.addAction(ui_icons.icon("fit-y", size=13), i18n.tr("设置 Y 轴范围…"))
            act_auto_yrange = menu.addAction(ui_icons.icon("undo", size=13), i18n.tr("恢复自动范围"))
            act_auto_yrange.setEnabled(bool(y_hit[3]))
            menu.addSeparator()

        hit_key = (
            self.canvas._hit_lane_key(self.canvas._last_context_pos)  # noqa: SLF001
            if self.canvas._last_context_pos is not None  # noqa: SLF001
            else None
        )
        target_keys = list(y_hit[1]) if y_hit is not None else ([hit_key] if hit_key else list(self._keys))
        comp_targets = [
            (k, str((self.canvas._signal_meta.get(k) or {}).get("signal") or k))  # noqa: SLF001
            for k in target_keys
            if plot_signal_menu.is_computed_key(k)
        ]
        comp_edit_map, comp_del_map = plot_signal_menu.populate_computed_formula_actions(
            menu, computed_targets=comp_targets
        )
        if comp_edit_map:
            menu.addSeparator()

        act_fit = menu.addAction(ui_icons.icon("fit-all", size=13), i18n.tr("全量复位 (R)"))
        act_ab = menu.addAction(
            ui_icons.icon("ruler", size=13),
            i18n.tr("关闭 A/B 游标") if self.canvas._ab_enabled else i18n.tr("开启 A/B 游标测量"),  # noqa: SLF001
        )
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_set_yrange and y_hit is not None:
            self._prompt_y_range_for_keys(y_hit[1])
        elif chosen is act_auto_yrange and y_hit is not None:
            self.canvas.set_y_override_keys(y_hit[1], None, None)
        elif chosen in comp_edit_map:
            self.computed_edit_requested.emit(comp_edit_map[chosen])
        elif chosen in comp_del_map:
            self.computed_delete_requested.emit(comp_del_map[chosen])
        elif chosen is act_fit:
            self.canvas.fit_all()
        elif chosen is act_ab:
            self.btn_ab.setChecked(not self.canvas._ab_enabled)  # noqa: SLF001

    def _on_readout_visibility_toggled(self, key: str, visible: bool) -> None:
        self.canvas.set_series_visible(key, bool(visible))
        self.canvas.update()
        self.visibility_toggled.emit(key, bool(visible))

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
                self._shared_session_info(),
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
        # set_session()/set_static_data() rebuild metadata from their snapshots; overlay the
        # main canvas's live metadata so labels, units, enum info, provenance and any
        # source-specific fields stay identical to the main window (never fall back to key).
        self._sync_signal_metadata()

        # Copy Y overrides & reference lines affecting this lane
        for k in self._keys:
            ov = main.y_override(k)
            if ov is not None:
                self.canvas.set_y_override(k, ov[0], ov[1])
        if hasattr(main, "reference_lines") and hasattr(self.canvas, "set_reference_lines"):
            self.canvas.set_reference_lines(list(main.reference_lines()))

    def _shared_session_info(self) -> dict:
        """Build session info for the popup without losing live per-key metadata.

        ``PlotCanvas.set_session()`` only reads ``info["signals"]``.  The main
        window updates ``canvas._signal_meta`` incrementally for newly added,
        prefetched and computed signals without rewriting its initial
        ``_info`` snapshot, so passing ``main._info`` directly drops those
        entries (and their labels degrade to internal keys).  Merge the live
        metadata over the snapshot for every key owned by this popup while
        keeping the remaining session fields untouched.
        """
        main = self._main
        info = dict(getattr(main, "_info", None) or {})  # noqa: SLF001
        by_key: dict[str, dict] = {}
        order: list[str] = []
        for item in info.get("signals") or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "")
            if not key:
                continue
            if key not in by_key:
                order.append(key)
            by_key[key] = dict(item)
        live_meta = getattr(main, "_signal_meta", None) or {}  # noqa: SLF001
        for key in self._keys:
            meta = live_meta.get(key)
            if not isinstance(meta, dict) or not meta:
                continue
            merged = dict(by_key.get(key) or {})
            merged.update(meta)
            merged["key"] = key
            if key not in by_key:
                order.append(key)
            by_key[key] = merged
        info["signals"] = [by_key[key] for key in order]
        return info

    def _sync_signal_metadata(self) -> bool:
        """Copy the main canvas's live metadata/styles/display overrides for this lane."""
        main = self._main
        changed = False
        live_meta = getattr(main, "_signal_meta", None) or {}  # noqa: SLF001
        for key in self._keys:
            meta = live_meta.get(key)
            if not isinstance(meta, dict) or not meta:
                continue
            new_meta = dict(meta)
            if self.canvas._signal_meta.get(key) != new_meta:  # noqa: SLF001
                self.canvas._signal_meta[key] = new_meta  # noqa: SLF001
                changed = True
        main_styles = getattr(main, "_styles", None) or {}  # noqa: SLF001
        for key in self._keys:
            if key not in main_styles:
                continue
            new_style = _copy_style(main.style(key))
            old_style = self.canvas._styles.get(key)  # noqa: SLF001
            if old_style is None or (
                old_style.color, old_style.line_style, old_style.line_width,
                old_style.show_mean, old_style.pen_style, old_style.custom_color,
            ) != (
                new_style.color, new_style.line_style, new_style.line_width,
                new_style.show_mean, new_style.pen_style, new_style.custom_color,
            ):
                self.canvas._styles[key] = new_style  # noqa: SLF001
                changed = True
        own_keys = set(self._keys)
        main_units = getattr(main, "_unit_overrides", None) or {}  # noqa: SLF001
        units = {str(k): str(v) for k, v in main_units.items() if k in own_keys}
        if units != self.canvas._unit_overrides:  # noqa: SLF001
            self.canvas._unit_overrides = units  # noqa: SLF001
            changed = True
        main_decimals = getattr(main, "_decimals_overrides", None) or {}  # noqa: SLF001
        decimals = {str(k): int(v) for k, v in main_decimals.items() if k in own_keys}
        if decimals != self.canvas._decimals_overrides:  # noqa: SLF001
            self.canvas._decimals_overrides = decimals  # noqa: SLF001
            changed = True
        return changed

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

    def _popout_live_readouts(self) -> None:
        self.live_readouts.set_floating_mode(True)
        self.readout_popover.host_widget(self.live_readouts)
        anchor = self.mapToGlobal(QPoint(max(380, self.width() // 2), max(260, self.height() - 40)))
        self.readout_popover.show_above(anchor)

    def _on_readout_popover_closed(self) -> None:
        self.live_readouts.set_floating_mode(False)
        if self.live_readouts.parentWidget() is not self:
            self.live_readouts.setParent(self)
            self._outer_layout.addWidget(self.live_readouts, 0)
        self.live_readouts.setVisible(True)

    def closeEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "readout_popover") and self.readout_popover.isVisible():
            self.readout_popover.hide()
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
        if hasattr(self, "readout_popover"):
            self.readout_popover.apply_theme()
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
