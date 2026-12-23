#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索工具面板：上方检索条件、下方结果表；可停靠在波形底部或独立成浮窗。

面板本身不依赖 ``MainWindow``：与主界面的交互全部经 :class:`EventSearchHost`
（一组回调）与 Qt 信号完成。检索在后台线程执行，条件被修改后保留上一轮结果并
提示「条件已修改，结果待更新」，数据源变化时结果自动失效。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QHeaderView, QProgressBar, QTableView,
    QVBoxLayout, QWidget,
)

try:
    import event_search_logic as logic
    import event_search_model as model_mod
    import event_search_strings  # noqa: F401  # 注册英文词条
    import event_search_style
    import i18n
    from event_annotations import AnnotationEditDialog
    from event_search_chrome import EventSearchFooter, EventSearchHeader
    from event_search_form import EventSearchForm
except ImportError:
    from gui import (
        event_search_logic as logic, event_search_model as model_mod,
        event_search_strings, event_search_style, i18n,
    )
    from gui.event_annotations import AnnotationEditDialog
    from gui.event_search_chrome import EventSearchFooter, EventSearchHeader
    from gui.event_search_form import EventSearchForm

Range = tuple[float, float]


@dataclass
class EventSearchHost:
    """面板向主界面索取数据的回调集合（均可返回 None / 空表示暂不可用）。"""

    session: Callable[[], Any]
    signals: Callable[[], list[dict[str, Any]]]
    time_bounds: Callable[[], Range | None]
    view_window: Callable[[], Range | None]
    ab_range: Callable[[], Range | None]
    selected_signal: Callable[[], str | None]
    annotation_store: Callable[[], Any] = lambda: None
    quiet_dialogs: Callable[[], bool] = lambda: False


@dataclass
class _Result:
    query: logic.SearchQuery          # 执行时固化的条件（含实际范围）
    events: list[dict[str, Any]]
    range: Range | None               # 实际检索起止（全量为数据边界）
    unit: str
    elapsed: float


