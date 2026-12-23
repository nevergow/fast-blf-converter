#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索工具窗口的承载与生命周期：停靠 / 浮窗 / 隐藏、几何记忆、波形联动。

控制器持有唯一的 :class:`EventSearchPanel`：关闭只是隐藏，条件与结果完整保留；
停靠与浮窗切换只是换承载容器（复用 ``ViewRefFloatingWindow``，与实时读数、图例的
弹出窗口体验一致）。与主窗口的联系仅有注入的回调。
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget

try:
    import event_search_logic as logic
    import theme_tokens
    from event_search_panel import EventSearchHost, EventSearchPanel
    from plot_view_panel_window import ViewRefFloatingWindow
except ImportError:
    from gui import event_search_logic as logic, theme_tokens
    from gui.event_search_panel import EventSearchHost, EventSearchPanel
    from gui.plot_view_panel_window import ViewRefFloatingWindow

PREF_KEY = "event_search"
MODE_HIDDEN, MODE_DOCK, MODE_FLOAT = "hidden", "dock", "float"
DEFAULT_DOCK_HEIGHT = 380
MIN_DOCK_HEIGHT = 150
GRIP_H = 5
COMPACT_H = 32


class DockHost(Protocol):
    """承载底部停靠区的工作区（``PreviewWorkspace``）需要提供的最小接口。"""

    def attach_bottom_dock(self, widget: QWidget) -> None: ...
    def bottom_dock_changed(self) -> None: ...
    def height(self) -> int: ...


class EventSearchWindow(ViewRefFloatingWindow):
    """事件检索浮窗：沿用通用浮窗的标题栏 / 置顶 / 缩放，放宽最大尺寸以适配多屏。"""

    MIN_WIDTH = 460
    MAX_WIDTH = 8192
    MIN_HEIGHT = 220
    MAX_HEIGHT = 8192

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, title_key="事件检索", default_width=880, default_height=520)
        self.setObjectName("viewStylePopover")
        # macOS 上 Tool 窗口默认随应用失焦而隐藏，长期分析时需要保持可见
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)

    def apply_saved_geometry(self, rect: QRect) -> None:
        self._expanded_width = max(self.MIN_WIDTH, rect.width())
        self._expanded_height = max(self.MIN_HEIGHT, rect.height())
        self._user_resized = True
        self._user_moved = True
        self.sync_hosted_size()
        self.setGeometry(QRect(rect.topLeft(), self.size()))

    def present(self) -> None:
        if not self._user_moved:
            self.sync_hosted_size()
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()


class _DockGrip(QFrame):
    """面板顶部的拖拽条：上下拖动调整停靠高度。"""

    dragged = Signal(int)  # 目标高度

    def __init__(self, owner: "_DockContainer") -> None:
        super().__init__(owner)
        self._owner = owner
        self._press_y = 0
        self._press_h = 0
        self.setObjectName("eventSearchGrip")
        self.setFixedHeight(GRIP_H)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setToolTip("")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._press_y = int(event.globalPosition().y())
        self._press_h = self._owner.height()
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.dragged.emit(self._press_h + self._press_y - int(event.globalPosition().y()))
            event.accept()


