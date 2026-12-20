"""Shared DBC filter mode and wiring for the two sets of filter chips."""
from __future__ import annotations

from enum import Enum, auto
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSignalBlocker
from PySide6.QtWidgets import QToolButton

try:
    import i18n
except ImportError:
    from gui import i18n

if TYPE_CHECKING:
    try:
        from signal_tree import SignalFilterProxy
    except ImportError:
        from gui.signal_tree import SignalFilterProxy


class DbcFilterMode(Enum):
    ALL = auto()
    HAS_DATA = auto()
    SELECTED = auto()


HAS_DATA_TOOLTIP = "仅显示当前日志中有实际帧数据的信号"


class DbcFilterButton(QToolButton):
    def nextCheckState(self) -> None:  # noqa: N802
        # Like a radio button on click, without blocking programmatic setChecked(False).
        self.setChecked(True)


class DbcFilterControls(QObject):
    def __init__(self, proxy: SignalFilterProxy,
                 *groups: tuple[DbcFilterButton, DbcFilterButton, DbcFilterButton]) -> None:
        super().__init__(proxy)
        self._proxy = proxy
        self._groups = [dict(zip(DbcFilterMode, buttons, strict=True)) for buttons in groups]
        for group in self._groups:
            group[DbcFilterMode.HAS_DATA].setToolTip(HAS_DATA_TOOLTIP)
            for mode, button in group.items():
                button.toggled.connect(partial(self._on_toggled, mode))
        proxy.filter_mode_changed.connect(self._sync_buttons)
        self._sync_buttons(proxy.filter_mode)

    def _on_toggled(self, mode: DbcFilterMode, checked: bool) -> None:
        if checked:
            self._proxy.set_filter_mode(mode)
        elif mode is DbcFilterMode.ALL:
            self._sync_buttons(self._proxy.filter_mode)
        elif self._proxy.filter_mode is mode:
            self._proxy.set_filter_mode(DbcFilterMode.ALL)

    def _sync_buttons(self, active: DbcFilterMode) -> None:
        for group in self._groups:
            for mode, button in group.items():
                with QSignalBlocker(button):
                    button.setChecked(mode is active)

    def set_selected_count(self, count: int) -> None:
        for group in self._groups:
            i18n.set_text(group[DbcFilterMode.SELECTED], f"已选 · {count}")