class EventSearchPanel(QFrame):
    event_highlighted = Signal(object)   # 单击 / 键盘选中：只高亮
    event_activated = Signal(object)     # 双击 / 导航：定位并缩放
    highlight_cleared = Signal()
    dock_toggle_requested = Signal()
    close_requested = Signal()
    collapse_toggled = Signal(bool)      # 与 ViewRefFloatingWindow 约定一致
    state_changed = Signal()             # 需要持久化的界面状态已变化
    annotation_added = Signal(object)

    def __init__(self, host: EventSearchHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventSearchPanel")
        self._host = host
        self._store = logic.SearchStore()
        self._result: _Result | None = None
        self._pending_query: logic.SearchQuery | None = None
        self._pending_range: Range | None = None
        self._pending_started = 0.0
        self._notice: tuple[str, str] | None = None  # (kind, text)
        self._floating = False
        self._collapsed = False
        self._cond_collapsed = False
        self._widths: dict[str, list[int]] = {}
        self._restoring = False
        self._session_ref: Any = None
        self.last_export_path: Path | None = None

        self.runner = model_mod.EventSearchRunner(self)
        self.runner.finished.connect(self._on_finished)
        self.runner.failed.connect(self._on_failed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = EventSearchHeader(self)
        self.header = header
        self.btn_collapse = header.btn_collapse
        self.summary = header.summary
        self.btn_prev = header.btn_prev
        self.nav_label = header.nav_label
        self.btn_next = header.btn_next
        self.btn_cond = header.btn_cond
        self.btn_dock = header.btn_dock
        self.btn_close = header.btn_close
        header.collapse_toggled.connect(lambda on: self.set_collapsed(not on))
        header.conditions_toggled.connect(lambda on: self.set_conditions_collapsed(not on))
        header.previous_requested.connect(lambda: self.navigate(-1))
        header.next_requested.connect(lambda: self.navigate(+1))
        header.dock_toggle_requested.connect(self.dock_toggle_requested.emit)
        header.close_requested.connect(self.close_requested.emit)
        outer.addWidget(header)

        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.form = EventSearchForm(self.body)
        body.addWidget(self.form)
        self.progress = QProgressBar(self.body)
        self.progress.setObjectName("eventSearchProgress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setVisible(False)
        body.addWidget(self.progress)

        self.model = model_mod.EventResultModel(self)
        self.proxy = model_mod.EventSortProxy(self)
        self.proxy.setSourceModel(self.model)
        self.model.set_annotation_checker(self.is_annotated)
        store = self._host.annotation_store()
        if store is not None:  # 标注增删后刷新「标注」列
            store.subscribe(self.model.refresh_annotations)
        self.table = QTableView(self.body)
        self.table.setObjectName("eventSearchTable")
        self.table.setModel(self.proxy)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(40)
        hdr.setSortIndicatorShown(True)
        hdr.setSortIndicator(0, Qt.SortOrder.AscendingOrder)  # 默认按时间顺序（# 列升序）
        hdr.sectionResized.connect(self._on_section_resized)
        self.table.selectionModel().currentRowChanged.connect(self._on_current_row_changed)
        self.table.doubleClicked.connect(self._on_double_clicked)
        self.table.setMinimumHeight(80)
        body.addWidget(self.table, 1)
        footer = EventSearchFooter(self.body)
        self.footer = footer
        self._lbl_context = footer._lbl_context  # noqa: SLF001 - 兼容既有属性别名
        self.context_spin = footer.context_spin
        self.scope_label = footer.scope_label
        self.btn_annotate = footer.btn_annotate
        self.btn_export = footer.btn_export
        footer.annotate_requested.connect(self.annotate_selected)
        footer.export_requested.connect(self.export_csv)
        footer.context_changed.connect(self.state_changed.emit)
        body.addWidget(footer)
        outer.addWidget(self.body, 1)

        self.form.changed.connect(self._on_form_changed)
        self.form.search_requested.connect(self.run_search)
        self.form.cancel_requested.connect(self.cancel_search)
        self.form.scope_changed.connect(lambda _s: self.refresh_range())
        self.form.range_refresh_requested.connect(self.refresh_range)
        self.form.pick_signal_requested.connect(self.pick_signal_from_waveform)
        self.form.history_requested.connect(self.apply_query)
        self.form.preset_saved.connect(self._save_preset)
        self.form.preset_deleted.connect(self._delete_preset)
        # 回车触发检索（不占用主窗口的 Ctrl+Enter「开始转换」）；F3 导航仅在浮窗时本地生效，
        # 停靠时由主窗口菜单动作提供，避免快捷键歧义。
        for key in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(key), self.form, activated=self._shortcut_search)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._nav_shortcuts = []
        for key, step in (("F3", +1), ("Shift+F3", -1)):
            sc = QShortcut(QKeySequence(key), self, activated=lambda s=step: self.navigate(s))
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.setEnabled(False)
            self._nav_shortcuts.append(sc)

        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._refresh_summary)
        self._drift = QTimer(self)
        self._drift.setInterval(400)
        self._drift.timeout.connect(self.check_range_drift)

        self.refresh_signals()
        self.refresh_range()
        self._update_nav()
        self._refresh_summary()
        self.apply_theme()

    # ------------------------------------------------------------ 状态 --
    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        collapsed = bool(collapsed)
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        if self.btn_collapse.isChecked() == collapsed:
            self.btn_collapse.blockSignals(True)
            self.btn_collapse.setChecked(not collapsed)
            self.btn_collapse.blockSignals(False)
        self.body.setVisible(not collapsed)
        self.btn_collapse.setArrowType(
            Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.DownArrow
        )
        self.btn_cond.setVisible(not collapsed)
        self._refresh_summary()
        self.collapse_toggled.emit(collapsed)
        self.state_changed.emit()

    def conditions_collapsed(self) -> bool:
        return self._cond_collapsed

    def set_conditions_collapsed(self, collapsed: bool) -> None:
        self._cond_collapsed = bool(collapsed)
        self.form.setVisible(not self._cond_collapsed)
        if self.btn_cond.isChecked() == self._cond_collapsed:
            self.btn_cond.blockSignals(True)
            self.btn_cond.setChecked(not self._cond_collapsed)
            self.btn_cond.blockSignals(False)
        self._retranslate_chrome()
        self.state_changed.emit()

    def set_floating(self, floating: bool) -> None:
        self._floating = bool(floating)
        for sc in self._nav_shortcuts:
            sc.setEnabled(self._floating)
        self.btn_close.setVisible(not self._floating)  # 浮窗标题栏自带关闭
        self._retranslate_chrome()

    def context_seconds(self) -> float:
        return float(self.context_spin.value())

    def current_result(self) -> _Result | None:
        return self._result

    def is_running(self) -> bool:
        return self.runner.busy

    def is_stale(self) -> bool:
        if self._result is None:
            return False
        return self.form.query().condition_key() != self._result.query.condition_key()

    def events(self) -> list[dict[str, Any]]:
        return self.model.events()

    # ------------------------------------------------------------ 信号 / 范围 --
    def refresh_signals(self) -> None:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in self._host.signals() or []:
            key = str(item.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            parts = [str(item.get(k) or "") for k in ("channel", "message", "signal")]
            label = " / ".join(p for p in parts if p) or key
            items.append({"key": key, "label": label, "unit": str(item.get("unit") or "")})
        self.form.set_signals(items)
        self.form.setEnabled(bool(items))
        self.form.btn_search.setEnabled(bool(items))
        if not items:
            self._set_notice("info", "当前没有可检索的信号，请先加载日志并选择信号。")

    def pick_signal_from_waveform(self) -> None:
        key = self._host.selected_signal()
        if key and self.form.set_signal_key(key):
            return
        self._set_notice("info", "波形中还没有可取用的信号。")

    def _live_range(self, scope: str) -> Range | None:
        return logic.resolve_scope(
            scope, bounds=self._host.time_bounds(), view=self._host.view_window(),
            ab=self._host.ab_range(), custom=self.form.current_range(),
        )

    def refresh_range(self) -> None:
        """按当前范围类型重新固化起止时间（视窗/AB 由用户显式触发）。"""
        scope = self.form.scope()
        if scope == logic.SCOPE_CUSTOM:
            rng = self.form.current_range() or self._live_range(logic.SCOPE_FULL)
            self.form.set_range(rng, "")
            return
        rng = self._live_range(scope)
        if scope == logic.SCOPE_FULL:
            self.form.set_range(rng, "数据全程")
        elif scope == logic.SCOPE_VIEW:
            self.form.set_range(rng, "已固定为当前视窗，移动波形不会改变" if rng else "", warn=rng is None)
        else:
            if rng is None:
                self.form.set_range(None, "尚未放置 A/B 游标", warn=True)
            else:
                self.form.set_range(rng, "已固定为 A/B 区间，移动游标不会改变")
        self.form.set_stale(self.is_stale())
        self._refresh_after_condition_change()

    def check_range_drift(self) -> None:
        scope = self.form.scope()
        if scope not in (logic.SCOPE_VIEW, logic.SCOPE_AB):
            return
        live, shown = self._live_range(scope), self.form.current_range()
        if live is None or shown is None:
            return
        if abs(live[0] - shown[0]) > 1e-6 or abs(live[1] - shown[1]) > 1e-6:
            self.form.set_range_hint(
                "视窗已移动 · 点 ↻ 更新范围" if scope == logic.SCOPE_VIEW
                else "A/B 已移动 · 点 ↻ 更新范围",
                warn=True,
            )

    # ------------------------------------------------------------ 条件变化 --
    def _on_form_changed(self) -> None:
        self._refresh_after_condition_change()
        self.state_changed.emit()

    def _refresh_after_condition_change(self) -> None:
        self.form.set_stale(self.is_stale())
        self._refresh_summary()

    def apply_query(self, query: logic.SearchQuery) -> None:
        """载入历史/常用条件；视窗/AB 范围按当前画面重新固化，不检索。"""
        self.form.set_query(query)
        self.refresh_range()
        self.state_changed.emit()

    def _save_preset(self, name: str) -> None:
        if self._store.save_preset(name, self.form.query()):
            self.form.set_presets({k: logic.SearchQuery.from_dict(v) for k, v in self._store.presets.items()})
            self.state_changed.emit()
            self._set_notice("info", "已保存常用条件：{name}", name=name)

    def _delete_preset(self, name: str) -> None:
        if self._store.delete_preset(name):
            self.form.set_presets({k: logic.SearchQuery.from_dict(v) for k, v in self._store.presets.items()})
            self.state_changed.emit()

    # ------------------------------------------------------------ 检索 --
    def _shortcut_search(self) -> None:
        if self.runner.busy:
            return
        self.run_search()

    def run_search(self) -> bool:
        """按当前条件在后台检索；返回是否成功启动。"""
        session = self._host.session()
        if session is None:
            self._set_notice("error", "当前没有可用的波形数据会话。")
            return False
        query = self.form.query()
        bounds = self._host.time_bounds()
        try:
            spec = query.to_spec(origin=bounds[0] if bounds else 0.0)
        except ValueError as exc:
            self._set_notice("error", str(exc))
            return False
        self.runner.cancel()
        self._session_ref = session
        self._pending_query = query
        self._pending_range = query.range if query.scope != logic.SCOPE_FULL else bounds
        self._pending_started = time.monotonic()
        self._notice = None
        self.runner.start(session, spec)
        self.form.set_running(True)
        self.progress.setVisible(True)
        self._tick.start()
        self._refresh_summary()
        return True

    def cancel_search(self) -> None:
        if not self.runner.busy:
            return
        self.runner.cancel()
        self._end_running()
        self._set_notice("info", "已取消检索，保留上一轮结果")

    def _end_running(self) -> None:
        self._tick.stop()
        self.form.set_running(False)
        self.progress.setVisible(False)
        self._pending_query = None

    def _on_failed(self, _token: int, message: str) -> None:
        self._end_running()
        self._set_notice("error", "事件检索失败：{detail}", detail=message)

    def _on_finished(self, _token: int, events: list[dict[str, Any]]) -> None:
        query = self._pending_query
        started = self._pending_started
        rng = self._pending_range
        self._end_running()
        if query is None:
            return
        self._set_result(
            _Result(query=query, events=events, range=rng, unit=self.form.unit(),
                    elapsed=time.monotonic() - started)
        )
        self._store.add_history(query)
        self.form.set_history(self._store.history_queries())
        self.state_changed.emit()

    def _set_result(self, result: _Result | None) -> None:
        self._result = result
        self._notice = None
        self.highlight_cleared.emit()
        self.model.set_events(result.events if result else [], result.query.mode if result else logic.MODE_THRESHOLD)
        self._restore_widths(result.query.mode if result else logic.MODE_THRESHOLD)
        self.table.clearSelection()
        self.table.setCurrentIndex(self.proxy.index(-1, -1))
        self._update_nav()
        self._refresh_summary()
        self.form.set_stale(self.is_stale())

    def clear_results(self) -> None:
        self._set_result(None)

    # ------------------------------------------------------------ 数据源变化 --
    def on_session_changed(self) -> bool:
        """数据源变化：取消检索、清空失效结果、重载信号表；返回是否真的发生变化。"""
        session = self._host.session()
        if session is self._session_ref and self.form.has_signals():
            return False
        had_work = self._result is not None or self.runner.busy
        self.runner.cancel()
        self._end_running()
        self._session_ref = session
        self.refresh_signals()
        self.refresh_range()
        self._set_result(None)
        if had_work:
            self._set_notice("warn", "数据源已变化，之前的检索结果已失效")
        return True

    def bind_session(self) -> None:
        """首次创建后记录当前会话，避免第一次同步被误判为数据源变化。"""
        self._session_ref = self._host.session()

    # ------------------------------------------------------------ 选择 / 导航 --
    def selected_event(self) -> dict[str, Any] | None:
        index = self.table.currentIndex()
        if not index.isValid():
            return None
        return self.model.event_at(self.proxy.mapToSource(index).row())

    def _selected_source_row(self) -> int:
        index = self.table.currentIndex()
        return self.proxy.mapToSource(index).row() if index.isValid() else -1

    def _on_current_row_changed(self, current, _previous) -> None:
        self._update_nav()
        event = self.selected_event() if current.isValid() else None
        if event is not None:
            self.event_highlighted.emit(event)
        self._refresh_summary()

    def _on_double_clicked(self, index) -> None:
        event = self.model.event_at(self.proxy.mapToSource(index).row())
        if event is not None:
            self.event_activated.emit(event)

    def select_source_row(self, row: int) -> None:
        if not (0 <= row < self.model.rowCount()):
            return
        index = self.proxy.mapFromSource(self.model.index(row, 0))
        self.table.selectionModel().setCurrentIndex(
            index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.table.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def navigate(self, step: int) -> bool:
        """按时间顺序跳到上一/下一事件并定位；无选中时以当前视窗为基准。"""
        events = self.model.events()
        if not events:
            return False
        current = self._selected_source_row()
        if current < 0:
            view = self._host.view_window()
            if step > 0:
                anchor = view[0] if view else float("-inf")
                row = next((i for i, e in enumerate(events) if logic.event_start(e) > anchor), 0)
            else:
                anchor = view[1] if view else float("inf")
                row = next((i for i in range(len(events) - 1, -1, -1)
                            if logic.event_start(events[i]) < anchor), len(events) - 1)
        else:
            row = current + (1 if step > 0 else -1)
            if not (0 <= row < len(events)):
                self._set_notice("info", "已经是最后一个事件" if step > 0 else "已经是第一个事件")
                return False
        self.select_source_row(row)
        self.event_activated.emit(events[row])
        return True

    def _update_nav(self) -> None:
        total = self.model.rowCount()
        row = self._selected_source_row()
        self.nav_label.setText(f"{row + 1} / {total}" if total and row >= 0 else (f"– / {total}" if total else "–"))
        self.btn_prev.setEnabled(total > 0 and row != 0)
        self.btn_next.setEnabled(total > 0 and row != total - 1)
        self.btn_annotate.setEnabled(row >= 0 and self._host.annotation_store() is not None)
        self.btn_export.setEnabled(total > 0)

    # ------------------------------------------------------------ 摘要 / 提示 --
    def _set_notice(self, kind: str, text: str, *args: Any, **kwargs: Any) -> None:
        # Keep the Chinese source and its format arguments so a live language
        # switch can re-render the notice (the text itself is not a widget).
        self._notice = (kind, text, args, kwargs)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        kind, text = "info", ""
        if self.runner.busy:
            kind = "run"
            text = i18n.tr("正在检索… {s:.1f} s").format(s=time.monotonic() - self._pending_started)
        elif self._notice is not None:
            kind, source, args, kwargs = self._notice
            text = i18n.tr(source)
            if args or kwargs:
                text = text.format(*args, **kwargs)
        elif self._result is not None and self.is_stale():
            kind, text = "warn", i18n.tr("条件已修改，结果待更新")
        elif self._result is not None:
            total = len(self._result.events)
            if total == 1:
                text = i18n.tr("共 1 个事件")
            elif total:
                text = i18n.tr("共 {total} 个事件").format(total=total)
            else:
                text = i18n.tr("没有符合条件的事件")
            event = self.selected_event()
            if self._collapsed and event is not None:
                text += "  ·  " + i18n.tr("当前 {a:.3f}–{b:.3f} s，持续 {d:.3f} s").format(
                    a=logic.event_start(event), b=logic.event_end(event), d=logic.event_duration(event)
                )
        else:
            text = i18n.tr("设置条件后点击「检索」")
        if self._result is not None and self._notice is None and not self.runner.busy:
            self.scope_label.setText(self._result_scope_text())
            self.scope_label.setToolTip(self._result.query.summary(self._result.unit))
        elif self._result is None:
            self.scope_label.setText("")
        self.summary.setText(text)
        self.summary.setToolTip(text)
        self.summary.setProperty("kind", kind)
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)

    def _result_scope_text(self) -> str:
        res = self._result
        if res is None:
            return ""
        names = {logic.SCOPE_FULL: i18n.tr("全量"), logic.SCOPE_VIEW: i18n.tr("视窗"),
                 logic.SCOPE_AB: i18n.tr("A/B"), logic.SCOPE_CUSTOM: i18n.tr("自定义")}
        span = f"{res.range[0]:.3f}–{res.range[1]:.3f} s" if res.range else ""
        return i18n.tr("结果范围：{name} {span} · {t:.2f}s").format(
            name=names.get(res.query.scope, ""), span=span, t=res.elapsed
        )

    # ------------------------------------------------------------ 标注 / 导出 --
    def annotate_selected(self) -> bool:
        event, store = self.selected_event(), self._host.annotation_store()
        if event is None or store is None or self._host.quiet_dialogs():
            return False
        start, end = logic.event_start(event), logic.event_end(event)
        dialog = AnnotationEditDialog(
            self, start=start, end=max(start, end),
            label=logic.annotation_default_label(event), peak=logic.event_peak(event),
        )
        if dialog.exec() != dialog.DialogCode.Accepted:
            return False
        annotation = dialog.annotation()
        if annotation is None:
            return False
        try:
            store.add(annotation)
        except ValueError as exc:
            self._set_notice("error", str(exc))
            return False
        self.annotation_added.emit(annotation)
        self._set_notice("info", "已添加事件标注：{label}", label=annotation.display_label)
        return True

    def is_annotated(self, event: dict[str, Any]) -> bool:
        store = self._host.annotation_store()
        if store is None:
            return False
        a, b = logic.event_start(event), logic.event_end(event)
        return any(abs(x.start - a) < 1e-6 and abs(x.end - b) < 1e-6 for x in store.annotations())

    def export_csv(self, path: str | None = None) -> Path | None:
        """导出**完整**结果（与表格排序无关）。"""
        events = self.model.events()
        if not events:
            return None
        if path is None:
            if self._host.quiet_dialogs():
                return None
            sig = (self._result.query.signal if self._result else "events").split("/")[-1]
            path, _ = QFileDialog.getSaveFileName(
                self, i18n.tr("导出事件检索结果"), f"events_{sig}.csv", i18n.tr("CSV 文件 (*.csv)")
            )
            if not path:
                return None
        try:
            saved = logic.write_events_csv(path, events)
        except OSError as exc:
            self._set_notice("error", "导出失败：{detail}", detail=exc)
            return None
        self.last_export_path = saved
        self._set_notice("info", "已导出 {n} 条事件到：{path}", n=len(events), path=saved)
        return saved

    # ------------------------------------------------------------ 列宽 --
    def _on_section_resized(self, *_args: Any) -> None:
        if self._restoring or self._result is None:
            return
        self._widths[self._result.query.mode] = [
            int(self.table.columnWidth(c)) for c in range(self.model.columnCount())
        ]
        self.state_changed.emit()

    def _restore_widths(self, mode: str) -> None:
        defaults = {
            model_mod.COL_INDEX: 44, model_mod.COL_START: 92, model_mod.COL_END: 92,
            model_mod.COL_DURATION: 84, model_mod.COL_PEAK: 100, model_mod.COL_PEAK_TIME: 104,
            model_mod.COL_SAMPLES: 72, model_mod.COL_CHANGE: 220, model_mod.COL_NOTE: 52,
        }
        saved = self._widths.get(mode)
        self._restoring = True
        try:
            for col in range(self.model.columnCount()):
                key = self.model.column_key(col)
                width = defaults.get(key, 90)
                if saved and col < len(saved):
                    width = max(40, min(900, int(saved[col])))
                self.table.setColumnWidth(col, width)
        finally:
            self._restoring = False
        self._ensure_header_widths()

    def _ensure_header_widths(self) -> None:
        """按当前语言把列宽抬到至少能完整显示表头（用户拖拉过的更宽列宽保留）。"""
        header = self.table.horizontalHeader()
        metrics = header.fontMetrics()
        was_restoring = self._restoring
        self._restoring = True
        try:
            for col in range(self.model.columnCount()):
                text = str(
                    self.model.headerData(col, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) or ""
                )
                needed = min(320, metrics.horizontalAdvance(text) + 24)
                if self.table.columnWidth(col) < needed:
                    self.table.setColumnWidth(col, needed)
        finally:
            self._restoring = was_restoring

    # ------------------------------------------------------------ 持久化 --
    def state(self) -> dict[str, Any]:
        sort_col = self.table.horizontalHeader().sortIndicatorSection()
        return {
            "query": self.form.query().to_dict(),
            "collapsed": self._collapsed,
            "cond_collapsed": self._cond_collapsed,
            "context_s": self.context_seconds(),
            "widths": {k: list(v) for k, v in self._widths.items()},
            "sort": [sort_col, int(self.table.horizontalHeader().sortIndicatorOrder().value)],
            **self._store.to_payload(),
        }

    def restore_state(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        self._store = logic.SearchStore.from_payload(data)
        self.form.set_history(self._store.history_queries())
        self.form.set_presets({k: logic.SearchQuery.from_dict(v) for k, v in self._store.presets.items()})
        context = data.get("context_s")
        if logic.is_number(context):
            self.context_spin.setValue(float(context))
        widths = data.get("widths")
        if isinstance(widths, dict):
            self._widths = {str(k): [int(x) for x in v if logic.is_number(x)]
                            for k, v in widths.items() if isinstance(v, list)}
        query = logic.SearchQuery.from_dict(data.get("query"))
        if query.signal and self.form.has_signals():
            self.apply_query(query)
        self.set_conditions_collapsed(bool(data.get("cond_collapsed", False)))
        self.set_collapsed(bool(data.get("collapsed", False)))

    # ------------------------------------------------------------ 显示 --
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._drift.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._drift.stop()

    def _retranslate_chrome(self) -> None:
        self.header.retranslate(conditions_collapsed=self._cond_collapsed, floating=self._floating)

    def apply_language(self) -> None:
        self.retranslate()

    def retranslate(self) -> None:
        self.form.retranslate()
        self._retranslate_chrome()
        self.footer.retranslate()
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, max(0, self.model.columnCount() - 1))
        self._ensure_header_widths()
        self._refresh_summary()

    def apply_theme(self) -> None:
        self.setStyleSheet(event_search_style.stylesheet())
        # setStyleSheet 后 QSS 的 min-width 会覆盖刚按文案算出的组合框最小宽
        self.form.refit_widths()
        self._retranslate_chrome()
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, max(0, self.model.columnCount() - 1))
        self._ensure_header_widths()


__all__ = ["EventSearchHost", "EventSearchPanel"]
