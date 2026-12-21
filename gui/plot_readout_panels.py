#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""右侧检查器抽屉容器与游标读数面板（``gui/plot_readout_panels.py``）。

包含：
* :class:`_FallbackSlideDrawer` / :func:`_create_slide_drawer` — 侧滑抽屉容器与工厂
* :class:`_DockInspectorDrawer` — 主工作区常驻可停靠/收起右栏容器
* :class:`_CursorReadoutRow` / :class:`CursorReadoutDrawer` — A/B 游标读数明细面板

所有组件均通过 Qt Signal 与纯值数据通信，不持有主窗口或会话私有状态。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
    from plot_enum import tooltip_text  # type: ignore
    from plot_format import (  # type: ignore
        _finite,
        _fmt_num,
        _format_delta_time,
        format_tick_time,
    )
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_enum import tooltip_text  # type: ignore
    from gui.plot_format import (  # type: ignore
        _finite,
        _fmt_num,
        _format_delta_time,
        format_tick_time,
    )

try:
    import ui_kit  # type: ignore
except ImportError:
    try:
        from gui import ui_kit  # type: ignore
    except ImportError:
        ui_kit = None  # type: ignore


class _FallbackSlideDrawer(QWidget):
    """当 ``gui/ui_kit.py`` 尚未就绪时的同契约最小抽屉容器（优先使用 ``ui_kit.SlideDrawer``）。"""

    visibility_changed = Signal(bool)
    page_changed = Signal(str)
    close_requested = Signal()
    width_changed = Signal(int)

    def __init__(self, target_width: int = 304, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("slideDrawer")
        self._target_width = max(200, int(target_width))
        self._pages: dict[str, tuple[str, QWidget]] = {}
        self._active: str | None = None
        self._open = False
        self.setFixedWidth(self._target_width)
        self.setVisible(False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("drawerHeader")
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(12, 8, 8, 8)
        h_row.setSpacing(6)
        self._title = QLabel("", self._header)
        self._title.setObjectName("drawerTitle")
        h_row.addWidget(self._title, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setToolTip("关闭抽屉")
        self._btn_close.clicked.connect(self._on_close_clicked)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack, 1)
        self.apply_theme()

    def register_page(self, name: str, title: str, widget: QWidget) -> None:
        self._pages[name] = (title, widget)
        self._stack.addWidget(widget)

    def open_page(self, name: str) -> None:
        if name not in self._pages:
            return
        title, widget = self._pages[name]
        self._title.setText(title)
        self._stack.setCurrentWidget(widget)
        page_diff = (self._active != name)
        was_open = self._open
        self._active = name
        self._open = True
        self.setVisible(True)
        self.width_changed.emit(int(self._target_width))
        if page_diff:
            self.page_changed.emit(name)
        if not was_open:
            self.visibility_changed.emit(True)

    def close_drawer(self) -> None:
        if not self._open:
            return
        self._open = False
        self.setVisible(False)
        self.width_changed.emit(0)
        self.visibility_changed.emit(False)

    def toggle_page(self, name: str) -> None:
        if self._open and self._active == name:
            self.close_drawer()
        else:
            self.open_page(name)

    def active_page(self) -> str | None:
        return self._active if self._open else None

    def is_open(self) -> bool:
        return self._open

    def is_animating(self) -> bool:
        return False

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=13))
        self.setStyleSheet(
            f"QWidget#slideDrawer {{ background: {pal.surface}; border-left: 1px solid {pal.border}; }}"
            f"QFrame#drawerHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#drawerTitle {{ color: {pal.text_primary}; font-weight: 600; font-size: 12px; }}"
        )

    def _on_close_clicked(self) -> None:
        self.close_drawer()
        self.close_requested.emit()


def _create_slide_drawer(target_width: int = 304, parent: QWidget | None = None):
    global ui_kit
    if ui_kit is None:
        try:
            import ui_kit as _uk  # type: ignore
            ui_kit = _uk
        except ImportError:
            try:
                from gui import ui_kit as _uk  # type: ignore
                ui_kit = _uk
            except ImportError:
                pass
    if ui_kit is not None and hasattr(ui_kit, "SlideDrawer"):
        return ui_kit.SlideDrawer(target_width=target_width, parent=parent)
    return _FallbackSlideDrawer(target_width=target_width, parent=parent)