class _DockContainer(QWidget):
    height_changed = Signal()

    def __init__(self, panel: EventSearchPanel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventSearchDock")
        self.panel = panel
        self._height = DEFAULT_DOCK_HEIGHT
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.grip = _DockGrip(self)
        self.grip.dragged.connect(self.set_dock_height)
        lay.addWidget(self.grip)
        lay.addWidget(panel, 1)
        self.apply_height()

    def dock_height(self) -> int:
        return self._height

    def minimum_usable_height(self) -> int:
        # 面板内容（条件区 + 至少几行结果 + 底部操作条）所需高度，留一行余量
        # 给随范围变化的提示文案换行；低于它时表单 / 底部按钮会被裁切。
        return GRIP_H + max(COMPACT_H, self.panel.minimumSizeHint().height()) + 16

    def set_dock_height(self, value: int) -> None:
        floor = max(MIN_DOCK_HEIGHT, self.minimum_usable_height())
        limit = max(floor, int((self.parentWidget().height() if self.parentWidget() else 900) * 0.7))
        self._height = max(floor, min(limit, int(value)))
        self.apply_height()
        self.height_changed.emit()

    def apply_height(self) -> None:
        compact = self.panel.is_collapsed()
        self.grip.setVisible(not compact)
        if compact:
            self.setFixedHeight(COMPACT_H)
            return
        self._height = max(self._height, self.minimum_usable_height())
        self.setFixedHeight(self._height)


class EventSearchController(QObject):
    mode_changed = Signal(str)

    def __init__(
        self,
        host: EventSearchHost,
        dock_host: DockHost,
        window_parent: QWidget,
        *,
        locate: Callable[[float, float, float], bool],
        highlight: Callable[[float | None, float | None], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._dock_host = dock_host
        self._window_parent = window_parent
        self._locate = locate
        self._highlight = highlight
        self._mode = MODE_HIDDEN
        self._last_mode = MODE_DOCK
        self._panel: EventSearchPanel | None = None
        self._container: _DockContainer | None = None
        self._window: EventSearchWindow | None = None
        self._prefs: dict[str, Any] = self._load_prefs()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.save_prefs)
        self._last_mode = MODE_FLOAT if self._prefs.get("mode") == MODE_FLOAT else MODE_DOCK

    # ------------------------------------------------------------ 查询 --
    def mode(self) -> str:
        return self._mode

    def panel(self) -> EventSearchPanel | None:
        return self._panel

    def window(self) -> EventSearchWindow | None:
        return self._window

    def is_visible(self) -> bool:
        return self._mode != MODE_HIDDEN

    # ------------------------------------------------------------ 构建 --
    @staticmethod
    def _load_prefs() -> dict[str, Any]:
        raw = theme_tokens.load_ui_prefs().get(PREF_KEY)
        return dict(raw) if isinstance(raw, dict) else {}

    def _ensure_panel(self) -> EventSearchPanel:
        if self._panel is not None:
            return self._panel
        panel = EventSearchPanel(self._host)
        panel.bind_session()
        panel.event_highlighted.connect(self._on_highlighted)
        panel.event_activated.connect(self._on_activated)
        panel.highlight_cleared.connect(lambda: self._highlight(None, None))
        panel.dock_toggle_requested.connect(self.toggle_dock_float)
        panel.close_requested.connect(self.hide_panel)
        panel.collapse_toggled.connect(lambda _c: self._after_collapse())
        panel.state_changed.connect(self._save_timer.start)
        self._panel = panel
        panel.restore_state(self._prefs.get("panel"))
        self._container = _DockContainer(panel)
        height = self._prefs.get("dock_height")
        if isinstance(height, (int, float)):
            self._container._height = max(MIN_DOCK_HEIGHT, int(height))
            self._container.apply_height()
        self._container.height_changed.connect(self._on_dock_resized)
        self._container.hide()
        self._dock_host.attach_bottom_dock(self._container)
        return panel

    def _ensure_window(self) -> EventSearchWindow:
        if self._window is None:
            win = EventSearchWindow(self._window_parent)
            win.btn_close.clicked.connect(self.hide_panel)
            win.stay_on_top_changed.connect(lambda _on: self._save_timer.start())
            win.installEventFilter(self)
            stay = bool(self._prefs.get("stay_on_top", False))
            if stay:
                win.set_stay_on_top(True)
            self._window = win
        return self._window

    # ------------------------------------------------------------ 显示 / 隐藏 --
    def show_panel(self, mode: str | None = None) -> EventSearchPanel:
        """打开（或聚焦）事件检索；缺省沿用上次的停靠 / 浮窗形态。"""
        panel = self._ensure_panel()
        panel.on_session_changed()
        target = mode or (self._mode if self._mode != MODE_HIDDEN else self._last_mode)
        if target == MODE_FLOAT:
            self._show_float(panel)
        else:
            self._show_dock(panel)
        return panel

    def _show_dock(self, panel: EventSearchPanel) -> None:
        container = self._container
        assert container is not None
        if self._window is not None and self._window.isVisible():
            self._window.hide()
        panel.set_floating(False)
        if panel.parentWidget() is not container:
            panel.setParent(container)
            container.layout().addWidget(panel, 1)
        panel.show()
        container.apply_height()
        container.show()
        self._set_mode(MODE_DOCK)
        self._dock_host.bottom_dock_changed()

    def _show_float(self, panel: EventSearchPanel) -> None:
        win = self._ensure_window()
        if self._container is not None:
            self._container.hide()
        panel.set_floating(True)
        win.host_widget(panel)
        panel.show()
        rect = self._saved_float_rect()
        if rect is not None:
            win.apply_saved_geometry(rect)
        else:
            anchor = self._window_parent.mapToGlobal(
                QPoint(self._window_parent.width() // 2, self._window_parent.height() - 40)
            )
            win.show_above(anchor)
        win.present()
        self._set_mode(MODE_FLOAT)
        self._dock_host.bottom_dock_changed()

    def hide_panel(self) -> None:
        """关闭：只隐藏容器，条件、结果、历史全部保留。"""
        if self._mode == MODE_HIDDEN:
            return
        self.save_prefs()
        if self._window is not None and self._window.isVisible():
            self._window.hide()
        if self._container is not None:
            self._container.hide()
        self._set_mode(MODE_HIDDEN)
        self._dock_host.bottom_dock_changed()

    def toggle(self) -> None:
        if self._mode == MODE_HIDDEN:
            self.show_panel()
        else:
            self.hide_panel()

    def open_from_menu(self) -> None:
        """菜单入口：浮窗被遮挡时置前，只有已在前台时才再次触发收起。

        单独一个 ``toggle`` 无法区分“工具窗在最前面，用户想关掉”和“它只是
        被别的窗口盖住了，用户想把它叫回来”。菜单动作在浮窗可见但非活动窗时
        只做 raise/activate；停靠形态或已经在前台的浮窗仍按菜单开关收起。
        """
        if self._mode == MODE_FLOAT and self._window is not None and self._window.isVisible():
            if not self._window.isActiveWindow():
                self._window.present()
                return
        if self._mode == MODE_HIDDEN:
            self.show_panel()
        else:
            self.hide_panel()

    def toggle_dock_float(self) -> None:
        if self._mode == MODE_FLOAT:
            self.show_panel(MODE_DOCK)
        else:
            self.show_panel(MODE_FLOAT)

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        if mode != MODE_HIDDEN:
            self._last_mode = mode
        self._save_timer.start()
        self.mode_changed.emit(mode)

    def _after_collapse(self) -> None:
        if self._container is not None and self._mode == MODE_DOCK:
            self._container.apply_height()
            self._dock_host.bottom_dock_changed()

    def _on_dock_resized(self) -> None:
        self._dock_host.bottom_dock_changed()
        self._save_timer.start()

    # ------------------------------------------------------------ 波形联动 --
    def _on_highlighted(self, event: dict[str, Any]) -> None:
        self._highlight(logic.event_start(event), logic.event_end(event))

    def _on_activated(self, event: dict[str, Any]) -> None:
        panel = self._panel
        context = panel.context_seconds() if panel is not None else logic.DEFAULT_CONTEXT_S
        self._locate(logic.event_start(event), logic.event_end(event), context)

    def navigate(self, step: int) -> bool:
        panel = self.show_panel() if self._mode == MODE_HIDDEN else self._ensure_panel()
        return panel.navigate(step)

    def on_session_changed(self) -> None:
        if self._panel is not None and self._panel.on_session_changed():
            self._highlight(None, None)

    def apply_theme(self) -> None:
        if self._panel is not None:
            self._panel.apply_theme()
        if self._window is not None:
            self._window.apply_theme()

    def apply_language(self) -> None:
        if self._panel is not None:
            self._panel.retranslate()
        if self._window is not None:
            self._window.apply_theme()

    # ------------------------------------------------------------ 几何 / 偏好 --
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._window and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            if self._mode == MODE_FLOAT:
                self._save_timer.start()
        return False

    def _current_float_rect(self) -> dict[str, Any] | None:
        win = self._window
        if win is None:
            return None
        geo = win.geometry()
        screen = win.screen()
        return {
            "x": geo.x(), "y": geo.y(), "w": geo.width(), "h": geo.height(),
            "screen": screen.name() if screen is not None else "",
        }

    def _saved_float_rect(self) -> QRect | None:
        raw = self._prefs.get("float")
        if not isinstance(raw, dict):
            return None
        try:
            rect = QRect(int(raw["x"]), int(raw["y"]), int(raw["w"]), int(raw["h"]))
        except (KeyError, TypeError, ValueError):
            return None
        return self.fit_rect_to_screens(rect, str(raw.get("screen") or ""))

    @staticmethod
    def fit_rect_to_screens(rect: QRect, screen_name: str = "") -> QRect:
        """保证窗口仍落在某块现有屏幕内（副屏被拔掉后回到主屏），并夹紧尺寸。"""
        screens = QGuiApplication.screens()
        target = None
        for screen in screens:
            if screen.availableGeometry().contains(rect.center()):
                target = screen
                break
        if target is None:
            named = [s for s in screens if screen_name and s.name() == screen_name]
            target = named[0] if named else (QApplication.primaryScreen() or (screens[0] if screens else None))
            if target is None:
                return rect
            avail = target.availableGeometry()
            rect = QRect(avail.center() - QPoint(rect.width() // 2, rect.height() // 2), rect.size())
        avail = target.availableGeometry()
        w, h = min(rect.width(), avail.width()), min(rect.height(), avail.height())
        x = max(avail.left(), min(rect.x(), avail.right() - w + 1))
        y = max(avail.top(), min(rect.y(), avail.bottom() - h + 1))
        return QRect(x, y, w, h)

    def save_prefs(self) -> None:
        data: dict[str, Any] = dict(self._prefs)
        data["mode"] = self._last_mode
        if self._container is not None:
            data["dock_height"] = self._container.dock_height()
        float_rect = self._current_float_rect()
        if float_rect is not None and (self._mode == MODE_FLOAT or "float" not in data):
            data["float"] = float_rect
        if self._window is not None:
            data["stay_on_top"] = self._window.is_stay_on_top()
        if self._panel is not None:
            data["panel"] = self._panel.state()
        self._prefs = data
        theme_tokens.save_ui_prefs({PREF_KEY: data})

    def shutdown(self) -> None:
        self._save_timer.stop()
        if self._panel is not None:
            self.save_prefs()
            self._panel.runner.cancel()
        if self._window is not None:
            self._window.hide()


__all__ = [
    "EventSearchController", "EventSearchWindow", "MODE_DOCK", "MODE_FLOAT", "MODE_HIDDEN",
]
