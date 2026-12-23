"""「其他数据」与「DBC 信号」标题栏统一的一键全部折叠 / 展开按钮。

独立子模块：标题栏左侧的整个分组折叠箭头由 ``sectionCollapseBtn`` 负责；
这里的紧凑图标按钮只控制 *子项*（其他数据：每个文件的信号清单；DBC 信号树：
每个文件 / 报文节点）的展开状态，两栏复用同一工厂与状态同步逻辑，保证样式、
尺寸和位置完全一致。
"""
from __future__ import annotations

from PySide6.QtCore import QModelIndex, QSize, Qt
from PySide6.QtWidgets import QToolButton

try:
    from gui import icons as ui_icons
except ImportError:  # pragma: no cover - 作为顶层模块导入
    import icons as ui_icons  # type: ignore

TOOLTIP_COLLAPSE_ALL = "全部折叠"
TOOLTIP_EXPAND_ALL = "全部展开"
BUTTON_SIZE = 26
ICON_SIZE = 14


def make_expand_toggle(parent) -> QToolButton:
    """创建一个与标题栏「···」同款的紧凑图标按钮（初始禁用，状态随后同步）。"""
    btn = QToolButton(parent)
    btn.setObjectName("panelActionBtn")
    btn.setFixedSize(BUTTON_SIZE, BUTTON_SIZE)
    btn.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setAutoRaise(True)
    btn.setEnabled(False)
    set_expand_toggle_state(btn, all_expanded=False, enabled=False)
    return btn


def set_expand_toggle_state(btn: QToolButton, all_expanded: bool, *, enabled: bool = True) -> None:
    """按“当前是否所有子项都已展开”切换图标与 tooltip。"""
    tip = TOOLTIP_COLLAPSE_ALL if all_expanded else TOOLTIP_EXPAND_ALL
    btn.setIcon(ui_icons.icon("collapse-all" if all_expanded else "expand-all", size=ICON_SIZE))
    btn.setToolTip(tip)
    btn.setAccessibleName(tip)
    btn.setAccessibleDescription(tip)
    btn.setProperty("allExpanded", bool(all_expanded))
    btn.setEnabled(bool(enabled))


def proxy_tree_all_expanded(view) -> bool:
    """视图（含代理模型）里存在可展开子项且它们全部处于展开状态时返回 True。"""
    model = view.model()
    if model is None or model.rowCount() == 0:
        return False
    any_expandable = False

    def _walk(parent: QModelIndex) -> bool:
        nonlocal any_expandable
        for row in range(model.rowCount(parent)):
            idx = model.index(row, 0, parent)
            if not idx.isValid():
                continue
            if model.rowCount(idx) > 0:
                any_expandable = True
                if not view.isExpanded(idx):
                    return False
                if not _walk(idx):
                    return False
        return True

    result = _walk(QModelIndex())
    return bool(any_expandable and result)


__all__ = [
    "BUTTON_SIZE",
    "ICON_SIZE",
    "TOOLTIP_COLLAPSE_ALL",
    "TOOLTIP_EXPAND_ALL",
    "make_expand_toggle",
    "proxy_tree_all_expanded",
    "set_expand_toggle_state",
]