class _DockInspectorDrawer(QFrame):
    """右侧图例底部的按需展开设置抽屉（默认收起零占位，接口与 SlideDrawer 完全兼容）。"""

    visibility_changed = Signal(bool)
    page_changed = Signal(str)
    close_requested = Signal()
    width_changed = Signal(int)

    def __init__(self, *, target_width: int = 304, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dockInspectorDrawer")
        self._target_width = int(target_width)
        self._pages: dict[str, tuple[str, QWidget]] = {}
        self._active_page: str | None = None
        self._is_open: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("dockDrawerHeader")
        self._header.setFixedHeight(32)
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(10, 0, 6, 0)
        h_row.setSpacing(6)
        self._title_label = QLabel("", self._header)
        self._title_label.setObjectName("dockDrawerTitle")
        h_row.addWidget(self._title_label, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setIconSize(QSize(14, 14))
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setToolTip("收起设置面板")
        self._btn_close.clicked.connect(self._on_close_clicked)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack, 1)

        self.setVisible(False)
        self.apply_theme()

    def target_width(self) -> int:
        w = int(self.width())
        return w if (self.isVisible() and w >= 220) else self._target_width

    def is_animating(self) -> bool:
        return False

    def is_open(self) -> bool:
        return bool(self._is_open)

    def active_page(self) -> str | None:
        return self._active_page if self._is_open else None

    def register_page(self, name: str, title: str, widget: QWidget) -> None:
        self._pages[str(name)] = (str(title), widget)
        self._stack.addWidget(widget)

    def open_page(self, name: str, *, animate: bool = True) -> None:  # noqa: ARG002
        key = str(name)
        if key not in self._pages:
            return
        title, widget = self._pages[key]
        prev_open = self._is_open
        prev_page = self._active_page
        self._active_page = key
        self._is_open = True
        self._title_label.setText(title)
        self._stack.setCurrentWidget(widget)
        self.setVisible(True)
        if not prev_open:
            self.visibility_changed.emit(True)
        if prev_page != key or not prev_open:
            self.page_changed.emit(key)

    def close_drawer(self, *, animate: bool = True) -> None:  # noqa: ARG002
        if not self._is_open and not self.isVisible():
            return
        self._is_open = False
        self.setVisible(False)
        self.visibility_changed.emit(False)

    def _on_close_clicked(self) -> None:
        self.close_drawer()
        self.close_requested.emit()

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=14))
        self.setStyleSheet(
            f"QFrame#dockInspectorDrawer {{ background: {pal.surface}; "
            f"border-top: 1px solid {pal.border}; }}"
            f"QFrame#dockDrawerHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#dockDrawerTitle {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
        )


