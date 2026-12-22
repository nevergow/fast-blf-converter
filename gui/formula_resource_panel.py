"""Right-hand tabbed resource browser for the redesigned Formula Editor (Roadmap N8).

Implements the 4 clean underline tabs from the design mockups (`01`..`10`):
- 信号 (Signals): searchable 2-line rows (`∿ Name` + unit + `+`, `CH1 / Message`), drag & double-click.
- 变量 (Variables): searchable + `+ 新建变量`, collapsible `可用变量` and `待绑定` groups with
  `ƒ` prefix, formula preview, `...` menu, and `选择信号` rebind trigger.
- 函数 (Functions): searchable, 2-column `函数 | 用途与用法` layout with collapsible categories
  (`时序计算` expanded by default; `数学与条件` & `多信号聚合` collapsed until opened/searched),
  drag & double-click inserts template with cursor inside parentheses.
- 模板 (Templates): searchable, collapsible `我的模板` (with `...` edit/delete & `应用`) and
  `内置模板` (preserving all 16 `COMPUTED_PRESETS` with `应用`).
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import formula_catalog
    import formula_editor_widget
    import formula_templates
    import theme_loader
    import theme_tokens
except ImportError:
    from gui import (
        formula_catalog,
        formula_editor_widget,
        formula_templates,
        theme_loader,
        theme_tokens,
    )


class _DraggableRow(QFrame):
    """Clickable, double-clickable, and draggable resource row."""

    activated = Signal()

    def __init__(self, drag_payload: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_payload = drag_payload
        self._press_pos: QPoint | None = None
        self.setObjectName("formulaResourceRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001
        if (
            self._press_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and self._drag_payload
        ):
            dist = (event.position().toPoint() - self._press_pos).manhattanLength()
            if dist >= QApplication.startDragDistance():
                self._press_pos = None
                drag = QDrag(self)
                md = QMimeData()
                md.setData(formula_editor_widget.MIME_FORMULA_TOKEN, self._drag_payload.encode("utf-8"))
                md.setText(self._drag_payload.split("\x1f", 1)[0])
                drag.setMimeData(md)
                drag.exec(Qt.DropAction.CopyAction)
                return
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _CollapsibleSection(QWidget):
    """Collapsible category header with count badge and chevron (`01`/`08`/`09`)."""

    def __init__(self, title: str, count: int, *, expanded: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._expanded = bool(expanded)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 4)
        outer.setSpacing(2)

        self.header_btn = QPushButton(self)
        self.header_btn.setObjectName("formulaSectionHeader")
        self.header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_btn.setFlat(True)
        self.header_btn.setFixedHeight(30)
        hdr_lay = QHBoxLayout(self.header_btn)
        hdr_lay.setContentsMargins(10, 0, 10, 0)
        hdr_lay.setSpacing(6)
        self.lbl_title = QLabel(title, self.header_btn)
        self.lbl_title.setObjectName("formulaSectionTitle")
        self.lbl_count = QLabel(str(count), self.header_btn)
        self.lbl_count.setObjectName("formulaSectionCount")
        self.lbl_chev = QLabel("⌄" if self._expanded else "›", self.header_btn)
        self.lbl_chev.setObjectName("formulaSectionChev")
        hdr_lay.addWidget(self.lbl_title, 1)
        hdr_lay.addWidget(self.lbl_count, 0)
        hdr_lay.addWidget(self.lbl_chev, 0)
        self.header_btn.clicked.connect(self.toggle)
        outer.addWidget(self.header_btn)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 2, 0, 2)
        self.body_layout.setSpacing(1)
        self.body.setVisible(self._expanded)
        outer.addWidget(self.body)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.body.setVisible(self._expanded)
        self.lbl_chev.setText("⌄" if self._expanded else "›")

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)


class FormulaResourcePanel(QFrame):
    """Right-hand 4-tab resource browser matching the design mockups."""

    insert_token_requested = Signal(str, int)  # (text, cursor_offset)
    apply_builtin_preset = Signal(str)  # preset.id
    apply_user_template = Signal(object)  # FormulaTemplate
    edit_user_template = Signal(object)  # FormulaTemplate
    delete_user_template = Signal(str)  # template.id
    new_variable_requested = Signal()
    edit_variable_requested = Signal(str)  # variable.id
    delete_variable_requested = Signal(str)  # variable.id
    rebind_variable_requested = Signal(str)  # variable.id

    TAB_SIGNALS = 0
    TAB_VARIABLES = 1
    TAB_FUNCTIONS = 2
    TAB_TEMPLATES = 3

    def __init__(
        self,
        *,
        signals: list[dict[str, Any]],
        builtin_presets: tuple[Any, ...],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("formulaResourcePanel")
        self._signals = list(signals or [])
        self._builtin_presets = tuple(builtin_presets or ())
        self._user_templates: list[formula_templates.FormulaTemplate] = []
        self._variables: list[dict[str, Any]] = []
        self._unbound_vars: list[dict[str, Any]] = []
        self._sig_name_counts: dict[str, int] = {}
        for s in self._signals:
            nm = str(s.get("signal") or "").strip()
            if nm:
                self._sig_name_counts[nm] = self._sig_name_counts.get(nm, 0) + 1

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(10)

        # ---- Top 4 underline tabs ----
        tab_bar = QFrame(self)
        tab_bar.setObjectName("formulaTabBar")
        tab_lay = QHBoxLayout(tab_bar)
        tab_lay.setContentsMargins(0, 0, 0, 0)
        tab_lay.setSpacing(18)
        self._tab_buttons: list[QPushButton] = []
        for idx, label in enumerate(("信号", "变量", "函数", "模板")):
            btn = QPushButton(label, tab_bar)
            btn.setObjectName("formulaTabBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFlat(True)
            btn.clicked.connect(lambda _c=False, i=idx: self.set_current_tab(i))
            tab_lay.addWidget(btn)
            self._tab_buttons.append(btn)
        tab_lay.addStretch(1)
        root.addWidget(tab_bar)

        # ---- Stacked tab pages ----
        self.stack = QStackedWidget(self)
        self._page_signals = self._build_signals_page()
        self._page_variables = self._build_variables_page()
        self._page_functions = self._build_functions_page()
        self._page_templates = self._build_templates_page()
        self.stack.addWidget(self._page_signals)
        self.stack.addWidget(self._page_variables)
        self.stack.addWidget(self._page_functions)
        self.stack.addWidget(self._page_templates)
        root.addWidget(self.stack, 1)

        # ---- Footer hint ----
        self.lbl_footer_hint = QLabel("", self)
        self.lbl_footer_hint.setObjectName("formulaPanelHint")
        root.addWidget(self.lbl_footer_hint)

        self.refresh_signals()
        self.refresh_functions()
        self.refresh_templates()
        self.refresh_variables()
        self.set_current_tab(self.TAB_FUNCTIONS)
        self.apply_theme()

    def _token_for_signal(self, sig: dict[str, Any]) -> str:
        nm = str(sig.get("signal") or "").strip()
        key = str(sig.get("key") or "").strip()
        if nm and self._sig_name_counts.get(nm, 0) == 1 and "[" not in nm and "]" not in nm:
            return f"[{nm}]"
        return f"[{key}]"

    def set_current_tab(self, idx: int) -> None:
        idx = max(0, min(3, int(idx)))
        self.stack.setCurrentIndex(idx)
        for i, b in enumerate(self._tab_buttons):
            b.setChecked(i == idx)
            b.setProperty("active", "true" if i == idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)
        hints = {
            self.TAB_SIGNALS: "拖入或双击信号，插入光标位置",
            self.TAB_VARIABLES: "拖入或双击变量，插入其计算结果",
            self.TAB_FUNCTIONS: "双击或拖入函数，自动填入参数模板",
            self.TAB_TEMPLATES: "应用模板后可重新选择输入信号",
        }
        self.lbl_footer_hint.setText(hints.get(idx, ""))

    def current_tab(self) -> int:
        return int(self.stack.currentIndex())

    # ---- Page builders ----
    def _make_scroll_container(self, parent: QWidget) -> tuple[QScrollArea, QVBoxLayout]:
        sa = QScrollArea(parent)
        sa.setObjectName("formulaResourceScroll")
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget(sa)
        inner.setObjectName("formulaResourceScrollInner")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 2, 0)
        lay.setSpacing(4)
        sa.setWidget(inner)
        return sa, lay

    def _clear_layout(self, lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _build_signals_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.edit_sig_search = QLineEdit(page)
        self.edit_sig_search.setObjectName("formulaSearchInput")
        self.edit_sig_search.setPlaceholderText("搜索信号名、报文或通道...")
        self.edit_sig_search.setClearButtonEnabled(True)
        self.edit_sig_search.textChanged.connect(self.refresh_signals)
        lay.addWidget(self.edit_sig_search)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        lbl_h = QLabel("可用信号", page)
        lbl_h.setObjectName("formulaSubHeader")
        self.lbl_sig_count = QLabel("0 项", page)
        self.lbl_sig_count.setObjectName("formulaSubHeader")
        hdr.addWidget(lbl_h, 1)
        hdr.addWidget(self.lbl_sig_count, 0)
        lay.addLayout(hdr)

        sa, self._sig_list_lay = self._make_scroll_container(page)
        lay.addWidget(sa, 1)
        return page

    def _build_variables_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.edit_var_search = QLineEdit(page)
        self.edit_var_search.setObjectName("formulaSearchInput")
        self.edit_var_search.setPlaceholderText("搜索变量名或表达式...")
        self.edit_var_search.setClearButtonEnabled(True)
        self.edit_var_search.textChanged.connect(self.refresh_variables)
        top.addWidget(self.edit_var_search, 1)

        self.btn_new_var = QPushButton("+ 新建变量", page)
        self.btn_new_var.setObjectName("formulaSecondaryBtn")
        self.btn_new_var.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_var.clicked.connect(self.new_variable_requested.emit)
        top.addWidget(self.btn_new_var, 0)
        lay.addLayout(top)

        sa, self._var_list_lay = self._make_scroll_container(page)
        lay.addWidget(sa, 1)
        return page

    def _build_functions_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.edit_fn_search = QLineEdit(page)
        self.edit_fn_search.setObjectName("formulaSearchInput")
        self.edit_fn_search.setPlaceholderText("搜索函数名称或用途...")
        self.edit_fn_search.setClearButtonEnabled(True)
        self.edit_fn_search.textChanged.connect(self.refresh_functions)
        lay.addWidget(self.edit_fn_search)

        cols = QHBoxLayout()
        cols.setContentsMargins(4, 0, 4, 0)
        c1 = QLabel("函数", page)
        c1.setObjectName("formulaSubHeader")
        c1.setFixedWidth(106)
        c2 = QLabel("用途与用法", page)
        c2.setObjectName("formulaSubHeader")
        cols.addWidget(c1, 0)
        cols.addWidget(c2, 1)
        lay.addLayout(cols)

        sa, self._fn_list_lay = self._make_scroll_container(page)
        lay.addWidget(sa, 1)
        return page

    def _build_templates_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.edit_tpl_search = QLineEdit(page)
        self.edit_tpl_search.setObjectName("formulaSearchInput")
        self.edit_tpl_search.setPlaceholderText("搜索模板名称或用途...")
        self.edit_tpl_search.setClearButtonEnabled(True)
        self.edit_tpl_search.textChanged.connect(self.refresh_templates)
        lay.addWidget(self.edit_tpl_search)

        sa, self._tpl_list_lay = self._make_scroll_container(page)
        lay.addWidget(sa, 1)
        return page

    # ---- Populate views ----
    def refresh_signals(self) -> None:
        self._clear_layout(self._sig_list_lay)
        needle = self.edit_sig_search.text().strip().lower()
        pal = theme_tokens.current()
        matched = 0
        for s in self._signals:
            nm = str(s.get("signal") or s.get("key") or "")
            msg = str(s.get("message") or "")
            ch = str(s.get("channel") or "1")
            unit = str(s.get("unit") or "")
            key = str(s.get("key") or "")
            if needle:
                hay = f"{nm} {msg} ch{ch} {unit} {key}".lower()
                if needle not in hay:
                    continue
            matched += 1
            tok = self._token_for_signal(s)
            row = _DraggableRow(tok, self)
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(8, 6, 6, 6)
            row_lay.setSpacing(6)

            left = QVBoxLayout()
            left.setContentsMargins(0, 0, 0, 0)
            left.setSpacing(1)
            lbl_n = QLabel(f"∿  {nm}", row)
            lbl_n.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12.5px; background: transparent;")
            sub_txt = f"CH{ch} / {msg}" if msg else key
            lbl_s = QLabel(sub_txt, row)
            lbl_s.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
            left.addWidget(lbl_n)
            left.addWidget(lbl_s)
            row_lay.addLayout(left, 1)

            if unit:
                lbl_u = QLabel(unit, row)
                lbl_u.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
                row_lay.addWidget(lbl_u, 0, Qt.AlignmentFlag.AlignTop)

            btn_add = QToolButton(row)
            btn_add.setObjectName("formulaPlusBtn")
            btn_add.setText("+")
            btn_add.setFixedSize(22, 22)
            btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_add.clicked.connect(lambda _c=False, t=tok: self.insert_token_requested.emit(t, 0))
            row.activated.connect(lambda t=tok: self.insert_token_requested.emit(t, 0))
            row_lay.addWidget(btn_add, 0, Qt.AlignmentFlag.AlignVCenter)
            self._sig_list_lay.addWidget(row)

        self.lbl_sig_count.setText(f"{matched} 项")
        self._sig_list_lay.addStretch(1)

    def set_variables_data(
        self,
        ready_vars: list[dict[str, Any]],
        unbound_vars: list[dict[str, Any]],
    ) -> None:
        self._variables = list(ready_vars or [])
        self._unbound_vars = list(unbound_vars or [])
        self.refresh_variables()

    def refresh_variables(self) -> None:
        self._clear_layout(self._var_list_lay)
        needle = self.edit_var_search.text().strip().lower()
        pal = theme_tokens.current()
        mono = theme_loader.mono_font_family()

        def _matches(v: dict[str, Any]) -> bool:
            if not needle:
                return True
            hay = " ".join(
                str(v.get(k) or "") for k in ("name", "description", "expr", "unit")
            ).lower()
            return needle in hay

        ready = [v for v in self._variables if _matches(v)]
        unbound = [v for v in self._unbound_vars if _matches(v)]

        sec_ready = _CollapsibleSection("可用变量", len(ready), expanded=True, parent=self)
        if not ready:
            empty = QLabel("暂无可用计算变量，可点击「存为...」或「+ 新建变量」创建", sec_ready.body)
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {pal.text_muted}; font-size: 11.5px; padding: 8px 6px;")
            sec_ready.body_layout.addWidget(empty)
        for v in ready:
            vid = str(v.get("id") or "")
            vname = str(v.get("name") or "")
            vunit = str(v.get("unit") or "")
            vdesc = str(v.get("description") or "")
            vexpr = str(v.get("expr") or "")
            tok = f"[{vname}]"
            row = _DraggableRow(tok, sec_ready.body)
            rv = QVBoxLayout(row)
            rv.setContentsMargins(8, 7, 6, 7)
            rv.setSpacing(2)

            line1 = QHBoxLayout()
            line1.setContentsMargins(0, 0, 0, 0)
            line1.setSpacing(6)
            lbl_n = QLabel(f"ƒ  {vname}", row)
            lbl_n.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12.5px; background: transparent;")
            line1.addWidget(lbl_n, 1)
            if vunit:
                lbl_u = QLabel(vunit, row)
                lbl_u.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
                line1.addWidget(lbl_u, 0)
            btn_add = QToolButton(row)
            btn_add.setObjectName("formulaPlusBtn")
            btn_add.setText("+")
            btn_add.setFixedSize(22, 22)
            btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_add.clicked.connect(lambda _c=False, t=tok: self.insert_token_requested.emit(t, 0))
            line1.addWidget(btn_add, 0)
            rv.addLayout(line1)

            if vdesc:
                lbl_d = QLabel(vdesc, row)
                lbl_d.setStyleSheet(f"color: {pal.text_secondary}; font-size: 11px; background: transparent;")
                rv.addWidget(lbl_d)

            line3 = QHBoxLayout()
            line3.setContentsMargins(0, 0, 0, 0)
            lbl_e = QLabel(vexpr, row)
            lbl_e.setStyleSheet(
                f"color: {pal.accent}; font-family: '{mono}'; font-size: 11px; background: transparent;"
            )
            line3.addWidget(lbl_e, 1)
            btn_more = QToolButton(row)
            btn_more.setObjectName("formulaPlusBtn")
            btn_more.setText("···")
            btn_more.setFixedSize(24, 20)
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_more.clicked.connect(lambda _c=False, b=btn_more, _vid=vid: self._open_var_menu(b, _vid))
            line3.addWidget(btn_more, 0)
            rv.addLayout(line3)

            row.activated.connect(lambda t=tok: self.insert_token_requested.emit(t, 0))
            sec_ready.body_layout.addWidget(row)
        self._var_list_lay.addWidget(sec_ready)

        if unbound:
            sec_un = _CollapsibleSection("待绑定", len(unbound), expanded=True, parent=self)
            for v in unbound:
                vid = str(v.get("id") or "")
                vname = str(v.get("name") or "")
                missing_n = int(v.get("missing_count") or 1)
                card = QFrame(sec_un.body)
                card.setObjectName("formulaResourceRow")
                cv = QVBoxLayout(card)
                cv.setContentsMargins(8, 7, 8, 7)
                cv.setSpacing(3)
                top = QHBoxLayout()
                lbl_n = QLabel(f"ƒ  {vname}", card)
                lbl_n.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12.5px; background: transparent;")
                lbl_badge = QLabel("待绑定", card)
                lbl_badge.setStyleSheet(f"color: {pal.warning}; font-weight: 600; font-size: 11px; background: transparent;")
                top.addWidget(lbl_n, 1)
                top.addWidget(lbl_badge, 0)
                cv.addLayout(top)

                lbl_m = QLabel(f"当前 DBC 缺少 {missing_n} 个输入信号", card)
                lbl_m.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
                cv.addWidget(lbl_m)

                btn_rebind = QPushButton("选择信号", card)
                btn_rebind.setObjectName("formulaLinkBtn")
                btn_rebind.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_rebind.setFlat(True)
                btn_rebind.clicked.connect(lambda _c=False, _vid=vid: self.rebind_variable_requested.emit(_vid))
                cv.addWidget(btn_rebind, 0, Qt.AlignmentFlag.AlignLeft)
                sec_un.body_layout.addWidget(card)
            self._var_list_lay.addWidget(sec_un)

        self._var_list_lay.addStretch(1)

    def _open_var_menu(self, anchor: QWidget, var_id: str) -> None:
        menu = QMenu(self)
        act_edit = menu.addAction("编辑变量")
        act_del = menu.addAction("删除变量")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
        if chosen is act_edit:
            self.edit_variable_requested.emit(var_id)
        elif chosen is act_del:
            self.delete_variable_requested.emit(var_id)

    def refresh_functions(self) -> None:
        self._clear_layout(self._fn_list_lay)
        needle = self.edit_fn_search.text().strip()
        groups = formula_catalog.functions_by_category(needle)
        pal = theme_tokens.current()
        mono = theme_loader.mono_font_family()

        for idx, (cat, items) in enumerate(groups):
            if needle and not items:
                continue
            # Match `01-functions-light.png`: 时序计算 expanded by default, others collapsed (unless searching)
            expanded = True if needle else (idx == 0)
            sec = _CollapsibleSection(cat, len(items), expanded=expanded, parent=self)
            for fn in items:
                payload = f"{fn.insert_template}\x1f{fn.cursor_offset}"
                row = _DraggableRow(payload, sec.body)
                rl = QHBoxLayout(row)
                rl.setContentsMargins(8, 6, 6, 6)
                rl.setSpacing(8)

                col1 = QVBoxLayout()
                col1.setContentsMargins(0, 0, 0, 0)
                col1.setSpacing(1)
                lbl_fn = QLabel(fn.name, row)
                lbl_fn.setStyleSheet(
                    f"color: {pal.text_primary}; font-family: '{mono}'; font-weight: 600; font-size: 12.5px; background: transparent;"
                )
                lbl_sig = QLabel(fn.signature, row)
                lbl_sig.setStyleSheet(
                    f"color: {pal.text_muted}; font-family: '{mono}'; font-size: 11px; background: transparent;"
                )
                col1.addWidget(lbl_fn)
                col1.addWidget(lbl_sig)
                c1_wrap = QWidget(row)
                c1_wrap.setStyleSheet("background: transparent;")
                c1_wrap.setLayout(col1)
                c1_wrap.setFixedWidth(96)
                rl.addWidget(c1_wrap, 0)

                col2 = QVBoxLayout()
                col2.setContentsMargins(0, 0, 0, 0)
                col2.setSpacing(1)
                lbl_sum = QLabel(fn.summary, row)
                lbl_sum.setStyleSheet(f"color: {pal.text_primary}; font-size: 12px; background: transparent;")
                lbl_ex = QLabel(fn.example, row)
                lbl_ex.setStyleSheet(
                    f"color: {pal.accent}; font-family: '{mono}'; font-size: 11px; background: transparent;"
                )
                col2.addWidget(lbl_sum)
                col2.addWidget(lbl_ex)
                rl.addLayout(col2, 1)

                btn_add = QToolButton(row)
                btn_add.setObjectName("formulaPlusBtn")
                btn_add.setText("+")
                btn_add.setFixedSize(22, 22)
                btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_add.clicked.connect(
                    lambda _c=False, t=fn.insert_template, o=fn.cursor_offset: self.insert_token_requested.emit(t, o)
                )
                row.activated.connect(
                    lambda t=fn.insert_template, o=fn.cursor_offset: self.insert_token_requested.emit(t, o)
                )
                rl.addWidget(btn_add, 0, Qt.AlignmentFlag.AlignVCenter)
                sec.body_layout.addWidget(row)

            self._fn_list_lay.addWidget(sec)
        self._fn_list_lay.addStretch(1)

    def refresh_templates(self) -> None:
        self._user_templates = formula_templates.load_templates()
        self._clear_layout(self._tpl_list_lay)
        needle = self.edit_tpl_search.text().strip().lower()
        pal = theme_tokens.current()
        mono = theme_loader.mono_font_family()

        my_tpls = [
            t
            for t in self._user_templates
            if not needle or needle in f"{t.name} {t.description} {t.expr} {t.unit}".lower()
        ]
        sec_my = _CollapsibleSection("我的模板", len(my_tpls), expanded=True, parent=self)
        if not my_tpls:
            lbl_empty = QLabel("暂时没有自定义模板", sec_my.body)
            lbl_empty.setStyleSheet(f"color: {pal.text_muted}; font-size: 12px; padding: 10px 8px;")
            sec_my.body_layout.addWidget(lbl_empty)
        for tpl in my_tpls:
            card = QFrame(sec_my.body)
            card.setObjectName("formulaResourceRow")
            cv = QVBoxLayout(card)
            cv.setContentsMargins(8, 7, 8, 7)
            cv.setSpacing(2)

            top = QHBoxLayout()
            lbl_n = QLabel(tpl.name, card)
            lbl_n.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12.5px; background: transparent;")
            top.addWidget(lbl_n, 1)

            btn_more = QToolButton(card)
            btn_more.setObjectName("formulaPlusBtn")
            btn_more.setText("···")
            btn_more.setFixedSize(24, 20)
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_more.clicked.connect(lambda _c=False, b=btn_more, _t=tpl: self._open_tpl_menu(b, _t))
            top.addWidget(btn_more, 0)
            cv.addLayout(top)

            mid = QHBoxLayout()
            ph_info = f"{len(tpl.placeholders)} 个待绑定信号" if tpl.bind_mode == "rebind" else "保留信号引用"
            sub_parts = [ph_info]
            if tpl.unit:
                sub_parts.append(tpl.unit)
            if tpl.description:
                sub_parts.append(tpl.description)
            lbl_sub = QLabel(" · ".join(sub_parts), card)
            lbl_sub.setWordWrap(True)
            lbl_sub.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
            mid.addWidget(lbl_sub, 1)

            btn_apply = QPushButton("应用", card)
            btn_apply.setObjectName("formulaLinkBtn")
            btn_apply.setFixedWidth(40)
            btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_apply.setFlat(True)
            btn_apply.clicked.connect(lambda _c=False, _t=tpl: self.apply_user_template.emit(_t))
            mid.addWidget(btn_apply, 0)
            cv.addLayout(mid)

            lbl_e = QLabel(tpl.expr, card)
            lbl_e.setWordWrap(True)
            lbl_e.setStyleSheet(f"color: {pal.accent}; font-family: '{mono}'; font-size: 11px; background: transparent;")
            cv.addWidget(lbl_e)
            sec_my.body_layout.addWidget(card)
        self._tpl_list_lay.addWidget(sec_my)

        builtins = [
            p
            for p in self._builtin_presets
            if not needle or needle in f"{p.label} {p.description} {p.expr} {p.default_unit}".lower()
        ]
        sec_bi = _CollapsibleSection("内置模板", len(builtins), expanded=True, parent=self)
        for p in builtins:
            card = QFrame(sec_bi.body)
            card.setObjectName("formulaResourceRow")
            ch = QHBoxLayout(card)
            ch.setContentsMargins(8, 7, 8, 7)
            ch.setSpacing(8)
            lv = QVBoxLayout()
            lv.setContentsMargins(0, 0, 0, 0)
            lv.setSpacing(2)
            lbl_n = QLabel(p.label, card)
            lbl_n.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12.5px; background: transparent;")
            lbl_d = QLabel(p.description, card)
            lbl_d.setWordWrap(True)
            lbl_d.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
            lbl_e = QLabel(p.expr, card)
            lbl_e.setWordWrap(True)
            lbl_e.setStyleSheet(f"color: {pal.text_secondary}; font-family: '{mono}'; font-size: 11px; background: transparent;")
            lv.addWidget(lbl_n)
            lv.addWidget(lbl_d)
            lv.addWidget(lbl_e)
            ch.addLayout(lv, 1)

            btn_apply = QPushButton("应用", card)
            btn_apply.setObjectName("formulaLinkBtn")
            btn_apply.setFixedWidth(40)
            btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_apply.setFlat(True)
            btn_apply.clicked.connect(lambda _c=False, pid=p.id: self.apply_builtin_preset.emit(pid))
            ch.addWidget(btn_apply, 0, Qt.AlignmentFlag.AlignVCenter)
            sec_bi.body_layout.addWidget(card)
        self._tpl_list_lay.addWidget(sec_bi)
        self._tpl_list_lay.addStretch(1)

    def _open_tpl_menu(self, anchor: QWidget, tpl: formula_templates.FormulaTemplate) -> None:
        menu = QMenu(self)
        act_edit = menu.addAction("编辑模板信息")
        act_del = menu.addAction("删除模板")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
        if chosen is act_edit:
            self.edit_user_template.emit(tpl)
        elif chosen is act_del:
            self.delete_user_template.emit(tpl.id)

    def apply_theme(self, mode: str | None = None) -> None:
        pal = theme_tokens.palette_for(mode)
        is_dark = pal.mode == theme_tokens.DARK_MODE
        panel_bg = "#1B1B19" if is_dark else "#F8F7F4"
        sec_bg = "#252522" if is_dark else "#ECEAE4"
        input_bg = "#222220" if is_dark else "#FFFFFF"
        row_hover = "#242A30" if is_dark else "#EDF3F8"
        self.setStyleSheet(
            f"""
            QFrame#formulaResourcePanel {{
                background: {panel_bg};
                border-left: 1px solid {pal.border};
            }}
            QFrame#formulaTabBar {{
                border-bottom: 1px solid {pal.border};
                background: transparent;
            }}
            QPushButton#formulaTabBtn {{
                color: {pal.text_secondary};
                font-size: 13px;
                font-weight: 500;
                padding: 4px 2px 8px 2px;
                border: none;
                border-bottom: 2px solid transparent;
                background: transparent;
            }}
            QPushButton#formulaTabBtn[active="true"] {{
                color: {pal.text_primary};
                font-weight: 600;
                border-bottom: 2px solid {pal.accent};
            }}
            QLineEdit#formulaSearchInput {{
                background: {input_bg};
                color: {pal.text_primary};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 12.5px;
            }}
            QLineEdit#formulaSearchInput:focus {{
                border: 1px solid {pal.accent};
            }}
            QLabel#formulaSubHeader {{
                color: {pal.text_muted};
                font-size: 11px;
                background: transparent;
            }}
            QScrollArea#formulaResourceScroll, QWidget#formulaResourceScrollInner {{
                background: transparent;
                border: none;
            }}
            QScrollBar:vertical {{
                width: 6px;
                background: transparent;
                margin: 2px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {pal.border_hover};
                border-radius: 3px;
                min-height: 24px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QPushButton#formulaSectionHeader {{
                background: {sec_bg};
                border: none;
                border-radius: 6px;
                text-align: left;
            }}
            QLabel#formulaSectionTitle {{
                color: {pal.text_primary};
                font-size: 12px;
                font-weight: 600;
                background: transparent;
            }}
            QLabel#formulaSectionCount, QLabel#formulaSectionChev {{
                color: {pal.text_muted};
                font-size: 11.5px;
                background: transparent;
            }}
            QFrame#formulaResourceRow {{
                background: transparent;
                border-radius: 6px;
            }}
            QFrame#formulaResourceRow:hover {{
                background: {row_hover};
            }}
            QToolButton#formulaPlusBtn {{
                background: transparent;
                color: {pal.text_muted};
                border: none;
                border-radius: 4px;
                font-size: 14px;
                font-weight: 600;
            }}
            QToolButton#formulaPlusBtn:hover {{
                color: {pal.accent};
                background: {pal.hover};
            }}
            QPushButton#formulaLinkBtn {{
                color: {pal.accent};
                font-size: 12px;
                font-weight: 600;
                border: none;
                padding: 2px 4px;
                background: transparent;
            }}
            QPushButton#formulaLinkBtn:hover {{
                text-decoration: underline;
            }}
            QPushButton#formulaSecondaryBtn {{
                background: {input_bg};
                color: {pal.text_primary};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton#formulaSecondaryBtn:hover {{
                border-color: {pal.border_hover};
                background: {pal.hover};
            }}
            QLabel#formulaPanelHint {{
                color: {pal.text_muted};
                font-size: 11px;
                background: transparent;
            }}
            """
        )


__all__ = ["FormulaResourcePanel"]
