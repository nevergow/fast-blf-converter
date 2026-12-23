#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索面板的顶栏与底栏控件。

把两块只负责「显示 + 发信号」的 chrome 从 ``EventSearchPanel`` 中拆出，
面板保留查询、结果与状态机，chrome 不直接依赖面板内部状态：文案刷新由面板
把折叠 / 浮窗标志显式传入。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton,
)

try:
    import event_search_logic as logic
    import event_search_strings  # noqa: F401  # 注册英文词条
    import i18n
    import icons as ui_icons
except ImportError:
    from gui import event_search_logic as logic, event_search_strings, i18n, icons as ui_icons


class EventSearchHeader(QFrame):
    """顶栏：标题 / 折叠、摘要、上下导航、条件折叠、弹出停靠、关闭。"""

    collapse_toggled = Signal(bool)        # True = 展开
    conditions_toggled = Signal(bool)      # False = 收起条件区
    previous_requested = Signal()
    next_requested = Signal()
    dock_toggle_requested = Signal()
    close_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("eventSearchBar")
        self.setFixedHeight(32)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 6, 0)
        lay.setSpacing(4)

        self.btn_collapse = QToolButton(self)
        self.btn_collapse.setObjectName("eventSearchToggle")
        self.btn_collapse.setCheckable(True)
        self.btn_collapse.setChecked(True)
        self.btn_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_collapse.toggled.connect(self.collapse_toggled)
        lay.addWidget(self.btn_collapse)

        self.summary = QLabel(self)
        self.summary.setObjectName("eventSearchSummary")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        lay.addWidget(self.summary, 1)

        self.btn_prev = QToolButton(self)
        self.btn_prev.setObjectName("eventSearchNav")
        self.btn_prev.setText("◀")
        self.btn_prev.clicked.connect(self.previous_requested)
        self.nav_label = QLabel("–", self)
        self.nav_label.setObjectName("eventSearchNavLabel")
        self.nav_label.setMinimumWidth(56)
        self.nav_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.btn_next = QToolButton(self)
        self.btn_next.setObjectName("eventSearchNav")
        self.btn_next.setText("▶")
        self.btn_next.clicked.connect(self.next_requested)
        for w in (self.btn_prev, self.nav_label, self.btn_next):
            lay.addWidget(w)

        self.btn_cond = QToolButton(self)
        self.btn_cond.setObjectName("eventSearchCondToggle")
        self.btn_cond.setCheckable(True)
        self.btn_cond.setChecked(True)
        self.btn_cond.toggled.connect(self.conditions_toggled)
        lay.addWidget(self.btn_cond)

        self.btn_dock = QToolButton(self)
        self.btn_dock.setObjectName("eventSearchDock")
        self.btn_dock.setFixedSize(24, 24)
        self.btn_dock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dock.clicked.connect(self.dock_toggle_requested)
        lay.addWidget(self.btn_dock)

        self.btn_close = QToolButton(self)
        self.btn_close.setObjectName("eventSearchClose")
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close_requested)
        lay.addWidget(self.btn_close)

    def retranslate(self, *, conditions_collapsed: bool, floating: bool) -> None:
        self.btn_collapse.setText(i18n.tr("事件检索"))
        self.btn_collapse.setToolTip(i18n.tr("折叠为紧凑模式 / 展开"))
        self.btn_prev.setToolTip(i18n.tr("上一事件 (Shift+F3)"))
        self.btn_next.setToolTip(i18n.tr("下一事件 (F3)"))
        self.btn_cond.setText(i18n.tr("条件 ▴") if not conditions_collapsed else i18n.tr("条件 ▾"))
        self.btn_cond.setToolTip(i18n.tr("折叠 / 展开检索条件，给结果表更多空间"))
        self.btn_dock.setToolTip(
            i18n.tr("重新停靠到波形底部") if floating else i18n.tr("弹出为独立窗口")
        )
        self.btn_close.setToolTip(i18n.tr("关闭（保留条件与结果）"))
        self.btn_dock.setIcon(ui_icons.icon("popout", size=14))
        self.btn_dock.setIconSize(QSize(14, 14))
        self.btn_close.setIcon(ui_icons.icon("x", size=12))
        self.btn_close.setIconSize(QSize(12, 12))
        self.btn_dock.setText("")


class EventSearchFooter(QFrame):
    """底栏：定位上下文、结果范围 / 耗时摘要、添加标注、导出 CSV。"""

    annotate_requested = Signal()
    export_requested = Signal()
    context_changed = Signal()

    def __init__(self, parent=None, *, default_context: float | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventSearchFooter")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(8)
        self._lbl_context = QLabel(i18n.tr("定位上下文 ±"), self)
        self.context_spin = QDoubleSpinBox(self)
        self.context_spin.setDecimals(1)
        self.context_spin.setRange(0.0, 86400.0)
        self.context_spin.setSingleStep(1.0)
        self.context_spin.setValue(
            logic.DEFAULT_CONTEXT_S if default_context is None else float(default_context)
        )
        self.context_spin.setSuffix(" s")
        self.context_spin.setKeyboardTracking(False)
        self.context_spin.valueChanged.connect(lambda _v: self.context_changed.emit())
        self.scope_label = QLabel("", self)
        self.scope_label.setObjectName("eventSearchScopeLabel")
        self.scope_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_annotate = QPushButton(i18n.tr("添加标注…"), self)
        self.btn_annotate.clicked.connect(self.annotate_requested)
        self.btn_export = QPushButton(i18n.tr("导出 CSV…"), self)
        self.btn_export.clicked.connect(self.export_requested)
        lay.addWidget(self._lbl_context)
        lay.addWidget(self.context_spin)
        lay.addWidget(self.scope_label, 1)
        lay.addWidget(self.btn_annotate)
        lay.addWidget(self.btn_export)

    def retranslate(self) -> None:
        self._lbl_context.setText(i18n.tr("定位上下文 ±"))
        self.context_spin.setToolTip(i18n.tr("双击或上/下一事件定位时，事件前后各保留的时间"))
        self.btn_annotate.setText(i18n.tr("添加标注…"))
        self.btn_export.setText(i18n.tr("导出 CSV…"))


__all__ = ["EventSearchHeader", "EventSearchFooter"]