class _CursorReadoutRow(QFrame):
    """单条可见信号的游标读数行（悬停高亮对应曲线，零额外内核查询）。"""

    hovered = Signal(str)
    context_menu_requested = Signal(str, object)

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("cursorReadoutRow")
        self.setMouseTracking(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._dot = QLabel(self)
        self._dot.setFixedSize(8, 8)
        top.addWidget(self._dot, 0)

        self._name = QLabel(self)
        self._name.setObjectName("cursorRowName")
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        self._name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self._name, 1)

        self._unit = QLabel(self)
        self._unit.setObjectName("cursorRowUnit")
        self._unit.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self._unit, 0)
        self._val_c = QLabel(self)
        self._val_c.setObjectName("cursorVal")
        self._val_c.setTextFormat(Qt.TextFormat.PlainText)
        self._val_c.hide()
        top.addWidget(self._val_c, 0)
        root.addLayout(top)

        vals = QHBoxLayout()
        vals.setContentsMargins(14, 0, 0, 0)
        vals.setSpacing(6)
        self._val_a = QLabel("—", self)
        self._val_b = QLabel("—", self)
        self._val_d = QLabel("—", self)
        for lbl, obj in ((self._val_a, "cursorVal"),
                         (self._val_b, "cursorVal"),
                         (self._val_d, "cursorDelta")):
            lbl.setObjectName(obj)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            vals.addWidget(lbl, 1)
        root.addLayout(vals)

    def update_row(self, row: dict, *, show_hover: bool = False, show_c: bool = False) -> None:
        color = str(row.get("color") or theme_tokens.current().accent)
        self._dot.setStyleSheet(
            f"background-color: {color}; border-radius: 4px; "
            f"min-width: 8px; max-width: 8px; min-height: 8px; max-height: 8px;"
        )
        self._name.setText(str(row.get("name") or self.key))
        unit = str(row.get("unit") or "").strip()
        self._unit.setText(unit)
        self._unit.setVisible(bool(unit))

        dec = row.get("decimals")
        dec_i = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None

        def _fv(v, *, signed: bool = False, enum_lbl: str | None = None) -> str:
            if v is None or not _finite(v):
                return enum_lbl or "—"
            if dec_i is not None:
                num = f"{float(v):+.{dec_i}f}" if signed else f"{float(v):.{dec_i}f}"
            elif signed:
                s = "+" if float(v) > 0 else ""
                num = f"{s}{_fmt_num(v, 4)}"
            else:
                num = _fmt_num(v, 4)
            if enum_lbl and not signed:
                short = enum_lbl if len(enum_lbl) <= 12 else (enum_lbl[:11] + "…")
                return f"{num} ({short})"
            return num

        vc, ec = row.get("val_c"), row.get("enum_c")
        show_c = show_c and bool(row.get("has_enum"))
        self._val_c.setText(f"C {_fv(vc, enum_lbl=ec)}" if show_c else "")
        self._val_c.setToolTip(tooltip_text(f"C {_fv(vc)} · {ec}") if show_c and ec else "")
        self._val_c.setVisible(show_c)
        if show_hover:
            hv = row.get("hover_val")
            he = row.get("hover_enum")
            self._val_a.setText(_fv(hv, enum_lbl=he))
            self._val_a.setToolTip(tooltip_text(f"{_fv(hv)} · {he}") if he else "")
            self._val_b.setText("—")
            self._val_b.setToolTip("")
            self._val_d.setText("—")
        else:
            va = row.get("val_a")
            vb = row.get("val_b")
            vd = row.get("delta")
            ea = row.get("enum_a")
            eb = row.get("enum_b")
            self._val_a.setText(_fv(va, enum_lbl=ea))
            self._val_a.setToolTip(tooltip_text(f"{_fv(va)} · {ea}") if ea else "")
            self._val_b.setText(_fv(vb, enum_lbl=eb))
            self._val_b.setToolTip(tooltip_text(f"{_fv(vb)} · {eb}") if eb else "")
            self._val_d.setText(_fv(vd, signed=True))

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit(self.key)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.hovered.emit("")
        super().leaveEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.context_menu_requested.emit(self.key, event.globalPos())
        event.accept()


