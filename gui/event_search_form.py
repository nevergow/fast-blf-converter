#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索面板的「检索条件」区（信号 / 类型 / 参数 / 最短持续 / 范围 / 历史与常用）。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QDoubleSpinBox, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QMenu, QPushButton, QSizePolicy, QStackedWidget, QToolButton, QWidget,
)

try:
    import event_search_logic as logic
    import i18n
except ImportError:
    from gui import event_search_logic as logic, i18n


def _spin(decimals: int, lo: float, hi: float, step: float, suffix: str = "") -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setDecimals(decimals)
    spin.setRange(lo, hi)
    spin.setSingleStep(step)
    spin.setKeyboardTracking(False)
    spin.setMinimumWidth(92)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight)
    if suffix:
        spin.setSuffix(suffix)
    return spin


class EventSearchForm(QWidget):
    changed = Signal()                  # 任何会影响检索结果的控件被用户修改
    search_requested = Signal()
    cancel_requested = Signal()
    scope_changed = Signal(str)         # 范围类型变化（由面板重新固化范围）
    range_refresh_requested = Signal()  # 点击「↻」重新取视窗 / A/B 区间
    pick_signal_requested = Signal()    # 「取自波形」
    history_requested = Signal(object)  # 选中历史/常用条件 -> SearchQuery
    preset_saved = Signal(str)
    preset_deleted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventSearchForm")
        self._signals: list[dict[str, Any]] = []
        self._range: tuple[float, float] | None = None
        self._range_hint_src = ""
        self._silent = 0
        self._history: list[logic.SearchQuery] = []
        self._presets: dict[str, logic.SearchQuery] = {}

        grid = QGridLayout(self)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        # 行 0：信号 + 取自波形 + 类型
        self.signal_combo = QComboBox()
        self.signal_combo.setEditable(True)
        self.signal_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.signal_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.signal_combo.setMinimumContentsLength(18)
        self.signal_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        completer = self.signal_combo.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.signal_combo.currentIndexChanged.connect(self._on_signal_changed)
        self.btn_pick = QToolButton()
        self.btn_pick.setObjectName("eventSearchPick")
        self.btn_pick.setText(i18n.tr("取自波形"))
        self.btn_pick.setToolTip(i18n.tr("使用波形中当前第一条曲线对应的信号"))
        self.btn_pick.clicked.connect(self.pick_signal_requested.emit)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(i18n.tr("阈值 / 比较"), logic.MODE_THRESHOLD)
        self.mode_combo.addItem(i18n.tr("状态变化"), logic.MODE_STATE_CHANGE)
        self.mode_combo.addItem(i18n.tr("边沿 / 斜率"), logic.MODE_EDGE)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._lbl_signal = QLabel(i18n.tr("信号"))
        self._lbl_mode = QLabel(i18n.tr("类型"))
        grid.addWidget(self._lbl_signal, 0, 0)
        grid.addWidget(self.signal_combo, 0, 1, 1, 3)
        grid.addWidget(self.btn_pick, 0, 4)
        grid.addWidget(self._lbl_mode, 0, 5)
        grid.addWidget(self.mode_combo, 0, 6)

        # 行 1：类型参数 + 最短持续
        self.stack = QStackedWidget()
        self.stack.addWidget(self._threshold_page())
        self.stack.addWidget(self._state_page())
        self.stack.addWidget(self._edge_page())
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.duration_spin = _spin(3, 0.0, 1.0e9, 0.1, " s")
        self.duration_spin.setToolTip(
            i18n.tr("阈值/边沿模式：满足条件的持续时间至少要达到该值。\n状态变化模式：新状态至少保持该时长才计入。")
        )
        self.duration_spin.valueChanged.connect(self._emit_changed)
        self._lbl_cond = QLabel(i18n.tr("条件"))
        self._lbl_dur = QLabel(i18n.tr("最短持续"))
        grid.addWidget(self._lbl_cond, 1, 0)
        grid.addWidget(self.stack, 1, 1, 1, 4)
        grid.addWidget(self._lbl_dur, 1, 5)
        grid.addWidget(self.duration_spin, 1, 6)

        # 行 2：范围
        self.scope_combo = QComboBox()
        self.scope_combo.addItem(i18n.tr("全量数据"), logic.SCOPE_FULL)
        self.scope_combo.addItem(i18n.tr("当前波形视窗"), logic.SCOPE_VIEW)
        self.scope_combo.addItem(i18n.tr("A/B 游标区间"), logic.SCOPE_AB)
        self.scope_combo.addItem(i18n.tr("自定义"), logic.SCOPE_CUSTOM)
        self.scope_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        self.start_spin = _spin(3, -1.0e12, 1.0e12, 0.1, " s")
        self.end_spin = _spin(3, -1.0e12, 1.0e12, 0.1, " s")
        for spin in (self.start_spin, self.end_spin):
            spin.valueChanged.connect(self._on_custom_range_edited)
        self.btn_refresh_range = QToolButton()
        self.btn_refresh_range.setObjectName("eventSearchRefreshRange")
        self.btn_refresh_range.setText("↻")
        self.btn_refresh_range.setToolTip(i18n.tr("按当前视窗 / A/B 游标重新取检索范围"))
        self.btn_refresh_range.clicked.connect(self.range_refresh_requested.emit)
        self.range_hint = QLabel("")
        self.range_hint.setObjectName("eventSearchRangeHint")
        self.range_hint.setWordWrap(True)
        self.range_hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._lbl_scope = QLabel(i18n.tr("范围"))
        self._lbl_to = QLabel("–")
        grid.addWidget(self._lbl_scope, 2, 0)
        grid.addWidget(self.scope_combo, 2, 1)
        grid.addWidget(self.start_spin, 2, 2)
        grid.addWidget(self._lbl_to, 2, 3)
        grid.addWidget(self.end_spin, 2, 4)
        grid.addWidget(self.btn_refresh_range, 2, 5)
        # 范围提示统一占一整行：窄列里换行会把下一行挤掉（尤其英文）。
        grid.addWidget(self.range_hint, 3, 0, 1, 7)

        # 行 4：历史 / 常用 + 检索
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_history = QToolButton()
        self.btn_history.setObjectName("eventSearchHistoryBtn")
        self.btn_history.setText(i18n.tr("历史 ▾"))
        self.btn_history.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_presets = QToolButton()
        self.btn_presets.setObjectName("eventSearchPresetBtn")
        self.btn_presets.setText(i18n.tr("常用 ▾"))
        self.btn_presets.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_history.setMenu(QMenu(self.btn_history))
        self.btn_presets.setMenu(QMenu(self.btn_presets))
        self.btn_history.menu().aboutToShow.connect(self._fill_history_menu)
        self.btn_presets.menu().aboutToShow.connect(self._fill_presets_menu)
        self.btn_search = QPushButton(i18n.tr("检索"))
        self.btn_search.setObjectName("eventSearchRun")
        self.btn_search.setDefault(True)
        self.btn_search.setToolTip(i18n.tr("按当前条件检索（Enter）"))
        self.btn_search.clicked.connect(self._on_search_clicked)
        row.addWidget(self.btn_history)
        row.addWidget(self.btn_presets)
        row.addStretch(1)
        row.addWidget(self.btn_search)
        grid.addLayout(row, 4, 0, 1, 7)
        grid.setColumnStretch(6, 1)

        self._running = False
        self._on_mode_changed()
        self._sync_scope_widgets()
        self._fit_combo_width(self.mode_combo, self.scope_combo, self.direction_combo)

    def _fit_combo_width(self, *combos: QComboBox) -> None:
        """QSS 给下拉框留了 38px 内边距；AdjustToContents 会少算几像素，英文被裁。"""
        for combo in combos:
            metrics = combo.fontMetrics()
            widest = max(
                (metrics.horizontalAdvance(combo.itemText(i)) for i in range(combo.count())),
                default=0,
            )
            # 主题 QSS 的左右 padding（38）+ 下拉箭头（24）+ 边框（2）≈ 64px。
            combo.setMinimumWidth(widest + 80)

    def refit_widths(self) -> None:
        """主题样式重新应用后会把 QSS 的 min-width 写回控件，需按文案再抬一次最小宽。"""
        self._fit_combo_width(self.mode_combo, self.scope_combo, self.direction_combo)

    # ---------------------------------------------------------- 类型页 --
    def _threshold_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.op_combo = QComboBox()
        for value, symbol in logic.OPS:
            self.op_combo.addItem(symbol, value)
        self.op_combo.currentIndexChanged.connect(self._emit_changed)
        self.threshold_spin = _spin(4, -1.0e15, 1.0e15, 0.1)
        self.threshold_spin.setMinimumWidth(120)
        self.threshold_spin.valueChanged.connect(self._emit_changed)
        self.threshold_unit = QLabel("")
        lay.addWidget(self.op_combo)
        lay.addWidget(self.threshold_spin)
        lay.addWidget(self.threshold_unit)
        lay.addStretch(1)
        return page

    def _state_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self._state_hint = QLabel(i18n.tr("信号的值或枚举状态发生变化即记为事件"))
        self._state_hint.setObjectName("eventSearchHint")
        lay.addWidget(self._state_hint)
        lay.addStretch(1)
        return page

    def _edge_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.direction_combo = QComboBox()
        for label, value in (("上升沿", "rise"), ("下降沿", "fall"), ("任一方向", "either")):
            self.direction_combo.addItem(i18n.tr(label), value)
        self.direction_combo.currentIndexChanged.connect(self._emit_changed)
        self.slope_spin = _spin(4, 0.0, 1.0e15, 0.1)
        self.slope_spin.setValue(1.0)
        self.slope_spin.setMinimumWidth(120)
        self.slope_spin.setToolTip(i18n.tr("斜率单位：信号单位 / 秒。相邻采样间隔超过阈值的区段记为一条事件。"))
        self.slope_spin.valueChanged.connect(self._emit_changed)
        self.slope_unit = QLabel("")
        lay.addWidget(self.direction_combo)
        lay.addWidget(self.slope_spin)
        lay.addWidget(self.slope_unit)
        lay.addStretch(1)
        return page

    # ---------------------------------------------------------- 信号 --
    def set_signals(self, items: list[dict[str, Any]]) -> None:
        self._silent += 1
        try:
            current = self.signal_key()
            self._signals = list(items)
            self.signal_combo.clear()
            for item in self._signals:
                self.signal_combo.addItem(str(item.get("label") or item["key"]), str(item["key"]))
            self.set_signal_key(current)
        finally:
            self._silent -= 1
        self._sync_unit()

    def signal_key(self) -> str:
        index = self.signal_combo.currentIndex()
        text = self.signal_combo.currentText()
        if 0 <= index < len(self._signals) and text == self.signal_combo.itemText(index):
            return str(self.signal_combo.itemData(index) or "")
        return ""

    def set_signal_key(self, key: str) -> bool:
        index = self.signal_combo.findData(key) if key else -1
        if index < 0:
            index = 0 if self._signals and key == "" else -1
        if index >= 0:
            self.signal_combo.setCurrentIndex(index)
            return True
        return False

    def has_signals(self) -> bool:
        return bool(self._signals)

    def _signal_unit(self) -> str:
        index = self.signal_combo.currentIndex()
        if 0 <= index < len(self._signals):
            return str(self._signals[index].get("unit") or "")
        return ""

    def unit(self) -> str:
        return self._signal_unit()

    def _sync_unit(self) -> None:
        unit = self._signal_unit()
        self.threshold_unit.setText(unit)
        self.slope_unit.setText((unit + " / s") if unit else i18n.tr("单位 / 秒"))

    def _on_signal_changed(self, *_args: Any) -> None:
        self._sync_unit()
        self._emit_changed()

    # ---------------------------------------------------------- 类型/范围 --
    def mode(self) -> str:
        return str(self.mode_combo.currentData() or logic.MODE_THRESHOLD)

    def scope(self) -> str:
        return str(self.scope_combo.currentData() or logic.SCOPE_FULL)

    def _on_mode_changed(self, *_args: Any) -> None:
        self.stack.setCurrentIndex(logic.MODES.index(self.mode()))
        self._emit_changed()

    def _on_scope_changed(self, *_args: Any) -> None:
        self._sync_scope_widgets()
        if not self._silent:
            self.scope_changed.emit(self.scope())
        self._emit_changed()

    def _sync_scope_widgets(self) -> None:
        scope = self.scope()
        editable = scope == logic.SCOPE_CUSTOM
        for spin in (self.start_spin, self.end_spin):
            # 只读/禁用 + NoButtons 在 macOS + 全局主题 QSS 下会让数字完全不绘制。
            # 保留常规步进箭头、用 enabled 表达「固定范围」，快照数值才看得见。
            spin.setEnabled(editable)
            spin.setReadOnly(False)
            spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.UpDownArrows)
        self.btn_refresh_range.setVisible(scope in (logic.SCOPE_VIEW, logic.SCOPE_AB))

    def set_range(self, rng: tuple[float, float] | None, note: str = "", *, warn: bool = False) -> None:
        """显示实际检索起止时间；视窗/AB 为固化快照，``note`` 用于提示。"""
        self._range = rng
        self._silent += 1
        try:
            if rng is not None:
                self.start_spin.setValue(rng[0])
                self.end_spin.setValue(rng[1])
        finally:
            self._silent -= 1
        self.set_range_hint(note, warn=warn)

    def set_range_hint(self, note: str, *, warn: bool = False) -> None:
        # Keep the Chinese source text; retranslate() re-renders it on a live
        # language switch without touching the frozen retrieval range.
        self._range_hint_src = note
        self.range_hint.setText(i18n.tr(note) if note else "")
        self.range_hint.setProperty("warn", bool(warn))
        self.range_hint.style().unpolish(self.range_hint)
        self.range_hint.style().polish(self.range_hint)

    def current_range(self) -> tuple[float, float] | None:
        return self._range

    def _on_custom_range_edited(self, *_args: Any) -> None:
        if self._silent or self.scope() != logic.SCOPE_CUSTOM:
            return
        a, b = self.start_spin.value(), self.end_spin.value()
        self._range = (a, b) if a <= b else (b, a)
        self._emit_changed()

    # ---------------------------------------------------------- 条件读写 --
    def query(self) -> logic.SearchQuery:
        scope = self.scope()
        return logic.SearchQuery(
            signal=self.signal_key(),
            mode=self.mode(),
            op=str(self.op_combo.currentData() or "gt"),
            threshold=float(self.threshold_spin.value()),
            direction=str(self.direction_combo.currentData() or "rise"),
            slope=float(self.slope_spin.value()),
            min_duration=float(self.duration_spin.value()),
            scope=scope,
            range=None if scope == logic.SCOPE_FULL else self._range,
        )

    def set_query(self, query: logic.SearchQuery) -> None:
        self._silent += 1
        try:
            self.set_signal_key(query.signal)
            self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(query.mode)))
            self.op_combo.setCurrentIndex(max(0, self.op_combo.findData(query.op)))
            self.threshold_spin.setValue(query.threshold)
            self.direction_combo.setCurrentIndex(max(0, self.direction_combo.findData(query.direction)))
            self.slope_spin.setValue(query.slope)
            self.duration_spin.setValue(query.min_duration)
            self.scope_combo.setCurrentIndex(max(0, self.scope_combo.findData(query.scope)))
            if query.range is not None:
                self.set_range(query.range)
        finally:
            self._silent -= 1
        self._on_mode_changed_silent()
        self._sync_scope_widgets()
        self._sync_unit()

    def _on_mode_changed_silent(self) -> None:
        self.stack.setCurrentIndex(logic.MODES.index(self.mode()))

    def _emit_changed(self, *_args: Any) -> None:
        if not self._silent:
            self.changed.emit()

    # ---------------------------------------------------------- 运行状态 --
    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self.btn_search.setText(i18n.tr("取消") if running else i18n.tr("检索"))
        self.btn_search.setToolTip(
            i18n.tr("取消当前检索") if running else i18n.tr("按当前条件检索（Enter）")
        )

    def set_stale(self, stale: bool) -> None:
        self.btn_search.setProperty("stale", bool(stale))
        self.btn_search.style().unpolish(self.btn_search)
        self.btn_search.style().polish(self.btn_search)

    def _on_search_clicked(self) -> None:
        (self.cancel_requested if self._running else self.search_requested).emit()

    # ---------------------------------------------------------- 历史 / 常用 --
    def set_history(self, queries: list[logic.SearchQuery]) -> None:
        self._history = list(queries)

    def set_presets(self, presets: dict[str, logic.SearchQuery]) -> None:
        self._presets = dict(presets)

    def _fill_history_menu(self) -> None:
        menu = self.btn_history.menu()
        menu.clear()
        if not self._history:
            menu.addAction(i18n.tr("（暂无历史）")).setEnabled(False)
            return
        unit = self._signal_unit()
        for query in self._history:
            action = menu.addAction(query.summary(unit if query.signal == self.signal_key() else ""))
            action.triggered.connect(lambda _c=False, q=query: self.history_requested.emit(q))

    def _fill_presets_menu(self) -> None:
        menu = self.btn_presets.menu()
        menu.clear()
        save = menu.addAction(i18n.tr("将当前条件存为常用…"))
        save.triggered.connect(self._prompt_save_preset)
        if self._presets:
            menu.addSeparator()
        for name, query in self._presets.items():
            action = menu.addAction(name)
            action.setToolTip(query.summary())
            action.triggered.connect(lambda _c=False, q=query: self.history_requested.emit(q))
        if self._presets:
            menu.addSeparator()
            delete_menu = menu.addMenu(i18n.tr("删除常用"))
            for name in self._presets:
                act = QAction(name, delete_menu)
                act.triggered.connect(lambda _c=False, n=name: self.preset_deleted.emit(n))
                delete_menu.addAction(act)

    def _prompt_save_preset(self) -> None:
        default = self.query().summary()[:40]
        name, ok = QInputDialog.getText(self, i18n.tr("保存常用条件"), i18n.tr("名称"), text=default)
        if ok and name.strip():
            self.preset_saved.emit(name.strip())

    # ---------------------------------------------------------- 语言热切换 --
    def retranslate(self) -> None:
        """Refresh every owned label, combo entry and tooltip in place.

        The widgets are created with ``i18n.tr(...)``, so an English start used
        to leave the English text cached as its "source".  Assign from the
        Chinese source explicitly here; switching EN→ZH then also works, even
        when the panel lives in a window outside the MainWindow widget tree.
        """
        self._lbl_signal.setText(i18n.tr("信号"))
        self._lbl_mode.setText(i18n.tr("类型"))
        self._lbl_cond.setText(i18n.tr("条件"))
        self._lbl_dur.setText(i18n.tr("最短持续"))
        self._lbl_scope.setText(i18n.tr("范围"))
        self.btn_pick.setText(i18n.tr("取自波形"))
        self.btn_pick.setToolTip(i18n.tr("使用波形中当前第一条曲线对应的信号"))
        for index, text in enumerate(("阈值 / 比较", "状态变化", "边沿 / 斜率")):
            self.mode_combo.setItemText(index, i18n.tr(text))
        for index, text in enumerate(("全量数据", "当前波形视窗", "A/B 游标区间", "自定义")):
            self.scope_combo.setItemText(index, i18n.tr(text))
        for index, text in enumerate(("上升沿", "下降沿", "任一方向")):
            self.direction_combo.setItemText(index, i18n.tr(text))
        self.refit_widths()
        self._state_hint.setText(i18n.tr("信号的值或枚举状态发生变化即记为事件"))
        self.duration_spin.setToolTip(i18n.tr(
            "阈值/边沿模式：满足条件的持续时间至少要达到该值。\n状态变化模式：新状态至少保持该时长才计入。"
        ))
        self.slope_spin.setToolTip(i18n.tr("斜率单位：信号单位 / 秒。相邻采样间隔超过阈值的区段记为一条事件。"))
        self.btn_refresh_range.setToolTip(i18n.tr("按当前视窗 / A/B 游标重新取检索范围"))
        self.btn_history.setText(i18n.tr("历史 ▾"))
        self.btn_presets.setText(i18n.tr("常用 ▾"))
        self.set_running(self._running)
        self.range_hint.setText(i18n.tr(self._range_hint_src) if self._range_hint_src else "")
        self._sync_unit()


__all__ = ["EventSearchForm"]
