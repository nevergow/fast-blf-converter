#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器式多标签页波形视图（共享 PlotSession + 按当前标签页懒加载金字塔）。

设计要点：
* 每个标签页是一份轻量 :class:`ViewTabState`（名称、已选信号列表与顺序、样式/配色、
  参考线、共轴分组、单位覆盖、X-Y 设置、时间/Y 视窗等），不持有独立数据源或独立会话；
* 所有标签页共享同一份 BLF + DBC 与 ``PlotSession`` 磁盘帧缓存，切换标签页时零重新解析；
* 支持双击改名、拖拽排序、``+`` 新建、右键「复制 / 关闭其他」、时间轴独立/联动开关，
  以及完整随预设和 ``last_workspace.v1`` 持久化。
"""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass, field

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QMenu,
    QSizePolicy,
    QTabBar,
    QToolButton,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore


def _new_tab_id() -> str:
    return f"tab_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


@dataclass
class ViewTabState:
    """单个波形视图标签页的完整可序列化状态。"""

    id: str = field(default_factory=_new_tab_id)
    title: str = "视图 1"
    selected_keys: list[str] = field(default_factory=list)
    pre_load_visible: dict[str, bool] = field(default_factory=dict)
    plot_settings: dict = field(default_factory=dict)
    viewport: list[float] | None = None
    y_overrides: dict[str, list[float]] = field(default_factory=dict)
    x_mode: str = "time"
    xy_x_key: str | None = None
    xy_y_keys: list[str] = field(default_factory=list)
    xy_align: str = "zoh"
    xy_style: str = "scatter"

    def to_dict(self) -> dict:
        data: dict = {
            "id": self.id,
            "title": self.title,
            "selected_keys": list(self.selected_keys),
            "pre_load_visible": {str(k): bool(v) for k, v in self.pre_load_visible.items()},
            "plot_settings": copy.deepcopy(self.plot_settings),
            "x_mode": self.x_mode if self.x_mode in ("time", "xy") else "time",
            "xy_align": self.xy_align,
            "xy_style": self.xy_style,
        }
        if self.xy_x_key:
            data["xy_x_key"] = self.xy_x_key
        if self.xy_y_keys:
            data["xy_y_keys"] = list(dict.fromkeys(str(k) for k in self.xy_y_keys if k))
        if self.viewport and len(self.viewport) == 2:
            data["viewport"] = [float(self.viewport[0]), float(self.viewport[1])]
        if self.y_overrides:
            data["y_overrides"] = {
                str(k): [float(v[0]), float(v[1])]
                for k, v in self.y_overrides.items()
                if isinstance(v, (list, tuple)) and len(v) == 2
            }
        return data

    @classmethod
    def from_dict(cls, raw: dict, *, fallback_title: str = "视图 1") -> ViewTabState:
        if not isinstance(raw, dict):
            return cls(title=fallback_title)
        title = str(raw.get("title") or "").strip() or fallback_title
        sel_keys = [str(k) for k in (raw.get("selected_keys") or []) if isinstance(k, str) and k]
        pre_vis_raw = raw.get("pre_load_visible")
        pre_vis = (
            {str(k): bool(v) for k, v in pre_vis_raw.items() if isinstance(k, str) and k}
            if isinstance(pre_vis_raw, dict)
            else {}
        )
        ps = copy.deepcopy(raw.get("plot_settings")) if isinstance(raw.get("plot_settings"), dict) else {}
        vp_raw = raw.get("viewport")
        vp = None
        if isinstance(vp_raw, (list, tuple)) and len(vp_raw) == 2:
            try:
                t0, t1 = float(vp_raw[0]), float(vp_raw[1])
                if t1 > t0:
                    vp = [t0, t1]
            except (TypeError, ValueError):
                vp = None
        yov_raw = raw.get("y_overrides")
        yov: dict[str, list[float]] = {}
        if isinstance(yov_raw, dict):
            for k, v in yov_raw.items():
                if isinstance(k, str) and isinstance(v, (list, tuple)) and len(v) == 2:
                    try:
                        lo, hi = float(v[0]), float(v[1])
                        if hi > lo:
                            yov[k] = [lo, hi]
                    except (TypeError, ValueError):
                        pass
        return cls(
            id=str(raw.get("id") or _new_tab_id()),
            title=title,
            selected_keys=list(dict.fromkeys(sel_keys)),
            pre_load_visible=pre_vis,
            plot_settings=ps,
            viewport=vp,
            y_overrides=yov,
            x_mode="xy" if str(raw.get("x_mode") or "time") == "xy" else "time",
            xy_x_key=str(raw["xy_x_key"]) if raw.get("xy_x_key") else None,
            xy_y_keys=[
                str(k) for k in (raw.get("xy_y_keys") or [])
                if isinstance(k, str) and k
            ],
            xy_align="linear" if str(raw.get("xy_align") or "zoh") == "linear" else "zoh",
            xy_style="line" if str(raw.get("xy_style") or "scatter") == "line" else "scatter",
        )

    def clone(self, new_title: str) -> ViewTabState:
        return ViewTabState(
            id=_new_tab_id(),
            title=str(new_title or f"{self.title} 副本"),
            selected_keys=list(self.selected_keys),
            pre_load_visible=dict(self.pre_load_visible),
            plot_settings=copy.deepcopy(self.plot_settings),
            viewport=list(self.viewport) if self.viewport else None,
            y_overrides={k: list(v) for k, v in self.y_overrides.items()},
            x_mode=self.x_mode,
            xy_x_key=self.xy_x_key,
            xy_align=self.xy_align,
            xy_style=self.xy_style,
        )


def selection_dict_from_keys(keys: list[str] | set[str]) -> dict[str, dict[str, list[str]]]:
    """将 ``ch{ch}/{msg}/{sig}`` 列表转换回内核 ``selected`` 嵌套字典（自动忽略 ``calc/`` 计算信号）。"""
    out: dict[str, dict[str, list[str]]] = {}
    for raw_key in keys:
        k = str(raw_key or "")
        if not k.startswith("ch"):
            continue
        parts = k.split("/", 2)
        if len(parts) != 3:
            continue
        ch_part, msg, sig = parts
        ch_num = ch_part[2:]
        if not ch_num.isdigit() or not msg or not sig:
            continue
        sigs = out.setdefault(ch_num, {}).setdefault(msg, [])
        if sig not in sigs:
            sigs.append(sig)
    return out


class _BrowserTabBar(QTabBar):
    """支持双击改名与右键菜单的浏览器风格标签栏。"""

    rename_requested = Signal(int, str)
    duplicate_requested = Signal(int)
    close_others_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("viewTabBarInner")
        self.setMovable(True)
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setUsesScrollButtons(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def tabSizeHint(self, index: int) -> QSize:  # noqa: N802
        sz = super().tabSizeHint(index)
        text = self.tabText(index)
        fm = self.fontMetrics()
        extra = 24 if self.tabButton(index, QTabBar.ButtonPosition.RightSide) is not None else 4
        w = max(sz.width(), fm.horizontalAdvance(text) + 26 + extra)
        return QSize(min(220, max(76, w)), sz.height())

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        idx = self.tabAt(event.position().toPoint())
        if idx >= 0:
            self._prompt_rename(idx)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _prompt_rename(self, index: int) -> None:
        if not (0 <= index < self.count()):
            return
        cur = self.tabText(index)
        new_name, ok = QInputDialog.getText(
            self, "重命名视图标签页", "输入新的标签页名称：", text=cur
        )
        cleaned = str(new_name or "").strip()
        if ok and cleaned and cleaned != cur:
            self.rename_requested.emit(index, cleaned)

    def _on_context_menu(self, pos: QPoint) -> None:
        idx = self.tabAt(pos)
        if idx < 0:
            return
        menu = QMenu(self)
        act_rename = menu.addAction("重命名标签页…")
        act_dup = menu.addAction("复制标签页")
        menu.addSeparator()
        act_close = menu.addAction("关闭标签页")
        act_close.setEnabled(self.count() > 1)
        act_close_others = menu.addAction("关闭其他标签页")
        act_close_others.setEnabled(self.count() > 1)
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is act_rename:
            self._prompt_rename(idx)
        elif chosen is act_dup:
            self.duplicate_requested.emit(idx)
        elif chosen is act_close and self.count() > 1:
            self.tabCloseRequested.emit(idx)
        elif chosen is act_close_others and self.count() > 1:
            self.close_others_requested.emit(idx)


class ViewTabStrip(QFrame):
    """预览工作区顶部的多标签页条（标签栏 + ``+`` 新建 + 「时间轴联动」开关）。"""

    current_changed = Signal(int)
    new_tab_requested = Signal()
    close_tab_requested = Signal(int)
    close_other_tabs_requested = Signal(int)
    duplicate_tab_requested = Signal(int)
    rename_tab_requested = Signal(int, str)
    tab_moved = Signal(int, int)
    link_time_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("viewTabStrip")
        self.setFixedHeight(34)
        self._guard = False

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)

        self._tab_well = QFrame(self)
        self._tab_well.setObjectName("viewTabWell")
        well_row = QHBoxLayout(self._tab_well)
        well_row.setContentsMargins(3, 3, 3, 3)
        well_row.setSpacing(2)

        self.tab_bar = _BrowserTabBar(self._tab_well)
        self.tab_bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tab_bar.setExpanding(False)
        self.tab_bar.currentChanged.connect(self._on_current_changed)
        self.tab_bar.tabCloseRequested.connect(self.close_tab_requested.emit)
        self.tab_bar.tabMoved.connect(self._on_tab_moved)
        self.tab_bar.rename_requested.connect(self.rename_tab_requested.emit)
        self.tab_bar.duplicate_requested.connect(self.duplicate_tab_requested.emit)
        self.tab_bar.close_others_requested.connect(self.close_other_tabs_requested.emit)
        well_row.addWidget(self.tab_bar, 0)

        self.btn_new_tab = QToolButton(self._tab_well)
        self.btn_new_tab.setObjectName("viewTabAddBtn")
        self.btn_new_tab.setIcon(ui_icons.icon("plus", size=13))
        self.btn_new_tab.setIconSize(QSize(13, 13))
        self.btn_new_tab.setFixedSize(24, 24)
        self.btn_new_tab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_tab.setToolTip("新建视图（Ctrl+T）")
        self.btn_new_tab.clicked.connect(self.new_tab_requested.emit)
        well_row.addWidget(self.btn_new_tab, 0, Qt.AlignmentFlag.AlignVCenter)

        row.addWidget(self._tab_well, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_link_time = QToolButton(self)
        self.btn_link_time.setObjectName("viewTabLinkBtn")
        self.btn_link_time.setIcon(ui_icons.icon("link", size=14))
        self.btn_link_time.setIconSize(QSize(14, 14))
        self.btn_link_time.setCheckable(True)
        self.btn_link_time.setChecked(False)
        self.btn_link_time.setFixedSize(28, 28)
        self.btn_link_time.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_link_time.setToolTip("时间轴联动：切换视图时同步时间窗口")
        self.btn_link_time.toggled.connect(self._on_link_toggled)
        row.addWidget(self.btn_link_time, 0, Qt.AlignmentFlag.AlignVCenter)

        self.apply_theme()

    def _sync_close_buttons(self) -> None:
        """为多标签页挂载清爽自定义矢量关闭按钮，彻底消除平台原生红/灰方块。"""
        count = self.tab_bar.count()
        show_close = count > 1
        pal = theme_tokens.current()
        for idx in range(count):
            if show_close:
                btn = QToolButton(self.tab_bar)
                btn.setObjectName("viewTabCloseBtn")
                btn.setIcon(ui_icons.icon("x", size=10, color=pal.text_muted))
                btn.setIconSize(QSize(10, 10))
                btn.setFixedSize(16, 16)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip("关闭此视图")
                btn.clicked.connect(lambda _c=False, b=btn: self._on_custom_close_clicked(b))
                self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, btn)
            else:
                self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, None)
        self.tab_bar.updateGeometry()
        self._tab_well.updateGeometry()
        self.updateGeometry()

    def _on_custom_close_clicked(self, btn: QToolButton) -> None:
        for idx in range(self.tab_bar.count()):
            if self.tab_bar.tabButton(idx, QTabBar.ButtonPosition.RightSide) is btn:
                self.close_tab_requested.emit(idx)
                return

    def set_tabs(self, titles: list[str], active_index: int) -> None:
        self._guard = True
        try:
            normalized = [str(t or f"视图 {idx + 1}") for idx, t in enumerate(titles)]
            same = (
                self.tab_bar.count() == len(normalized)
                and all(self.tab_bar.tabText(i) == normalized[i] for i in range(len(normalized)))
            )
            if not same:
                while self.tab_bar.count() > 0:
                    self.tab_bar.removeTab(0)
                for idx, title in enumerate(normalized):
                    self.tab_bar.addTab(title)
                    self.tab_bar.setTabToolTip(
                        idx, f"{title}（双击改名 · 拖动排序 · 右键复制/关闭）"
                    )
                self.tab_bar.setTabsClosable(False)
                self._sync_close_buttons()
            if normalized:
                target = max(0, min(active_index, len(normalized) - 1))
                if self.tab_bar.currentIndex() != target:
                    self.tab_bar.setCurrentIndex(target)
        finally:
            self._guard = False

    def set_current_index(self, active_index: int) -> None:
        count = self.tab_bar.count()
        if count <= 0:
            return
        target = max(0, min(int(active_index), count - 1))
        if self.tab_bar.currentIndex() == target:
            return
        self._guard = True
        try:
            self.tab_bar.setCurrentIndex(target)
        finally:
            self._guard = False

    def remove_tab(self, index: int, active_index: int) -> None:
        if not (0 <= index < self.tab_bar.count()):
            return
        self._guard = True
        try:
            self.tab_bar.removeTab(index)
            count = self.tab_bar.count()
            self.tab_bar.setTabsClosable(False)
            self._sync_close_buttons()
            if count > 0:
                target = max(0, min(int(active_index), count - 1))
                if self.tab_bar.currentIndex() != target:
                    self.tab_bar.setCurrentIndex(target)
        finally:
            self._guard = False

    def set_tab_title(self, index: int, title: str) -> None:
        if 0 <= index < self.tab_bar.count():
            self.tab_bar.setTabText(index, str(title))
            self.tab_bar.setTabToolTip(
                index, f"{title}（双击改名 · 拖动排序 · 右键复制/关闭）"
            )

    def _on_link_toggled(self, checked: bool) -> None:
        pal = theme_tokens.current()
        self.btn_link_time.setIcon(
            ui_icons.icon("link", size=14, color=pal.accent_soft_text if checked else None)
        )
        if not self._guard:
            self.link_time_toggled.emit(bool(checked))

    def set_link_time(self, linked: bool) -> None:
        self._guard = True
        try:
            self.btn_link_time.setChecked(bool(linked))
            pal = theme_tokens.current()
            self.btn_link_time.setIcon(
                ui_icons.icon("link", size=14, color=pal.accent_soft_text if linked else None)
            )
        finally:
            self._guard = False

    def _on_current_changed(self, index: int) -> None:
        if not self._guard and index >= 0:
            self.current_changed.emit(int(index))

    def _on_tab_moved(self, from_idx: int, to_idx: int) -> None:
        if not self._guard:
            self.tab_moved.emit(int(from_idx), int(to_idx))

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        well_bg = "#E7E4DC" if is_light else "#121210"
        tab_idle_bg = "rgba(255, 255, 255, 0.42)" if is_light else "rgba(255, 255, 255, 0.035)"
        tab_idle_bd = "#DCD8CE" if is_light else "#262522"
        tab_sel_bg = pal.surface if is_light else "#282724"
        tab_sel_bd = "#C8C3B8" if is_light else "#46433D"
        self.btn_new_tab.setIcon(ui_icons.icon("plus", size=13))
        self.btn_link_time.setIcon(
            ui_icons.icon(
                "link",
                size=14,
                color=pal.accent_soft_text if self.btn_link_time.isChecked() else None,
            )
        )
        self.setStyleSheet(
            f"QFrame#viewTabStrip {{ background: transparent; border: none; }}"
            f"QFrame#viewTabWell {{ background: {well_bg}; border: 1px solid {pal.border}; "
            f"border-radius: 8px; }}"
            f"QTabBar#viewTabBarInner {{ background: transparent; border: none; }}"
            f"QTabBar#viewTabBarInner::tab {{ background: {tab_idle_bg}; color: {pal.text_secondary}; "
            f"border: 1px solid {tab_idle_bd}; border-radius: 6px; "
            f"padding: 3px 10px 3px 11px; margin-right: 3px; font-size: 12px; "
            f"min-width: 72px; max-width: 210px; }}"
            f"QTabBar#viewTabBarInner::tab:hover {{ background: {pal.hover}; "
            f"color: {pal.text_primary}; border-color: {pal.border_hover}; }}"
            f"QTabBar#viewTabBarInner::tab:selected {{ background: {tab_sel_bg}; "
            f"color: {pal.text_primary}; border: 1px solid {tab_sel_bd}; "
            f"border-bottom: 2px solid {pal.accent}; font-weight: 600; }}"
            f"QToolButton#viewTabCloseBtn {{ background: transparent; border: none; "
            f"border-radius: 4px; padding: 0px; margin-left: 2px; }}"
            f"QToolButton#viewTabCloseBtn:hover {{ background: {pal.hover}; }}"
            f"QToolButton#viewTabAddBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: 1px solid transparent; border-radius: 5px; }}"
            f"QToolButton#viewTabAddBtn:hover {{ background: {pal.surface}; color: {pal.text_primary}; "
            f"border-color: {pal.border}; }}"
            f"QToolButton#viewTabLinkBtn {{ background: transparent; color: {pal.text_muted}; "
            f"border: 1px solid transparent; border-radius: 7px; }}"
            f"QToolButton#viewTabLinkBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; "
            f"border-color: {pal.border}; }}"
            f"QToolButton#viewTabLinkBtn:checked {{ background: {pal.accent_soft_bg}; "
            f"color: {pal.accent_soft_text}; border-color: {pal.accent_soft_border}; }}"
        )
        if self.tab_bar.count() > 1:
            self._sync_close_buttons()
