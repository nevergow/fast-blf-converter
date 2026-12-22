"""Unified multiline formula code editor widget with inline pills, autocomplete, and drag-drop (Roadmap N8).

Features:
- Line-number gutter matching the warm editorial light/dark design mockups (`01`..`10`).
- Syntax highlighting (functions, numeric literals, operators, inline `[Signal]`/`[Variable]` tokens).
- Visual rounded pill overlay painted over `[...]` tokens with `∿` wave mark for signals and
  italic `ƒ` mark for computed variables; clicking any pill emits `pill_clicked(...)` for the
  Signal Detail Popover (`05-signal-detail.png`).
- Live vertical blue drag-and-drop insertion indicator (`04-drag-insert.png`) accepting
  `application/x-fblf-formula-token` from the right-hand Signals/Variables/Functions lists.
- Smart autocomplete popup (`06-autocomplete.png`) triggered by `[`, identifier prefix, or Ctrl+Space.
- Full `QLineEdit` compatibility API (`.text()`, `.setText()`, `.insert()`, `.clear()`,
  `.cursorPosition()`, `.setCursorPosition()`, `.textChanged` signal) so existing callers & tests work seamlessly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

try:
    import formula_catalog
    import theme_loader
    import theme_tokens
except ImportError:
    from gui import formula_catalog, theme_loader, theme_tokens

MIME_FORMULA_TOKEN = "application/x-fblf-formula-token"
_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b")
_FUNC_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?=\()")
_OP_RE = re.compile(r"(==|!=|>=|<=|\+|-|\*|/|\^|>|<|\band\b|\bor\b|\bnot\b)")


@dataclass(frozen=True)
class CompletionCandidate:
    kind: str  # "signal" | "variable" | "function"
    title: str
    subtitle: str
    badge: str  # unit or signature
    insert_text: str
    cursor_offset: int = 0


def _editor_colors(mode: str | None = None) -> dict[str, QColor]:
    pal = theme_tokens.palette_for(mode)
    is_dark = pal.mode == theme_tokens.DARK_MODE
    if is_dark:
        return {
            "bg": QColor("#1A1A18"),
            "gutter_bg": QColor("#1A1A18"),
            "gutter_text": QColor("#6E6A63"),
            "text": QColor("#ECEAE4"),
            "func": QColor("#D7D3C8"),
            "num": QColor("#D4A154"),
            "op": QColor("#8F8B82"),
            "sig_pill_bg": QColor("#213241"),
            "sig_pill_border": QColor("#30495E"),
            "sig_pill_text": QColor("#8CC3E6"),
            "var_pill_bg": QColor("#25313C"),
            "var_pill_border": QColor("#3A5268"),
            "var_pill_text": QColor("#9AC8E8"),
            "err_pill_bg": QColor("#3A2322"),
            "err_pill_border": QColor("#6E3734"),
            "err_pill_text": QColor("#F09A92"),
            "drop_bar": QColor("#5DA7D6"),
        }
    return {
        "bg": QColor("#FFFFFF"),
        "gutter_bg": QColor("#FFFFFF"),
        "gutter_text": QColor("#A5A097"),
        "text": QColor("#1C1B19"),
        "func": QColor("#4A4741"),
        "num": QColor("#8F6212"),
        "op": QColor("#7B776F"),
        "sig_pill_bg": QColor("#EBF2F8"),
        "sig_pill_border": QColor("#D4E4F1"),
        "sig_pill_text": QColor("#245B7A"),
        "var_pill_bg": QColor("#EBF2F8"),
        "var_pill_border": QColor("#C6DCEC"),
        "var_pill_text": QColor("#1E506E"),
        "err_pill_bg": QColor("#FCECEB"),
        "err_pill_border": QColor("#F2C4C0"),
        "err_pill_text": QColor("#B93830"),
        "drop_bar": QColor("#245B7A"),
    }


class _FormulaSyntaxHighlighter(QSyntaxHighlighter):
    def __init__(self, doc: QTextDocument, editor: FormulaCodeEditor) -> None:
        super().__init__(doc)
        self._editor = editor
        self._colors = _editor_colors()

    def refresh_theme(self, mode: str | None = None) -> None:
        self._colors = _editor_colors(mode)
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        c = self._colors
        # Operators
        op_fmt = QTextCharFormat()
        op_fmt.setForeground(c["op"])
        for m in _OP_RE.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), op_fmt)

        # Numbers
        num_fmt = QTextCharFormat()
        num_fmt.setForeground(c["num"])
        for m in _NUM_RE.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), num_fmt)

        # Functions
        fn_fmt = QTextCharFormat()
        fn_fmt.setForeground(c["func"])
        for m in _FUNC_RE.finditer(text):
            self.setFormat(m.start(1), m.end(1) - m.start(1), fn_fmt)

        # Bracketed tokens: make underlying text transparent so our crisp custom pill overlay paints cleanly!
        for m in _BRACKET_RE.finditer(text):
            tok_fmt = QTextCharFormat()
            tok_fmt.setForeground(QColor(0, 0, 0, 0))
            self.setFormat(m.start(), m.end() - m.start(), tok_fmt)


class _LineNumberArea(QWidget):
    def __init__(self, editor: FormulaCodeEditor) -> None:
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:  # noqa: ANN001
        self._editor._paint_line_numbers(event)


class FormulaAutocompletePopup(QFrame):
    """Floating autocomplete list matching `06-autocomplete.png`."""

    item_chosen = Signal(object)  # CompletionCandidate

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("formulaAutocompletePopup")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(300)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.lbl_header = QLabel("匹配信号", self)
        self.lbl_header.setObjectName("formulaPopupHeader")
        lay.addWidget(self.lbl_header)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("formulaPopupList")
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        lay.addWidget(self.list_widget, 1)

        self.lbl_footer = QLabel("↑ ↓ 选择   Enter 插入", self)
        self.lbl_footer.setObjectName("formulaPopupFooter")
        lay.addWidget(self.lbl_footer)

        self._candidates: list[CompletionCandidate] = []
        self.apply_theme()

    def apply_theme(self, mode: str | None = None) -> None:
        pal = theme_tokens.palette_for(mode)
        is_dark = pal.mode == theme_tokens.DARK_MODE
        bg = "#232320" if is_dark else "#FFFFFF"
        border = pal.border_hover if is_dark else "#DCD8CE"
        sel_bg = "#2B3A47" if is_dark else "#EDF3F8"
        foot_bg = "#1E1E1C" if is_dark else "#F8F7F4"
        self.setStyleSheet(
            f"""
            QFrame#formulaAutocompletePopup {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QLabel#formulaPopupHeader {{
                color: {pal.text_muted};
                font-size: 11px;
                padding: 7px 12px 4px 12px;
                background: transparent;
            }}
            QListWidget#formulaPopupList {{
                background: transparent;
                border: none;
                outline: none;
                padding: 2px 4px;
            }}
            QListWidget#formulaPopupList::item {{
                border-radius: 6px;
                padding: 2px 4px;
            }}
            QListWidget#formulaPopupList::item:selected {{
                background: {sel_bg};
            }}
            QLabel#formulaPopupFooter {{
                color: {pal.text_muted};
                font-size: 11px;
                padding: 6px 12px;
                background: {foot_bg};
                border-top: 1px solid {pal.border};
                border-bottom-left-radius: 9px;
                border-bottom-right-radius: 9px;
            }}
            """
        )

    def set_candidates(self, header: str, candidates: list[CompletionCandidate]) -> None:
        self._candidates = list(candidates[:10])
        self.lbl_header.setText(header)
        self.list_widget.clear()
        pal = theme_tokens.current()
        for cand in self._candidates:
            item = QListWidgetItem(self.list_widget)
            item.setData(Qt.ItemDataRole.UserRole, cand)
            row_w = QWidget(self.list_widget)
            row_v = QVBoxLayout(row_w)
            row_v.setContentsMargins(8, 5, 8, 5)
            row_v.setSpacing(1)

            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(6)
            prefix = "∿ " if cand.kind == "signal" else ("ƒ " if cand.kind == "variable" else "")
            lbl_t = QLabel(f"{prefix}{cand.title}", row_w)
            lbl_t.setStyleSheet(
                f"color: {pal.accent if cand.kind != 'function' else pal.text_primary}; "
                "font-weight: 600; font-size: 12.5px; background: transparent;"
            )
            top.addWidget(lbl_t, 1)
            if cand.badge:
                lbl_b = QLabel(cand.badge, row_w)
                lbl_b.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
                top.addWidget(lbl_b, 0)
            row_v.addLayout(top)

            if cand.subtitle:
                lbl_s = QLabel(cand.subtitle, row_w)
                lbl_s.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; background: transparent;")
                row_v.addWidget(lbl_s)

            item.setSizeHint(QSize(284, 42 if cand.subtitle else 30))
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, row_w)

        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
        row_h = sum(self.list_widget.item(i).sizeHint().height() for i in range(self.list_widget.count()))
        self.setFixedHeight(min(300, max(96, row_h + 62)))

    def move_selection(self, delta: int) -> None:
        cnt = self.list_widget.count()
        if cnt <= 0:
            return
        cur = self.list_widget.currentRow()
        nxt = (cur + delta) % cnt
        self.list_widget.setCurrentRow(nxt)

    def accept_current(self) -> bool:
        item = self.list_widget.currentItem()
        if item is None:
            return False
        cand = item.data(Qt.ItemDataRole.UserRole)
        if cand is not None:
            self.item_chosen.emit(cand)
            self.hide()
            return True
        return False

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        cand = item.data(Qt.ItemDataRole.UserRole)
        if cand is not None:
            self.item_chosen.emit(cand)
            self.hide()


class FormulaCodeEditor(QPlainTextEdit):
    """Unified multiline formula code editor with QLineEdit-compatible API."""

    # Compatibility signal matching QLineEdit.textChanged(str)
    textChangedStr = Signal(str)
    # Emitted when user clicks an inline [Signal] or [Variable] pill:
    # (inner_token, span_start, span_end, global_pos)
    pill_clicked = Signal(str, int, int, QPoint)

    def __init__(self, parent: QWidget | None = None, *, apply_initial_theme: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("formulaCodeEditor")
        self.setAcceptDrops(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(28.0)

        mono = theme_loader.mono_font_family()
        font = QFont(mono, 13)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)

        self._signals: list[dict[str, Any]] = []
        self._variables: list[dict[str, Any]] = []
        self._known_signal_tokens: set[str] = set()
        self._known_variable_tokens: set[str] = set()
        self._sig_name_counts: dict[str, int] = {}
        self._drop_cursor_pos: int | None = None
        self._pill_hit_rects: list[tuple[QRectF, str, int, int]] = []
        self._completion_span: tuple[int, int] = (0, 0)
        self._suppress_autocomplete = False

        self._line_area = _LineNumberArea(self)
        self._highlighter = _FormulaSyntaxHighlighter(self.document(), self)
        self._popup = FormulaAutocompletePopup(self)
        self._popup.item_chosen.connect(self._on_completion_chosen)

        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.textChanged.connect(self._on_inner_text_changed)
        self._update_line_number_area_width(0)
        if apply_initial_theme:
            self.apply_theme()

    # ---- Compatibility API (mirrors QLineEdit used by existing tests) ----
    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802
        self._suppress_autocomplete = True
        try:
            self.setPlainText(str(text or ""))
        finally:
            self._suppress_autocomplete = False
        self._popup.hide()

    def insert(self, text: str) -> None:
        self._suppress_autocomplete = True
        try:
            cur = self.textCursor()
            cur.insertText(str(text or ""))
            self.setTextCursor(cur)
        finally:
            self._suppress_autocomplete = False

    def cursorPosition(self) -> int:  # noqa: N802
        return int(self.textCursor().position())

    def setCursorPosition(self, pos: int) -> None:  # noqa: N802
        cur = self.textCursor()
        clamped = max(0, min(len(self.toPlainText()), int(pos)))
        cur.setPosition(clamped)
        self.setTextCursor(cur)

    def replace_span(self, start: int, end: int, replacement: str) -> None:
        self._suppress_autocomplete = True
        try:
            cur = self.textCursor()
            cur.setPosition(max(0, start))
            cur.setPosition(min(len(self.toPlainText()), end), QTextCursor.MoveMode.KeepAnchor)
            cur.insertText(replacement)
            self.setTextCursor(cur)
        finally:
            self._suppress_autocomplete = False

    # ---- Catalog registration for pill styling & autocomplete ----
    def set_catalog(
        self,
        signals: list[dict[str, Any]],
        variables: list[dict[str, Any]] | None = None,
        *,
        rehighlight: bool = True,
    ) -> None:
        self._signals = list(signals or [])
        self._variables = list(variables or [])
        self._known_signal_tokens = set()
        self._sig_name_counts = {}
        for s in self._signals:
            k = str(s.get("key") or "").strip()
            nm = str(s.get("signal") or "").strip()
            if k:
                self._known_signal_tokens.add(k)
            if nm:
                self._known_signal_tokens.add(nm)
                self._sig_name_counts[nm] = self._sig_name_counts.get(nm, 0) + 1
        self._known_variable_tokens = set()
        for v in self._variables:
            for cand in (v.get("name"), v.get("key"), v.get("id")):
                c_str = str(cand or "").strip()
                if c_str:
                    self._known_variable_tokens.add(c_str)
        if rehighlight:
            self._highlighter.rehighlight()
            self.viewport().update()

    def apply_theme(self, mode: str | None = None) -> None:
        c = _editor_colors(mode)
        self._highlighter.refresh_theme(mode)
        self._popup.apply_theme(mode)
        self.setStyleSheet(
            f"""
            QPlainTextEdit#formulaCodeEditor {{
                background: {c['bg'].name()};
                color: {c['text'].name()};
                border: none;
                selection-background-color: {c['sig_pill_border'].name()};
            }}
            """
        )
        self._line_area.update()
        self.viewport().update()

    # ---- Line number gutter ----
    def line_number_area_width(self) -> int:
        digits = max(2, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self, _count: int) -> None:
        self.setViewportMargins(self.line_number_area_width() + 4, 8, 8, 8)

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._line_area.scroll(0, dy)
        else:
            self._line_area.update(0, rect.y(), self._line_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width(0)

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_area.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def _paint_line_numbers(self, event) -> None:  # noqa: ANN001
        c = _editor_colors()
        painter = QPainter(self._line_area)
        painter.fillRect(event.rect(), c["gutter_bg"])
        block = self.firstVisibleBlock()
        block_num = block.blockNumber()
        top = int(round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())) + 8
        bottom = top + int(round(self.blockBoundingRect(block).height()))
        fm = QFontMetrics(self.font())
        painter.setFont(self.font())
        painter.setPen(c["gutter_text"])
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.drawText(
                    0,
                    top,
                    self._line_area.width() - 8,
                    fm.height(),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    str(block_num + 1),
                )
            block = block.next()
            top = bottom
            bottom = top + int(round(self.blockBoundingRect(block).height()))
            block_num += 1

    # ---- Inline pill & drag-drop insertion bar painting ----
    def paintEvent(self, event) -> None:  # noqa: ANN001
        super().paintEvent(event)
        self._pill_hit_rects.clear()
        c = _editor_colors()
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setFont(self.font())

        block = self.firstVisibleBlock()
        vp_rect = self.viewport().rect()
        while block.isValid():
            geom = self.blockBoundingGeometry(block).translated(self.contentOffset())
            if geom.top() > vp_rect.bottom():
                break
            if block.isVisible() and geom.bottom() >= vp_rect.top():
                btext = block.text()
                bpos = block.position()
                for m in _BRACKET_RE.finditer(btext):
                    inner = m.group(1)
                    abs_start = bpos + m.start()
                    abs_end = bpos + m.end()
                    c1 = self.textCursor()
                    c1.setPosition(abs_start)
                    r1 = self.cursorRect(c1)
                    c2 = self.textCursor()
                    c2.setPosition(abs_end)
                    r2 = self.cursorRect(c2)
                    if r1.top() != r2.top() or r2.left() <= r1.left():
                        continue
                    pill_rect = QRectF(
                        float(r1.left()) - 1.0,
                        float(r1.top()) - 1.0,
                        float(r2.left() - r1.left()) + 2.0,
                        float(r1.height()) + 2.0,
                    )
                    self._pill_hit_rects.append((pill_rect, inner, abs_start, abs_end))

                    is_var = inner in self._known_variable_tokens and inner not in self._known_signal_tokens
                    is_wildcard = "*" in inner or "?" in inner
                    is_valid = is_var or is_wildcard or (inner in self._known_signal_tokens) or not self._signals

                    if is_var:
                        bg_col, bd_col, fg_col = c["var_pill_bg"], c["var_pill_border"], c["var_pill_text"]
                    elif is_valid:
                        bg_col, bd_col, fg_col = c["sig_pill_bg"], c["sig_pill_border"], c["sig_pill_text"]
                    else:
                        bg_col, bd_col, fg_col = c["err_pill_bg"], c["err_pill_border"], c["err_pill_text"]

                    path = QPainterPath()
                    path.addRoundedRect(pill_rect, 5.0, 5.0)
                    painter.fillPath(path, bg_col)
                    painter.setPen(QPen(bd_col, 1.0))
                    painter.drawPath(path)

                    # Draw crisp wave glyph (~) or italic ƒ + display label cleanly inside pill without truncation
                    display_name = inner.rsplit("/", 1)[-1] if "/" in inner else inner
                    prefix = "ƒ " if is_var else "∿ "
                    pill_font = QFont(self.font())
                    pill_font.setPointSizeF(max(9.5, self.font().pointSizeF() - 1.5))
                    painter.setFont(pill_font)
                    painter.setPen(fg_col)
                    fm = QFontMetrics(pill_font)
                    avail_w = max(12, int(pill_rect.width()) - 4)
                    elided = fm.elidedText(prefix + display_name, Qt.TextElideMode.ElideRight, avail_w)
                    painter.drawText(
                        pill_rect.adjusted(2.0, 0.0, -2.0, 0.0),
                        Qt.AlignmentFlag.AlignCenter,
                        elided,
                    )
                    painter.setFont(self.font())
            block = block.next()

        # Paint live blue vertical insertion bar during drag-and-drop (`04-drag-insert.png`)
        if self._drop_cursor_pos is not None:
            dc = self.textCursor()
            dc.setPosition(max(0, min(len(self.toPlainText()), self._drop_cursor_pos)))
            dr = self.cursorRect(dc)
            painter.setPen(QPen(c["drop_bar"], 2.2))
            painter.drawLine(dr.left(), dr.top() - 2, dr.left(), dr.bottom() + 2)

        painter.end()

    # ---- Mouse click on inline pill ----
    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for rect, inner, s0, s1 in self._pill_hit_rects:
                if rect.contains(pos):
                    super().mousePressEvent(event)
                    gp = self.viewport().mapToGlobal(QPoint(int(rect.left()), int(rect.bottom()) + 6))
                    self.pill_clicked.emit(inner, s0, s1, gp)
                    return
        super().mousePressEvent(event)

    # ---- Drag & Drop (`04-drag-insert.png`) ----
    def dragEnterEvent(self, event) -> None:  # noqa: ANN001
        if event.mimeData().hasFormat(MIME_FORMULA_TOKEN) or event.mimeData().hasText():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: ANN001
        if event.mimeData().hasFormat(MIME_FORMULA_TOKEN) or event.mimeData().hasText():
            cur = self.cursorForPosition(event.position().toPoint())
            self._drop_cursor_pos = cur.position()
            self.viewport().update()
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: ANN001
        self._drop_cursor_pos = None
        self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: ANN001
        md = event.mimeData()
        raw_text = ""
        cursor_offset = 0
        if md.hasFormat(MIME_FORMULA_TOKEN):
            raw = bytes(md.data(MIME_FORMULA_TOKEN)).decode("utf-8", errors="replace")
            if "\x1f" in raw:
                raw_text, off_s = raw.split("\x1f", 1)
                try:
                    cursor_offset = int(off_s)
                except ValueError:
                    cursor_offset = 0
            else:
                raw_text = raw
        elif md.hasText():
            raw_text = md.text()

        pos = self._drop_cursor_pos
        self._drop_cursor_pos = None
        if raw_text:
            if pos is None:
                pos = self.cursorForPosition(event.position().toPoint()).position()
            cur = self.textCursor()
            cur.setPosition(max(0, min(len(self.toPlainText()), pos)))
            self._suppress_autocomplete = True
            try:
                cur.insertText(raw_text)
                if cursor_offset < 0:
                    cur.setPosition(max(0, cur.position() + cursor_offset))
                self.setTextCursor(cur)
            finally:
                self._suppress_autocomplete = False
            self.setFocus()
            self.viewport().update()
            event.acceptProposedAction()
            return
        self.viewport().update()
        super().dropEvent(event)

    # ---- Keyboard & Autocomplete (`06-autocomplete.png`) ----
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._popup.isVisible():
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._popup.move_selection(1)
                return
            if key == Qt.Key.Key_Up:
                self._popup.move_selection(-1)
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                if self._popup.accept_current():
                    return
            if key == Qt.Key.Key_Escape:
                self._popup.hide()
                return

        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and event.key() == Qt.Key.Key_Space:
            self.trigger_autocomplete(force=True)
            return

        super().keyPressEvent(event)

    def _on_inner_text_changed(self) -> None:
        txt = self.toPlainText()
        self.textChangedStr.emit(txt)
        if not self._suppress_autocomplete and self.hasFocus():
            self.trigger_autocomplete(force=False)

    def _signal_token(self, sig: dict[str, Any]) -> str:
        name = str(sig.get("signal") or "").strip()
        key = str(sig.get("key") or "").strip()
        cnt = self._sig_name_counts.get(name, 0)
        if name and cnt == 1 and "[" not in name and "]" not in name:
            return f"[{name}]"
        return f"[{key}]"

    def trigger_autocomplete(self, *, force: bool = False) -> None:
        txt = self.toPlainText()
        pos = self.cursorPosition()
        before = txt[:pos]
        max_cands = 10

        # Case 1: Inside an unclosed `[prefix` -> match signals & variables
        lb = before.rfind("[")
        rb = before.rfind("]")
        if lb > rb:
            needle = before[lb + 1 :].strip().lower()
            cands: list[CompletionCandidate] = []
            for v in self._variables:
                vname = str(v.get("name") or "").strip()
                if not vname:
                    continue
                if needle and needle not in vname.lower() and needle not in str(v.get("description") or "").lower():
                    continue
                cands.append(
                    CompletionCandidate(
                        kind="variable",
                        title=vname,
                        subtitle=str(v.get("description") or "计算变量"),
                        badge=str(v.get("unit") or ""),
                        insert_text=f"[{vname}]",
                    )
                )
                if len(cands) >= max_cands:
                    break
            if len(cands) < max_cands:
                for s in self._signals:
                    nm = str(s.get("signal") or s.get("key") or "")
                    msg = str(s.get("message") or "")
                    key = str(s.get("key") or "")
                    if needle and needle not in nm.lower() and needle not in msg.lower() and needle not in key.lower():
                        continue
                    ch = str(s.get("channel") or "1")
                    unit = str(s.get("unit") or "")
                    sub = f"CH{ch} / {msg}" if msg else key
                    cands.append(
                        CompletionCandidate(
                            kind="signal",
                            title=nm,
                            subtitle=sub,
                            badge=unit,
                            insert_text=self._signal_token(s),
                        )
                    )
                    if len(cands) >= max_cands:
                        break
            if cands:
                self._completion_span = (lb, pos)
                self._show_popup("匹配信号", cands)
            else:
                self._popup.hide()
            return

        # Case 2: Bare identifier prefix -> match functions, variables, and signals
        m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", before)
        if not m and not force:
            self._popup.hide()
            return
        prefix = m.group(1) if m else ""
        if not force and len(prefix) < 2:
            self._popup.hide()
            return
        needle = prefix.lower()
        span_start = pos - len(prefix)

        cands = []
        for fn in formula_catalog.FORMULA_FUNCTIONS:
            if needle and needle not in fn.name.lower():
                continue
            cands.append(
                CompletionCandidate(
                    kind="function",
                    title=fn.name,
                    subtitle=fn.summary,
                    badge=fn.signature,
                    insert_text=fn.insert_template,
                    cursor_offset=fn.cursor_offset,
                )
            )
            if len(cands) >= max_cands:
                break
        if len(cands) < max_cands:
            for v in self._variables:
                vname = str(v.get("name") or "")
                if needle and needle not in vname.lower():
                    continue
                cands.append(
                    CompletionCandidate(
                        kind="variable",
                        title=vname,
                        subtitle=str(v.get("description") or "计算变量"),
                        badge=str(v.get("unit") or ""),
                        insert_text=f"[{vname}]",
                    )
                )
                if len(cands) >= max_cands:
                    break
        if len(cands) < max_cands:
            for s in self._signals:
                nm = str(s.get("signal") or "")
                if needle and needle not in nm.lower():
                    continue
                ch = str(s.get("channel") or "1")
                msg = str(s.get("message") or "")
                cands.append(
                    CompletionCandidate(
                        kind="signal",
                        title=nm,
                        subtitle=f"CH{ch} / {msg}" if msg else str(s.get("key") or ""),
                        badge=str(s.get("unit") or ""),
                        insert_text=self._signal_token(s),
                    )
                )
                if len(cands) >= max_cands:
                    break

        if cands:
            header = "匹配函数与信号" if any(c.kind == "function" for c in cands) else "匹配信号"
            self._completion_span = (span_start, pos)
            self._show_popup(header, cands)
        else:
            self._popup.hide()

    def _show_popup(self, header: str, cands: list[CompletionCandidate]) -> None:
        self._popup.set_candidates(header, cands)
        cr = self.cursorRect()
        gp = self.viewport().mapToGlobal(QPoint(cr.left(), cr.bottom() + 6))
        self._popup.move(gp)
        self._popup.show()

    def _on_completion_chosen(self, cand: CompletionCandidate) -> None:
        s0, s1 = self._completion_span
        # If there is an immediate closing ']' right after cursor (user typed `[Pack]`), consume it too
        txt = self.toPlainText()
        if cand.insert_text.startswith("[") and s1 < len(txt) and txt[s1] == "]":
            s1 += 1
        self.replace_span(s0, s1, cand.insert_text)
        if cand.cursor_offset < 0:
            self.setCursorPosition(max(0, self.cursorPosition() + cand.cursor_offset))
        self.setFocus()

    def focusOutEvent(self, event) -> None:  # noqa: ANN001
        if not self._popup.isActiveWindow():
            self._popup.hide()
        super().focusOutEvent(event)


__all__ = [
    "CompletionCandidate",
    "FormulaAutocompletePopup",
    "FormulaCodeEditor",
    "MIME_FORMULA_TOKEN",
]