class CursorReadoutDrawer(QWidget):
    """右侧 A/B 游标结构化读数面板（适配 ~304px SlideDrawer，展示全部可见信号）。"""

    row_hovered = Signal(str)
    row_menu_requested = Signal(str, object)
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cursorReadoutDrawer")
        self._rows: dict[str, _CursorReadoutRow] = {}
        self._row_order: list[str] = []
        self._last_payload: dict = {}
        self._dirty: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        # 顶部 Δt / 频率摘要卡片
        self._summary_card = QFrame(self)
        self._summary_card.setObjectName("cursorSummaryCard")
        s_lay = QVBoxLayout(self._summary_card)
        s_lay.setContentsMargins(10, 8, 10, 8)
        s_lay.setSpacing(4)

        s_top = QHBoxLayout()
        s_top.setContentsMargins(0, 0, 0, 0)
        s_top.setSpacing(6)
        self._lbl_dt = QLabel("点击波形放置 A / B 游标", self._summary_card)
        self._lbl_dt.setObjectName("cursorDtValue")
        s_top.addWidget(self._lbl_dt, 1)

        self._lbl_freq = QLabel("", self._summary_card)
        self._lbl_freq.setObjectName("cursorFreqValue")
        self._lbl_freq.setVisible(False)
        s_top.addWidget(self._lbl_freq, 0)

        self._btn_clear = QToolButton(self._summary_card)
        self._btn_clear.setObjectName("cursorClearBtn")
        self._btn_clear.setText("清除")
        self._btn_clear.setVisible(False)
        self._btn_clear.clicked.connect(self.clear_requested.emit)
        s_top.addWidget(self._btn_clear, 0)
        s_lay.addLayout(s_top)

        self._lbl_ab_meta = QLabel("", self._summary_card)
        self._lbl_ab_meta.setObjectName("cursorAbMeta")
        self._lbl_ab_meta.setVisible(False)
        s_lay.addWidget(self._lbl_ab_meta)
        outer.addWidget(self._summary_card, 0)

        # 表头：A · <tA> / B · <tB> / Δ
        self._hdr = QFrame(self)
        self._hdr.setObjectName("cursorTableHeader")
        h_lay = QHBoxLayout(self._hdr)
        h_lay.setContentsMargins(24, 4, 10, 4)
        h_lay.setSpacing(6)
        self._col_a = QLabel("A", self._hdr)
        self._col_b = QLabel("B", self._hdr)
        self._col_d = QLabel("Δ", self._hdr)
        for lbl in (self._col_a, self._col_b, self._col_d):
            lbl.setObjectName("cursorColHeader")
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            h_lay.addWidget(lbl, 1)
        outer.addWidget(self._hdr, 0)

        # 可滚动读数表体
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("cursorTableScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._body = QWidget(self._scroll)
        self._body.setObjectName("cursorTableBody")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(2)
        self._empty_lbl = QLabel("暂无可见信号", self._body)
        self._empty_lbl.setObjectName("cursorEmptyLabel")
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setVisible(False)
        self._body_layout.addWidget(self._empty_lbl)
        self._body_layout.addStretch(1)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll, 1)

        self.apply_theme()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self._dirty:
            self._dirty = False
            self._apply_rows(self._last_payload)

    def update_data(self, payload: dict) -> None:
        self._last_payload = dict(payload or {})
        ca = self._last_payload.get("cursor_a")
        cb = self._last_payload.get("cursor_b")
        dt = self._last_payload.get("dt")
        freq = self._last_payload.get("freq_hz")
        hover_t = self._last_payload.get("hover_t")
        fmt = str(self._last_payload.get("time_format") or "relative_s")
        t_min_str = str(self._last_payload.get("t_min_str") or "")
        raw_min = float(self._last_payload.get("raw_min") or 0.0)

        def _fmt_t(val: float | None) -> str:
            if val is None or not _finite(val):
                return "—"
            return format_tick_time(float(val), fmt, t_min_str or None, decimals=3, raw_min=raw_min)

        has_a = ca is not None and _finite(ca)
        has_b = cb is not None and _finite(cb)
        if has_a and has_b and dt is not None and _finite(dt):
            dt_text = _format_delta_time(float(dt))
            self._lbl_dt.setText(f"Δt  {dt_text}")
            if freq is not None and _finite(freq):
                f_val = float(freq)
                self._lbl_freq.setText(f"{f_val:.3f} Hz" if f_val < 100.0 else f"{f_val:.1f} Hz")
                self._lbl_freq.setVisible(True)
            else:
                self._lbl_freq.setVisible(False)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setText(f"A {_fmt_t(ca)}  →  B {_fmt_t(cb)}")
            self._lbl_ab_meta.setVisible(True)
            self._col_a.setText(f"A · {_fmt_t(ca)}")
            self._col_b.setText(f"B · {_fmt_t(cb)}")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        elif has_a:
            self._lbl_dt.setText(f"A · {_fmt_t(ca)}")
            self._lbl_freq.setText("点击放置 B")
            self._lbl_freq.setVisible(True)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setVisible(False)
            self._col_a.setText(f"A · {_fmt_t(ca)}")
            self._col_b.setText("B · —")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        elif has_b:
            self._lbl_dt.setText(f"B · {_fmt_t(cb)}")
            self._lbl_freq.setText("点击放置 A")
            self._lbl_freq.setVisible(True)
            self._btn_clear.setVisible(True)
            self._lbl_ab_meta.setVisible(False)
            self._col_a.setText("A · —")
            self._col_b.setText(f"B · {_fmt_t(cb)}")
            self._col_d.setText("Δ")
            self._last_show_hover = False
        else:
            self._lbl_dt.setText("点击波形放置 A / B 游标")
            self._lbl_freq.setVisible(False)
            self._btn_clear.setVisible(False)
            if hover_t is not None and _finite(hover_t):
                self._lbl_ab_meta.setText(f"当前光标 t = {_fmt_t(hover_t)}")
                self._lbl_ab_meta.setVisible(True)
                self._col_a.setText(f"光标 · {_fmt_t(hover_t)}")
            else:
                self._lbl_ab_meta.setVisible(False)
                self._col_a.setText("A")
            self._col_b.setText("B")
            self._col_d.setText("Δ")
            self._last_show_hover = (hover_t is not None and _finite(hover_t))

        if self.parentWidget() is not None and not self.isVisible():
            self._dirty = True
            return
        self._dirty = False
        self._apply_rows(self._last_payload)

    def _apply_rows(self, payload: dict) -> None:
        rows = list(payload.get("rows") or [])
        show_hover = bool(getattr(self, "_last_show_hover", False))
        show_c = bool(payload.get("single_enabled") and payload.get("cursor_c") is not None)
        keys = [str(r.get("key") or "") for r in rows if r.get("key")]
        if keys != self._row_order:
            self._rebuild_rows(keys)
        self._empty_lbl.setVisible(not keys)
        for item in rows:
            key = str(item.get("key") or "")
            widget = self._rows.get(key)
            if widget is not None:
                widget.update_row(item, show_hover=show_hover, show_c=show_c)

    def _rebuild_rows(self, keys: list[str]) -> None:
        for old in self._rows.values():
            self._body_layout.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        self._rows.clear()
        self._row_order = list(keys)
        for idx, key in enumerate(self._row_order):
            row = _CursorReadoutRow(key, self._body)
            row.hovered.connect(self.row_hovered.emit)
            row.context_menu_requested.connect(self.row_menu_requested.emit)
            # 插入到 empty_lbl 之后、stretch 之前
            self._body_layout.insertWidget(idx + 1, row)
            self._rows[key] = row

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.setStyleSheet(
            f"QWidget#cursorReadoutDrawer {{ background: {pal.surface}; }}"
            f"QFrame#cursorSummaryCard {{ background: {pal.surface_header}; "
            f"border: 1px solid {pal.border}; border-radius: 8px; }}"
            f"QLabel#cursorDtValue {{ color: {pal.text_primary}; font-size: 13px; font-weight: 700; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorFreqValue {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorAbMeta {{ color: {pal.text_secondary}; font-size: 11px; "
            f"font-family: {mono}; }}"
            f"QToolButton#cursorClearBtn {{ color: {pal.text_secondary}; background: transparent; "
            f"border: 1px solid {pal.border}; border-radius: 4px; padding: 1px 6px; font-size: 11px; }}"
            f"QToolButton#cursorClearBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; "
            f"border-color: {pal.border_hover}; }}"
            f"QFrame#cursorTableHeader {{ border-bottom: 1px solid {pal.border}; }}"
            f"QLabel#cursorColHeader {{ color: {pal.text_muted}; font-size: 10px; font-weight: 600; "
            f"font-family: {mono}; }}"
            f"QScrollArea#cursorTableScroll, QWidget#cursorTableBody {{ background: transparent; }}"
            f"QFrame#cursorReadoutRow {{ background: transparent; border-radius: 6px; "
            f"border-bottom: 1px solid {pal.border}; }}"
            f"QFrame#cursorReadoutRow:hover {{ background: {pal.row_hover}; }}"
            f"QLabel#cursorRowName {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
            f"QLabel#cursorRowUnit {{ color: {pal.text_muted}; font-size: 11px; }}"
            f"QLabel#cursorVal {{ color: {pal.text_secondary}; font-size: 11px; font-family: {mono}; }}"
            f"QLabel#cursorDelta {{ color: {pal.accent}; font-size: 11px; font-weight: 600; "
            f"font-family: {mono}; }}"
            f"QLabel#cursorEmptyLabel {{ color: {pal.text_muted}; font-size: 12px; padding: 24px 8px; }}"
        )
        if self._last_payload:
            self.update_data(self._last_payload)
