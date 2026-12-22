"""Redesigned compact dual-pane Formula Editor Dialog (Roadmap N8).

Implements the exact visual design and interactive workflows in
`docs/tasks/formula_editor_redesign.md` and `docs/assets/formula-editor-redesign/01..10*.png`:
- Compact 1100x620 (~62% editor / ~38% resource browser) light & dark dual-theme dialog
- Unified multiline code editor with line numbers, syntax highlighting, inline `[Signal]`/`ƒ` pills,
  drag-drop insertion indicator, click-to-inspect SignalDetailPopover, and smart autocomplete
- Code formatter (`格式化代码`), `存为... ▾` (`存为公式模板` / `存为计算变量`), `复制公式`
- 4-column trial result summary card (`样本数 | 最小值 | 最大值 | 平均值`)
- Full named computed variable integration via `cli/v2_variables.VariableStore` (stable keys,
  cycle detection, DBC fingerprint recovery & unbound rebinding)
- 100% backward compatibility with `gui/computed_expr.ComputedSignalDialog` callers & tests
  (`windowTitle`, `edit_name`, `edit_unit`, `edit_expr`, `combo_var_a`, `combo_var_b`,
  `combo_align`, `combo_trigger`, `spin_hz`, `btn_ok`, `btn_preview`, `lbl_status`, `current_spec`).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QRadioButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import formula_editor_widget
    import formula_formatter
    import formula_resource_panel
    import formula_templates
    import presets as preset_store
    import theme_loader
    import theme_tokens
except ImportError:
    from gui import (
        formula_editor_widget,
        formula_formatter,
        formula_resource_panel,
        formula_templates,
        presets as preset_store,
        theme_loader,
        theme_tokens,
    )

import sys

try:
    from cli.v2_variables import DbcBindingRecord, VariableStore
except ImportError:
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)
    from cli.v2_variables import DbcBindingRecord, VariableStore


def _compute_dbc_fingerprint(signals: list[dict[str, Any]]) -> str:
    """Deterministic SHA-256 fingerprint of the active signal catalog for DBC binding recovery."""
    h = hashlib.sha256()
    for s in sorted(signals, key=lambda x: str(x.get("key") or "")):
        line = f"{s.get('key','')}|{s.get('signal','')}|{s.get('unit','')}|{s.get('message','')}\n"
        h.update(line.encode("utf-8"))
    return h.hexdigest()


class SignalDetailPopover(QFrame):
    """Floating popover shown when clicking an inline signal pill (`05-signal-detail.png`)."""

    def __init__(
        self,
        *,
        token: str,
        sig_meta: dict[str, Any] | None,
        all_signals: list[dict[str, Any]],
        on_replace: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("formulaDetailPopover")
        self.setFixedWidth(290)
        self._on_replace = on_replace
        self._all_signals = all_signals
        self._replace_combo_populated = False
        pal = theme_tokens.current()
        is_dark = pal.mode == theme_tokens.DARK_MODE
        bg = "#232320" if is_dark else "#FFFFFF"
        border = pal.border_hover if is_dark else "#DCD8CE"

        self.setStyleSheet(
            f"""
            QFrame#formulaDetailPopover {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            """
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 10)
        lay.setSpacing(8)

        name = str((sig_meta or {}).get("signal") or token)
        ch = str((sig_meta or {}).get("channel") or "1")
        msg = str((sig_meta or {}).get("message") or "—")
        unit = str((sig_meta or {}).get("unit") or "—")
        full_key = str((sig_meta or {}).get("key") or token)

        lbl_head = QLabel(f"∿  {name}", self)
        lbl_head.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 13.5px; background: transparent;")
        lay.addWidget(lbl_head)

        def _kv(k: str, v: str) -> QHBoxLayout:
            r = QHBoxLayout()
            lk = QLabel(k, self)
            lk.setStyleSheet(f"color: {pal.text_muted}; font-size: 12px; background: transparent;")
            lv = QLabel(v, self)
            lv.setStyleSheet(f"color: {pal.text_primary}; font-size: 12px; background: transparent;")
            r.addWidget(lk, 0)
            r.addStretch(1)
            r.addWidget(lv, 0)
            return r

        lay.addLayout(_kv("通道 / 报文", f"CH{ch} / {msg}"))
        lay.addLayout(_kv("单位", unit))

        self._lbl_path = QLabel(full_key, self)
        self._lbl_path.setWordWrap(True)
        self._lbl_path.setStyleSheet(
            f"color: {pal.text_secondary}; font-family: '{theme_loader.mono_font_family()}'; "
            f"font-size: 11px; background: {pal.surface_header}; padding: 5px 7px; border-radius: 5px;"
        )
        self._lbl_path.setVisible(False)
        lay.addWidget(self._lbl_path)

        # Inline replacement picker (populated lazily on click of 替换信号)
        self._replace_combo = QComboBox(self)
        self._replace_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._replace_combo.setMinimumContentsLength(10)
        self._replace_combo.setVisible(False)
        self._replace_combo.activated.connect(self._apply_replace)
        lay.addWidget(self._replace_combo)

        sep = QFrame(self)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {pal.border}; max-height: 1px; border: none;")
        lay.addWidget(sep)

        foot = QHBoxLayout()
        btn_rep = QPushButton("替换信号", self)
        btn_rep.setFlat(True)
        btn_rep.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_rep.setStyleSheet(f"color: {pal.accent}; font-weight: 600; font-size: 12px; border: none;")
        btn_rep.clicked.connect(self._toggle_replace_combo)

        btn_path = QPushButton("查看完整路径", self)
        btn_path.setFlat(True)
        btn_path.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_path.setStyleSheet(f"color: {pal.text_secondary}; font-size: 12px; border: none;")
        btn_path.clicked.connect(lambda: self._lbl_path.setVisible(not self._lbl_path.isVisible()))

        foot.addWidget(btn_rep)
        foot.addStretch(1)
        foot.addWidget(btn_path)
        lay.addLayout(foot)

    def _toggle_replace_combo(self) -> None:
        if not self._replace_combo_populated:
            self._replace_combo_populated = True
            self._replace_combo.blockSignals(True)
            try:
                for s in self._all_signals:
                    sn = str(s.get("signal") or s.get("key") or "")
                    su = str(s.get("unit") or "")
                    sm = str(s.get("message") or "")
                    self._replace_combo.addItem(f"{sn} ({su or sm})", str(s.get("key") or ""))
            finally:
                self._replace_combo.blockSignals(False)
        self._replace_combo.setVisible(not self._replace_combo.isVisible())

    def _apply_replace(self, index: int) -> None:
        key = str(self._replace_combo.itemData(index) or "")
        if key:
            self._on_replace(key)
        self.close()


class SaveTemplateDialog(QDialog):
    """Modal dialog for saving a formula template (`07-save-template.png`)."""

    def __init__(
        self,
        *,
        default_name: str = "",
        default_desc: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("保存为公式模板")
        self.setFixedWidth(400)
        pal = theme_tokens.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lbl_title = QLabel("保存为公式模板", self)
        lbl_title.setStyleSheet(f"color: {pal.text_primary}; font-size: 16px; font-weight: 600;")
        lay.addWidget(lbl_title)

        lay.addWidget(QLabel("模板名称", self))
        self.edit_name = QLineEdit(default_name, self)
        self.edit_name.setPlaceholderText("例如：电池功率（低通）")
        lay.addWidget(self.edit_name)

        lay.addWidget(QLabel("说明（可选）", self))
        self.edit_desc = QLineEdit(default_desc, self)
        self.edit_desc.setPlaceholderText("例如：计算电池功率并进行低通滤波")
        lay.addWidget(self.edit_desc)

        lay.addWidget(QLabel("信号引用方式", self))
        self.radio_rebind = QRadioButton("使用模板时重新选择信号", self)
        self.radio_keep = QRadioButton("保留当前信号引用", self)
        self.radio_rebind.setChecked(True)
        lay.addWidget(self.radio_rebind)
        lay.addWidget(self.radio_keep)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存模板", self)
        btn_save.setObjectName("primaryButton")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        lay.addLayout(btns)

    def values(self) -> tuple[str, str, str]:
        return (
            self.edit_name.text().strip(),
            self.edit_desc.text().strip(),
            "rebind" if self.radio_rebind.isChecked() else "keep",
        )


class SaveVariableDialog(QDialog):
    """Modal dialog for saving a reusable named computed variable (`10-save-variable.png`)."""

    def __init__(
        self,
        *,
        default_name: str = "",
        default_unit: str = "",
        default_desc: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("保存为计算变量")
        self.setFixedWidth(400)
        pal = theme_tokens.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lbl_title = QLabel("保存为计算变量", self)
        lbl_title.setStyleSheet(f"color: {pal.text_primary}; font-size: 16px; font-weight: 600;")
        lay.addWidget(lbl_title)

        lay.addWidget(QLabel("变量名称", self))
        self.edit_name = QLineEdit(default_name, self)
        self.edit_name.setPlaceholderText("例如：PackPower")
        lay.addWidget(self.edit_name)

        lay.addWidget(QLabel("单位（可选）", self))
        self.edit_unit = QLineEdit(default_unit, self)
        self.edit_unit.setPlaceholderText("例如：kW")
        lay.addWidget(self.edit_unit)

        lay.addWidget(QLabel("说明（可选）", self))
        self.edit_desc = QLineEdit(default_desc, self)
        self.edit_desc.setPlaceholderText("例如：电池电功率")
        lay.addWidget(self.edit_desc)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存变量", self)
        btn_save.setObjectName("primaryButton")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        lay.addLayout(btns)

    def values(self) -> tuple[str, str, str]:
        return (
            self.edit_name.text().strip(),
            self.edit_unit.text().strip(),
            self.edit_desc.text().strip(),
        )


class VariableRebindDialog(QDialog):
    """Rebind missing signal slots of a saved variable onto the current DBC (`09-variable-library.png`)."""

    def __init__(
        self,
        *,
        var_name: str,
        unbound_slots: list[dict[str, Any]],
        all_signals: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"绑定信号 — {var_name}")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel(f"变量 ƒ {var_name} 在当前 DBC 中有待绑定输入信号，请手动确认映射：", self))
        self._combos: dict[str, QComboBox] = {}
        for slot in unbound_slots:
            sid = str(slot.get("slot") or "")
            cands = list(slot.get("candidates") or [])
            row = QHBoxLayout()
            row.addWidget(QLabel(f"槽位 {sid}：", self), 0)
            cb = QComboBox(self)
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(10)
            cb.addItem("（请选择信号）", "")
            # Put suggested candidates first, then all catalog signals
            seen: set[str] = set()
            for c in cands:
                ck = str(c.get("key") or "")
                if ck and ck not in seen:
                    cb.addItem(f"推荐：{c.get('name') or ck} [{c.get('unit') or ''}]", ck)
                    seen.add(ck)
            for s in all_signals:
                sk = str(s.get("key") or "")
                if sk and sk not in seen:
                    cb.addItem(f"{s.get('signal') or sk} ({s.get('message') or ''})", sk)
                    seen.add(sk)
            if len(cands) > 0:
                cb.setCurrentIndex(1)
            row.addWidget(cb, 1)
            lay.addLayout(row)
            self._combos[sid] = cb

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消", self)
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("确认绑定", self)
        b_ok.setObjectName("primaryButton")
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

    def chosen_bindings(self) -> dict[str, str]:
        return {
            sid: str(cb.currentData() or "").strip()
            for sid, cb in self._combos.items()
            if str(cb.currentData() or "").strip()
        }


class ComputedSignalDialogV2(QDialog):
    """Redesigned compact dual-pane Formula Editor dialog (Roadmap N8)."""

    _OP_BUTTONS: tuple[tuple[str, str, int, str], ...] = (
        ("+", " + ", 0, "加"),
        ("−", " - ", 0, "减"),
        ("×", " * ", 0, "乘"),
        ("÷", " / ", 0, "除"),
        ("()", "()", -1, "括号"),
        ("^", " ** ", 0, "幂运算"),
        (">", " > ", 0, "大于"),
        ("<", " < ", 0, "小于"),
        ("==", " == ", 0, "等于"),
    )

    def __init__(
        self,
        *,
        available_signals: list[dict[str, Any]],
        existing: Any | None = None,
        preview_fn: Callable[[str], dict[str, Any]] | None = None,
        parent: QWidget | None = None,
        computed_expr_mod: Any | None = None,
    ) -> None:
        super().__init__(parent)
        if computed_expr_mod is None:
            try:
                import computed_expr as computed_expr_mod  # type: ignore
            except ImportError:
                from gui import computed_expr as computed_expr_mod  # type: ignore
        self._ce = computed_expr_mod

        self.setObjectName("formulaEditorDialog")
        self.setWindowTitle("编辑计算信号" if existing is not None else "新建计算信号 (ƒ)")
        self.setSizeGripEnabled(True)
        self.setMinimumSize(860, 560)
        self.resize(1100, 630)

        self._signals = list(available_signals or [])
        self._catalog_keys = [str(s["key"]) for s in self._signals if s.get("key")]
        self._sig_by_key: dict[str, dict[str, Any]] = {str(s["key"]): s for s in self._signals if s.get("key")}
        self._sig_by_name: dict[str, dict[str, Any]] = {}
        self._sig_name_counts: dict[str, int] = {}
        for s in self._signals:
            nm = str(s.get("signal") or "").strip()
            if nm:
                self._sig_name_counts[nm] = self._sig_name_counts.get(nm, 0) + 1
                self._sig_by_name.setdefault(nm, s)
        self._key_to_name: dict[str, str] = {
            str(s.get("key") or ""): str(s.get("signal") or s.get("key") or "")
            for s in self._signals
            if s.get("key")
        }
        self._preview_fn = preview_fn
        self._editing_key = existing.key if existing is not None else self._ce.new_computed_key()
        self._is_editing = existing is not None
        self._compiled_ok = False
        self._dirty = False
        self._building_ui = True
        self._ab_combos_populated = False
        self._ab_initial_existing = existing
        self._trigger_combo_populated = False
        self._pending_trigger_key = str(existing.trigger_key or "") if existing is not None else ""
        self._list_signals_cache: QListWidget | None = None
        self._vars_by_name: dict[str, Any] = {}
        self._dbc_fp_cache: str | None = None
        self._var_store = VariableStore(Path(preset_store.config_dir()) / "computed_variables.json")

        self._build_ui(existing)
        self._building_ui = False
        self._refresh_variables_state(rehighlight=False)
        self.apply_theme()
        self._dirty = False
        self._update_dirty_indicator()
        self._validate_live()

    @property
    def _dbc_fp(self) -> str:
        if self._dbc_fp_cache is None:
            self._dbc_fp_cache = _compute_dbc_fingerprint(self._signals)
        return self._dbc_fp_cache

    def _build_ui(self, existing: Any | None) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Top header bar ----
        header = QFrame(self)
        header.setObjectName("formulaDialogHeader")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(24, 14, 20, 14)
        self.lbl_dialog_title = QLabel(
            "编辑计算信号" if existing is not None else "新建计算信号 (ƒ)",
            header,
        )
        self.lbl_dialog_title.setObjectName("formulaDialogTitle")
        h_lay.addWidget(self.lbl_dialog_title, 1)
        root.addWidget(header)

        # ---- Main dual-pane body (~62% left / ~38% right) ----
        body = QWidget(self)
        body_lay = QHBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        left_wrap = QWidget(body)
        left_wrap.setObjectName("formulaLeftPane")
        left = QVBoxLayout(left_wrap)
        left.setContentsMargins(24, 16, 20, 14)
        left.setSpacing(12)

        # 1) Name & Unit row
        nu_grid = QHBoxLayout()
        nu_grid.setSpacing(12)
        col_name = QVBoxLayout()
        col_name.setSpacing(5)
        lbl_name = QLabel("信号名称", left_wrap)
        lbl_name.setObjectName("formulaFieldLabel")
        self.edit_name = QLineEdit(left_wrap)
        self.edit_name.setObjectName("formulaFieldInput")
        self.edit_name.setPlaceholderText("例如：电池功率（低通）")
        self.edit_name.setText(existing.name if existing is not None else "计算信号 1")
        self.edit_name.textChanged.connect(self._on_field_edited)
        col_name.addWidget(lbl_name)
        col_name.addWidget(self.edit_name)

        col_unit = QVBoxLayout()
        col_unit.setSpacing(5)
        lbl_unit = QLabel("单位（可选）", left_wrap)
        lbl_unit.setObjectName("formulaFieldLabel")
        self.edit_unit = QLineEdit(left_wrap)
        self.edit_unit.setObjectName("formulaFieldInput")
        self.edit_unit.setPlaceholderText("如 kW / °C")
        self.edit_unit.setText(existing.unit if existing is not None else "")
        self.edit_unit.textChanged.connect(self._on_field_edited)
        col_unit.addWidget(lbl_unit)
        col_unit.addWidget(self.edit_unit)

        nu_grid.addLayout(col_name, 7)
        nu_grid.addLayout(col_unit, 3)
        left.addLayout(nu_grid)

        # 2) Formula header row (label + 格式化代码 / 存为... / 复制公式)
        f_hdr = QHBoxLayout()
        f_hdr.setSpacing(8)
        lbl_formula = QLabel("计算公式", left_wrap)
        lbl_formula.setObjectName("formulaSectionHeading")
        f_hdr.addWidget(lbl_formula, 1)

        self.btn_format = QPushButton("≡  格式化代码", left_wrap)
        self.btn_format.setObjectName("formulaActionBtn")
        self.btn_format.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_format.clicked.connect(self._on_format_clicked)
        f_hdr.addWidget(self.btn_format)

        self.btn_save_as = QPushButton("⌸  存为...  ▾", left_wrap)
        self.btn_save_as.setObjectName("formulaActionBtn")
        self.btn_save_as.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_as.clicked.connect(self._on_save_as_menu)
        f_hdr.addWidget(self.btn_save_as)

        self.btn_copy_formula = QPushButton("⧉  复制公式", left_wrap)
        self.btn_copy_formula.setObjectName("formulaGhostBtn")
        self.btn_copy_formula.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_formula.clicked.connect(self._on_copy_formula)
        f_hdr.addWidget(self.btn_copy_formula)
        left.addLayout(f_hdr)

        # 3) Unified Editor Card (operator bar + multiline code editor)
        editor_card = QFrame(left_wrap)
        editor_card.setObjectName("formulaEditorCard")
        ec_lay = QVBoxLayout(editor_card)
        ec_lay.setContentsMargins(1, 1, 1, 1)
        ec_lay.setSpacing(0)

        op_bar = QFrame(editor_card)
        op_bar.setObjectName("formulaOpBar")
        op_lay = QHBoxLayout(op_bar)
        op_lay.setContentsMargins(10, 5, 10, 5)
        op_lay.setSpacing(4)
        for lbl, snip, off, tip in self._OP_BUTTONS:
            b = QToolButton(op_bar)
            b.setObjectName("formulaOpBtn")
            b.setText(lbl)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(24)
            b.setMinimumWidth(26)
            b.clicked.connect(lambda _c=False, s=snip, o=off: self._insert_snippet(s, o))
            op_lay.addWidget(b)
        op_lay.addStretch(1)

        self.btn_undo = QToolButton(op_bar)
        self.btn_undo.setObjectName("formulaOpTextBtn")
        self.btn_undo.setText("撤销")
        self.btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        op_lay.addWidget(self.btn_undo)

        self.btn_clear_expr = QToolButton(op_bar)
        self.btn_clear_expr.setObjectName("formulaOpTextBtn")
        self.btn_clear_expr.setText("清空")
        self.btn_clear_expr.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_expr.clicked.connect(self._on_clear_expr)
        op_lay.addWidget(self.btn_clear_expr)
        ec_lay.addWidget(op_bar)

        self.edit_expr = formula_editor_widget.FormulaCodeEditor(
            editor_card, apply_initial_theme=False
        )
        self.edit_expr.setMinimumHeight(175)
        self.edit_expr.setText(existing.expr if existing is not None else "")
        self.edit_expr.textChangedStr.connect(self._on_expr_edited)
        self.edit_expr.pill_clicked.connect(self._on_pill_clicked)
        self.btn_undo.clicked.connect(self.edit_expr.undo)
        ec_lay.addWidget(self.edit_expr, 1)
        left.addWidget(editor_card, 1)

        # Hidden-by-default compact A/B placeholder binding strip (auto-shown when formula uses A/B,
        # and always present as combo_var_a/combo_var_b for legacy tests & presets!)
        self._ab_strip = QFrame(left_wrap)
        self._ab_strip.setObjectName("formulaAbStrip")
        ab_lay = QHBoxLayout(self._ab_strip)
        ab_lay.setContentsMargins(10, 6, 10, 6)
        ab_lay.setSpacing(8)
        ab_lay.addWidget(QLabel("占位变量  A =", self._ab_strip))
        self.combo_var_a = QComboBox(self._ab_strip)
        self.combo_var_a.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_var_a.setMinimumContentsLength(10)
        self.combo_var_a.setMinimumWidth(0)
        ab_lay.addWidget(self.combo_var_a, 1)
        ab_lay.addWidget(QLabel("B =", self._ab_strip))
        self.combo_var_b = QComboBox(self._ab_strip)
        self.combo_var_b.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_var_b.setMinimumContentsLength(10)
        self.combo_var_b.setMinimumWidth(0)
        ab_lay.addWidget(self.combo_var_b, 1)
        need_ab_now = (
            len(self._signals) <= 200
            or (
                existing is not None
                and (bool(getattr(existing, "vars", None)) or self._uses_ab_placeholders(existing.expr))
            )
        )
        if need_ab_now:
            self._populate_ab_combos(existing)
        self.combo_var_a.currentIndexChanged.connect(self._on_field_edited)
        self.combo_var_b.currentIndexChanged.connect(self._on_field_edited)
        left.addWidget(self._ab_strip)

        # 4) Live validation status line
        self.lbl_status = QLabel("", left_wrap)
        self.lbl_status.setObjectName("formulaStatusLabel")
        self.lbl_status.setWordWrap(True)
        left.addWidget(self.lbl_status)

        # 5) Time alignment row
        align_row = QHBoxLayout()
        align_row.setSpacing(10)
        lbl_align = QLabel("时间对齐", left_wrap)
        lbl_align.setObjectName("formulaFieldLabel")
        lbl_align.setFixedWidth(64)
        align_row.addWidget(lbl_align, 0)

        self.combo_align = QComboBox(left_wrap)
        self.combo_align.setObjectName("formulaCombo")
        self.combo_align.addItem("事件并集（默认）", "union")
        self.combo_align.addItem("按指定触发信号时刻", "trigger")
        self.combo_align.addItem("固定周期重采样 (Hz)", "fixed")
        self.combo_align.currentIndexChanged.connect(self._on_align_changed)
        align_row.addWidget(self.combo_align, 2)

        self.combo_trigger = QComboBox(left_wrap)
        self.combo_trigger.setObjectName("formulaCombo")
        self.combo_trigger.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_trigger.setMinimumContentsLength(10)
        self.combo_trigger.setVisible(False)
        align_row.addWidget(self.combo_trigger, 1)

        self.spin_hz = QDoubleSpinBox(left_wrap)
        self.spin_hz.setRange(0.1, 10000.0)
        self.spin_hz.setDecimals(1)
        self.spin_hz.setValue(existing.fixed_hz if existing is not None else 100.0)
        self.spin_hz.setSuffix(" Hz")
        self.spin_hz.setVisible(False)
        align_row.addWidget(self.spin_hz, 0)
        left.addLayout(align_row)

        if existing is not None:
            for i in range(self.combo_align.count()):
                if self.combo_align.itemData(i) == existing.align_mode:
                    self.combo_align.setCurrentIndex(i)
                    break
            if existing.align_mode == "trigger":
                self._ensure_trigger_combo_populated()

        # 6) Trial Preview section + 4-column summary card (`01`..`10`)
        prev_hdr = QHBoxLayout()
        lbl_prev = QLabel("试算结果", left_wrap)
        lbl_prev.setObjectName("formulaSectionHeading")
        prev_hdr.addWidget(lbl_prev, 1)

        self.btn_preview = QPushButton("试算预览", left_wrap)
        self.btn_preview.setObjectName("formulaActionBtn")
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.setVisible(self._preview_fn is not None)
        self.btn_preview.clicked.connect(self._on_preview_clicked)
        prev_hdr.addWidget(self.btn_preview, 0)
        left.addLayout(prev_hdr)

        self.preview_card = QFrame(left_wrap)
        self.preview_card.setObjectName("formulaPreviewCard")
        pc_lay = QHBoxLayout(self.preview_card)
        pc_lay.setContentsMargins(0, 10, 0, 10)
        pc_lay.setSpacing(0)
        self._metric_vals: dict[str, QLabel] = {}
        self._metric_units: dict[str, QLabel] = {}
        for idx, (mkey, mlabel) in enumerate(
            (("count", "样本数"), ("vmin", "最小值"), ("vmax", "最大值"), ("mean", "平均值"))
        ):
            if idx > 0:
                div = QFrame(self.preview_card)
                div.setObjectName("formulaPreviewDiv")
                div.setFixedWidth(1)
                pc_lay.addWidget(div)
            cell = QWidget(self.preview_card)
            cell.setStyleSheet("background: transparent;")
            cv = QVBoxLayout(cell)
            cv.setContentsMargins(16, 0, 12, 0)
            cv.setSpacing(4)
            lt = QLabel(mlabel, cell)
            lt.setObjectName("formulaMetricTitle")
            cv.addWidget(lt)
            val_row = QHBoxLayout()
            val_row.setContentsMargins(0, 0, 0, 0)
            val_row.setSpacing(3)
            lv = QLabel("—", cell)
            lv.setObjectName("formulaMetricValue")
            lu = QLabel("", cell)
            lu.setObjectName("formulaMetricUnit")
            val_row.addWidget(lv, 0)
            val_row.addWidget(lu, 0, Qt.AlignmentFlag.AlignBottom)
            val_row.addStretch(1)
            cv.addLayout(val_row)
            pc_lay.addWidget(cell, 1)
            self._metric_vals[mkey] = lv
            self._metric_units[mkey] = lu
        left.addWidget(self.preview_card)

        body_lay.addWidget(left_wrap, 62)

        # Right pane: 4-tab resource browser (~38%)
        self.resource_panel = formula_resource_panel.FormulaResourcePanel(
            signals=self._signals,
            builtin_presets=self._ce.COMPUTED_PRESETS,
            parent=body,
            apply_initial_theme=False,
            load_variables=False,
        )
        self.resource_panel.insert_token_requested.connect(self._insert_snippet)
        self.resource_panel.apply_builtin_preset.connect(self._on_apply_builtin_preset)
        self.resource_panel.apply_user_template.connect(self._on_apply_user_template)
        self.resource_panel.edit_user_template.connect(self._on_edit_user_template)
        self.resource_panel.delete_user_template.connect(self._on_delete_user_template)
        self.resource_panel.new_variable_requested.connect(self._on_save_as_variable)
        self.resource_panel.edit_variable_requested.connect(self._on_edit_variable)
        self.resource_panel.delete_variable_requested.connect(self._on_delete_variable)
        self.resource_panel.rebind_variable_requested.connect(self._on_rebind_variable)
        body_lay.addWidget(self.resource_panel, 38)

        root.addWidget(body, 1)

        # ---- Bottom footer bar ----
        footer = QFrame(self)
        footer.setObjectName("formulaDialogFooter")
        ft_lay = QHBoxLayout(footer)
        ft_lay.setContentsMargins(24, 12, 24, 12)
        self.lbl_dirty = QLabel("", footer)
        self.lbl_dirty.setObjectName("formulaDirtyLabel")
        ft_lay.addWidget(self.lbl_dirty, 1)

        btn_cancel = QPushButton("取消", footer)
        btn_cancel.setObjectName("formulaCancelBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        ft_lay.addWidget(btn_cancel)

        self.btn_ok = QPushButton("保存修改" if existing is not None else "确定", footer)
        self.btn_ok.setObjectName("formulaPrimaryBtn")
        self.btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        ft_lay.addWidget(self.btn_ok)
        root.addWidget(footer)

        self._on_align_changed()

        self._examples_box = QFrame(self)
        self._examples_box.setVisible(False)
        self.btn_toggle_examples = QToolButton(self)
        self.btn_toggle_examples.setCheckable(True)
        self.btn_toggle_examples.setVisible(False)
        self.btn_toggle_examples.toggled.connect(lambda checked: self._examples_box.setVisible(bool(checked)))

    @property
    def list_signals(self) -> QListWidget:
        """Lazy compatibility QListWidget for legacy tests (`test_v011_features.py`)."""
        if self._list_signals_cache is None:
            lw = QListWidget(self)
            lw.setVisible(False)
            for s in self._signals:
                it = QListWidgetItem(self._sig_label(s))
                it.setData(Qt.ItemDataRole.UserRole, str(s.get("key") or ""))
                lw.addItem(it)
            if lw.count() > 0:
                lw.setCurrentRow(0)
            self._list_signals_cache = lw
        return self._list_signals_cache

    def _ensure_trigger_combo_populated(self) -> None:
        if self._trigger_combo_populated:
            return
        self._trigger_combo_populated = True
        self.combo_trigger.blockSignals(True)
        try:
            target_idx = -1
            for i, s in enumerate(self._signals):
                key = str(s["key"])
                self.combo_trigger.addItem(self._sig_label(s), key)
                if self._pending_trigger_key and key == self._pending_trigger_key:
                    target_idx = i
            if target_idx >= 0:
                self.combo_trigger.setCurrentIndex(target_idx)
        finally:
            self.combo_trigger.blockSignals(False)

    def _on_insert_selected_signal(self) -> None:
        item = self.list_signals.currentItem()
        if item is not None:
            key = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if key:
                self._insert_snippet(self._token_for_signal_key(key), 0)

    @staticmethod
    def _sig_label(s: dict[str, Any]) -> str:
        name = str(s.get("signal") or s.get("key") or "")
        unit = str(s.get("unit") or "").strip()
        msg = str(s.get("message") or "").strip()
        u_part = f" [{unit}]" if unit else ""
        m_part = f" · {msg}" if msg else ""
        return f"{name}{u_part}{m_part}"

    def _populate_ab_combos(self, existing: Any | None) -> None:
        self._ab_combos_populated = True
        self.combo_var_a.blockSignals(True)
        self.combo_var_b.blockSignals(True)
        try:
            self.combo_var_a.clear()
            self.combo_var_b.clear()
            self.combo_var_a.addItem("（未绑定 A）", "")
            self.combo_var_b.addItem("（未绑定 B）", "")
            va = existing.vars.get("A", "") if existing is not None else ""
            vb = existing.vars.get("B", "") if existing is not None else ""
            idx_a = 1 if (existing is None and len(self._signals) >= 1) else 0
            idx_b = 2 if (existing is None and len(self._signals) >= 2) else 0
            for idx, s in enumerate(self._signals, start=1):
                lbl = self._sig_label(s)
                key = str(s["key"])
                self.combo_var_a.addItem(lbl, key)
                self.combo_var_b.addItem(lbl, key)
                if existing is not None:
                    if va and key == va:
                        idx_a = idx
                    if vb and key == vb:
                        idx_b = idx
            if idx_a < self.combo_var_a.count():
                self.combo_var_a.setCurrentIndex(idx_a)
            if idx_b < self.combo_var_b.count():
                self.combo_var_b.setCurrentIndex(idx_b)
        finally:
            self.combo_var_a.blockSignals(False)
            self.combo_var_b.blockSignals(False)

    def _token_for_signal_key(self, key: str) -> str:
        nm = self._key_to_name.get(key, "")
        if nm and self._sig_name_counts.get(nm, 0) == 1 and "]" not in nm and "[" not in nm:
            return f"[{nm}]"
        return f"[{key}]"

    def _uses_ab_placeholders(self, expr: str) -> bool:
        stripped = re.sub(r"\[[^\[\]]*\]", " ", str(expr or ""))
        return bool(re.search(r"\b[AB]\b", stripped))

    def _on_field_edited(self, *_args) -> None:
        self._dirty = True
        self._update_dirty_indicator()
        self._validate_live()

    def _on_expr_edited(self, _txt: str) -> None:
        self._dirty = True
        self._update_dirty_indicator()
        self._validate_live()

    def _update_dirty_indicator(self) -> None:
        self.lbl_dirty.setText("• 有未保存的修改" if self._dirty else "")

    def _insert_snippet(self, text: str, cursor_offset: int = 0) -> None:
        self.edit_expr.insert(text)
        if cursor_offset < 0:
            self.edit_expr.setCursorPosition(max(0, self.edit_expr.cursorPosition() + cursor_offset))
        self.edit_expr.setFocus()

    def _on_clear_expr(self) -> None:
        self.edit_expr.clear()
        self.edit_expr.setFocus()

    def _on_format_clicked(self) -> None:
        cur = self.edit_expr.text()
        formatted, err = formula_formatter.format_formula(cur)
        if err:
            pal = theme_tokens.current()
            self.lbl_status.setStyleSheet(f"color: {pal.error};")
            self.lbl_status.setText(f"✗ 无法格式化：{err}")
            return
        if formatted != cur:
            # Preserve undo stack by selecting all and inserting formatted text
            tc = self.edit_expr.textCursor()
            tc.select(tc.SelectionType.Document)
            tc.insertText(formatted)
            self.edit_expr.setTextCursor(tc)

    def _on_copy_formula(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.edit_expr.text())
        pal = theme_tokens.current()
        self.lbl_status.setStyleSheet(f"color: {pal.success};")
        self.lbl_status.setText("✓ 公式已复制到剪贴板")

    def _on_save_as_menu(self) -> None:
        menu = QMenu(self)
        act_tpl = menu.addAction("存为公式模板")
        act_var = menu.addAction("存为计算变量")
        chosen = menu.exec(self.btn_save_as.mapToGlobal(QPoint(0, self.btn_save_as.height() + 4)))
        if chosen is act_tpl:
            self._on_save_as_template()
        elif chosen is act_var:
            self._on_save_as_variable()

    def _on_save_as_template(self) -> None:
        dlg = SaveTemplateDialog(default_name=self.edit_name.text().strip(), parent=self)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            name, desc, bind_mode = dlg.values()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        if not name or not self.edit_expr.text().strip():
            return
        spec = self.current_spec()
        formula_templates.add_template(
            name=name,
            expr=spec.expr,
            description=desc,
            unit=spec.unit,
            bind_mode=bind_mode,
            align_mode=spec.align_mode,
            fixed_hz=spec.fixed_hz,
        )
        self.resource_panel.refresh_templates()
        self.resource_panel.set_current_tab(self.resource_panel.TAB_TEMPLATES)

    def _on_save_as_variable(self) -> None:
        dlg = SaveVariableDialog(
            default_name=self.edit_name.text().strip() or "NewVar",
            default_unit=self.edit_unit.text().strip(),
            parent=self,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            name, unit, desc = dlg.values()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        expr = self.edit_expr.text().strip()
        if not name or not expr:
            return
        # Record bindings for the current DBC fingerprint
        bindings: dict[str, DbcBindingRecord] = {}
        for m in re.finditer(r"\[([^\[\]]+)\]", expr):
            tok = m.group(1)
            meta = self._sig_by_key.get(tok) or self._sig_by_name.get(tok)
            if meta:
                bindings[tok] = DbcBindingRecord(
                    slot=tok,
                    signal_key=str(meta.get("key") or tok),
                    source_name=str(meta.get("signal") or tok),
                    unit=str(meta.get("unit") or ""),
                )
        try:
            self._var_store.upsert(
                name=name,
                unit=unit,
                expr=expr,
                description=desc,
                dbc_fingerprint=self._dbc_fp if bindings else None,
                slot_bindings=bindings if bindings else None,
            )
        except Exception as exc:  # noqa: BLE001
            pal = theme_tokens.current()
            self.lbl_status.setStyleSheet(f"color: {pal.error};")
            self.lbl_status.setText(f"✗ 保存变量失败：{exc}")
            return
        self._refresh_variables_state()
        self.resource_panel.set_current_tab(self.resource_panel.TAB_VARIABLES)

    def _refresh_variables_state(self, *, rehighlight: bool = True) -> None:
        ready: list[dict[str, Any]] = []
        unbound: list[dict[str, Any]] = []
        all_recs = self._var_store.list_all()
        self._vars_by_name = {v.name: v for v in all_recs}
        avail_catalog = (
            [
                {
                    "key": str(s.get("key") or ""),
                    "signal": str(s.get("signal") or ""),
                    "name": str(s.get("signal") or ""),
                    "unit": str(s.get("unit") or ""),
                    "message": str(s.get("message") or ""),
                }
                for s in self._signals
            ]
            if all_recs
            else []
        )
        for rec in all_recs:
            res = self._var_store.resolve_bindings_for_dbc(rec.id, [self._dbc_fp], avail_catalog)
            unbound_map = dict(res.get("unbound") or {})
            entry = {
                "id": rec.id,
                "key": rec.key,
                "name": rec.name,
                "unit": rec.unit,
                "description": rec.description,
                "expr": rec.expr,
                "unbound_slots": [{"slot": k, "candidates": v} for k, v in unbound_map.items()],
            }
            if res.get("status") == "unbound":
                entry["missing_count"] = len(unbound_map)
                unbound.append(entry)
            else:
                ready.append(entry)
        self.resource_panel.set_variables_data(ready, unbound)
        self.edit_expr.set_catalog(self._signals, ready + unbound, rehighlight=rehighlight)

    def _on_edit_variable(self, var_id: str) -> None:
        rec = self._var_store.get(var_id)
        if rec is None:
            return
        self.edit_name.setText(rec.name)
        self.edit_unit.setText(rec.unit)
        self.edit_expr.setText(rec.expr)
        self._validate_live()

    def _on_delete_variable(self, var_id: str) -> None:
        self._var_store.delete(var_id)
        self._refresh_variables_state()

    def _on_rebind_variable(self, var_id: str) -> None:
        rec = self._var_store.get(var_id)
        if rec is None:
            return
        avail_catalog = [
            {
                "key": str(s.get("key") or ""),
                "signal": str(s.get("signal") or ""),
                "name": str(s.get("signal") or ""),
                "unit": str(s.get("unit") or ""),
                "message": str(s.get("message") or ""),
            }
            for s in self._signals
        ]
        res = self._var_store.resolve_bindings_for_dbc(var_id, [self._dbc_fp], avail_catalog)
        unbound_map = dict(res.get("unbound") or {})
        slots = [{"slot": k, "candidates": v} for k, v in unbound_map.items()]
        if not slots:
            return
        dlg = VariableRebindDialog(
            var_name=rec.name,
            unbound_slots=slots,
            all_signals=self._signals,
            parent=self,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            chosen = dlg.chosen_bindings()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        if not chosen:
            return
        new_bindings: dict[str, DbcBindingRecord] = {}
        for slot_id, sig_key in chosen.items():
            meta = self._sig_by_key.get(sig_key) or {}
            new_bindings[slot_id] = DbcBindingRecord(
                slot=slot_id,
                signal_key=sig_key,
                source_name=str(meta.get("signal") or sig_key),
                unit=str(meta.get("unit") or ""),
            )
        self._var_store.upsert(
            var_id=rec.id,
            name=rec.name,
            expr=rec.expr,
            unit=rec.unit,
            description=rec.description,
            dbc_fingerprint=self._dbc_fp,
            slot_bindings=new_bindings,
        )
        self._refresh_variables_state()

    def _on_apply_builtin_preset(self, preset_id: str) -> None:
        preset = next((p for p in self._ce.COMPUTED_PRESETS if p.id == preset_id), None)
        if preset is None:
            return
        self.edit_expr.setText(preset.expr)
        if not self.edit_name.text().strip() or self.edit_name.text().startswith("计算信号"):
            self.edit_name.setText(preset.default_name)
        if preset.default_unit and not self.edit_unit.text().strip():
            self.edit_unit.setText(preset.default_unit)
        self._validate_live()

    def _on_apply_user_template(self, tpl: formula_templates.FormulaTemplate) -> None:
        self.edit_expr.setText(tpl.expr)
        if not self.edit_name.text().strip() or self.edit_name.text().startswith("计算信号"):
            self.edit_name.setText(tpl.name)
        if tpl.unit:
            self.edit_unit.setText(tpl.unit)
        for i in range(self.combo_align.count()):
            if self.combo_align.itemData(i) == tpl.align_mode:
                self.combo_align.setCurrentIndex(i)
                break
        self.spin_hz.setValue(float(tpl.fixed_hz))
        self._validate_live()

    def _on_edit_user_template(self, tpl: formula_templates.FormulaTemplate) -> None:
        dlg = SaveTemplateDialog(default_name=tpl.name, default_desc=tpl.description, parent=self)
        if tpl.bind_mode == "keep":
            dlg.radio_keep.setChecked(True)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            name, desc, bind_mode = dlg.values()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        if not name:
            return
        tpl.name = name
        tpl.description = desc
        tpl.bind_mode = bind_mode
        formula_templates.update_template(tpl)
        self.resource_panel.refresh_templates()

    def _on_delete_user_template(self, tpl_id: str) -> None:
        formula_templates.delete_template(tpl_id)
        self.resource_panel.refresh_templates()

    def _on_pill_clicked(self, inner: str, s0: int, s1: int, global_pos: QPoint) -> None:
        meta = self._sig_by_key.get(inner) or self._sig_by_name.get(inner)

        def _replace(new_key: str) -> None:
            self.edit_expr.replace_span(s0, s1, self._token_for_signal_key(new_key))

        pop = SignalDetailPopover(
            token=inner,
            sig_meta=meta,
            all_signals=self._signals,
            on_replace=_replace,
            parent=self,
        )
        pop.move(global_pos)
        pop.show()

    def _on_align_changed(self) -> None:
        mode = str(self.combo_align.currentData() or "union")
        if mode == "trigger":
            self._ensure_trigger_combo_populated()
        self.combo_trigger.setVisible(mode == "trigger")
        self.spin_hz.setVisible(mode == "fixed")
        if not getattr(self, "_building_ui", False):
            self._validate_live()

    def _expand_variable_refs(self, expr: str) -> str:
        """Inline named variable references `[VarName]` into valid expression text for compilation."""
        by_name = self._vars_by_name
        if not by_name:
            return expr
        out = expr
        for _ in range(8):
            changed = False

            def _sub(match: re.Match[str]) -> str:
                nonlocal changed
                tok = match.group(1)
                if tok in self._sig_by_key or tok in self._sig_by_name:
                    return match.group(0)
                rec = by_name.get(tok)
                if rec is not None and rec.expr:
                    changed = True
                    return f"({rec.expr})"
                return match.group(0)

            out = re.sub(r"\[([^\[\]]+)\]", _sub, out)
            if not changed:
                break
        return out

    def current_spec(self) -> Any:
        vars_map: dict[str, str] = {}
        va = str(self.combo_var_a.currentData() or "").strip()
        vb = str(self.combo_var_b.currentData() or "").strip()
        if va:
            vars_map["A"] = va
        if vb:
            vars_map["B"] = vb
        mode = str(self.combo_align.currentData() or "union")
        return self._ce.ComputedSignalSpec(
            key=self._editing_key,
            name=self.edit_name.text().strip() or "计算信号",
            unit=self.edit_unit.text().strip(),
            expr=self.edit_expr.text().strip(),
            vars=vars_map,
            align_mode=mode,
            trigger_key=str(self.combo_trigger.currentData() or "") if mode == "trigger" else "",
            fixed_hz=float(self.spin_hz.value()),
        )

    def _validate_live(self) -> None:
        if not hasattr(self, "lbl_status") or not hasattr(self, "btn_ok"):
            return
        pal = theme_tokens.current()
        uses_ab = self._uses_ab_placeholders(self.edit_expr.text())
        if uses_ab and not self._ab_combos_populated:
            self._populate_ab_combos(self._ab_initial_existing)
        spec = self.current_spec()
        self._ab_strip.setVisible(uses_ab)

        if not self.edit_name.text().strip():
            self._compiled_ok = False
            self.lbl_status.setStyleSheet(f"color: {pal.error};")
            self.lbl_status.setText("✗ 请输入计算信号名称")
            self.btn_ok.setEnabled(False)
            self.btn_preview.setEnabled(False)
            return

        if not spec.expr:
            self._compiled_ok = False
            self.lbl_status.setStyleSheet(f"color: {pal.text_muted};")
            self.lbl_status.setText("正在编辑公式 — 可从右侧拖入信号或函数")
            self.btn_ok.setEnabled(False)
            self.btn_preview.setEnabled(False)
            return

        expanded_spec = self._ce.ComputedSignalSpec(
            key=spec.key,
            name=spec.name,
            unit=spec.unit,
            expr=self._expand_variable_refs(spec.expr),
            vars=spec.vars,
            align_mode=spec.align_mode,
            trigger_key=spec.trigger_key,
            fixed_hz=spec.fixed_hz,
        )
        try:
            _spec_json, refs, missing = self._ce.build_rust_spec_json(
                expanded_spec, catalog_keys=self._catalog_keys
            )
        except self._ce.ExprCompileError as exc:
            self._compiled_ok = False
            self.lbl_status.setStyleSheet(f"color: {pal.error};")
            self.lbl_status.setText(f"✗ {exc}")
            self.btn_ok.setEnabled(False)
            self.btn_preview.setEnabled(False)
            return

        self._compiled_ok = True
        self.btn_ok.setEnabled(True)
        self.btn_preview.setEnabled(self._preview_fn is not None and not missing)
        if missing:
            self.lbl_status.setStyleSheet(f"color: {pal.warning};")
            self.lbl_status.setText(f"⚠ 语法有效，但缺少输入信号：{', '.join(missing)}")
        else:
            self.lbl_status.setStyleSheet(f"color: {pal.success};")
            if refs:
                ref_names = [self._key_to_name.get(k, k) for k in refs]
                ref_summary = "、".join(ref_names[:3]) + ("…" if len(ref_names) > 3 else "")
                self.lbl_status.setText(f"✓ 公式有效 · {len(refs)} 个输入信号（{ref_summary}）")
            else:
                self.lbl_status.setText("✓ 常量公式有效")

    def _on_preview_clicked(self) -> None:
        if self._preview_fn is None or not self._compiled_ok:
            return
        pal = theme_tokens.current()
        spec = self.current_spec()
        expanded_spec = self._ce.ComputedSignalSpec(
            key=spec.key,
            name=spec.name,
            unit=spec.unit,
            expr=self._expand_variable_refs(spec.expr),
            vars=spec.vars,
            align_mode=spec.align_mode,
            trigger_key=spec.trigger_key,
            fixed_hz=spec.fixed_hz,
        )
        try:
            spec_json, _refs, _missing = self._ce.build_rust_spec_json(
                expanded_spec, catalog_keys=self._catalog_keys
            )
            res = self._preview_fn(spec_json)
        except Exception as exc:  # noqa: BLE001
            self.lbl_status.setStyleSheet(f"color: {pal.error};")
            self.lbl_status.setText(f"✗ 试算失败：{exc}")
            return

        cnt = int(res.get("count") or 0)
        unit = spec.unit
        if cnt <= 0:
            self.lbl_status.setStyleSheet(f"color: {pal.warning};")
            self.lbl_status.setText("⚠ 试算结果为空（0 点，可能输入信号时间段无重叠）")
            for k in ("count", "vmin", "vmax", "mean"):
                self._metric_vals[k].setText("0" if k == "count" else "—")
                self._metric_units[k].setText("")
        else:
            vmin = float(res.get("vmin", 0.0))
            vmax = float(res.get("vmax", 0.0))
            mean = float(res.get("mean", 0.0))
            self._metric_vals["count"].setText(f"{cnt:,}")
            self._metric_units["count"].setText("")
            self._metric_vals["vmin"].setText(f"{vmin:.4g}")
            self._metric_units["vmin"].setText(unit)
            self._metric_vals["vmax"].setText(f"{vmax:.4g}")
            self._metric_units["vmax"].setText(unit)
            self._metric_vals["mean"].setText(f"{mean:.4g}")
            self._metric_units["mean"].setText(unit)
            self.btn_preview.setText("重新试算")
            self.lbl_status.setStyleSheet(f"color: {pal.success};")
            self.lbl_status.setText(f"✓ 试算成功 · {cnt:,} 点")

    def apply_theme(self, mode: str | None = None) -> None:
        pal = theme_tokens.palette_for(mode)
        is_dark = pal.mode == theme_tokens.DARK_MODE
        dlg_bg = "#1E1E1C" if is_dark else "#FFFFFF"
        card_bg = "#252522" if is_dark else "#F8F7F4"
        input_bg = "#232320" if is_dark else "#FFFFFF"
        op_bar_bg = "#222220" if is_dark else "#FAF9F6"
        primary_bg = "#ECEAE4" if is_dark else "#1C1B19"
        primary_fg = "#181816" if is_dark else "#FFFFFF"
        primary_hover = "#FFFFFF" if is_dark else "#32302C"
        primary_dis_bg = "#33322E" if is_dark else "#E5E2DA"
        primary_dis_fg = "#7A766E" if is_dark else "#A6A198"

        self.setStyleSheet(
            f"""
            QDialog#formulaEditorDialog {{
                background: {dlg_bg};
                color: {pal.text_primary};
            }}
            QFrame#formulaDialogHeader {{
                background: {dlg_bg};
                border-bottom: 1px solid {pal.border};
            }}
            QLabel#formulaDialogTitle {{
                color: {pal.text_primary};
                font-size: 18px;
                font-weight: 700;
            }}
            QWidget#formulaLeftPane {{
                background: {dlg_bg};
            }}
            QLabel#formulaFieldLabel {{
                color: {pal.text_secondary};
                font-size: 12px;
                font-weight: 500;
            }}
            QLabel#formulaSectionHeading {{
                color: {pal.text_primary};
                font-size: 13.5px;
                font-weight: 600;
            }}
            QLineEdit#formulaFieldInput, QComboBox#formulaCombo {{
                background: {input_bg};
                color: {pal.text_primary};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 7px 11px;
                font-size: 13px;
            }}
            QLineEdit#formulaFieldInput:focus, QComboBox#formulaCombo:focus {{
                border: 1px solid {pal.accent};
            }}
            QPushButton#formulaActionBtn {{
                background: {input_bg};
                color: {pal.text_primary};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton#formulaActionBtn:hover {{
                border-color: {pal.border_hover};
                background: {pal.hover};
            }}
            QPushButton#formulaActionBtn:disabled {{
                color: {pal.text_muted};
            }}
            QPushButton#formulaGhostBtn {{
                background: transparent;
                color: {pal.text_secondary};
                border: none;
                padding: 5px 8px;
                font-size: 12px;
            }}
            QPushButton#formulaGhostBtn:hover {{
                color: {pal.text_primary};
            }}
            QFrame#formulaEditorCard {{
                background: {'#1A1A18' if is_dark else '#FFFFFF'};
                border: 1px solid {pal.border};
                border-radius: 9px;
            }}
            QFrame#formulaOpBar {{
                background: {op_bar_bg};
                border-bottom: 1px solid {pal.border};
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
            }}
            QToolButton#formulaOpBtn {{
                background: transparent;
                color: {pal.text_secondary};
                border: none;
                border-radius: 5px;
                font-size: 13px;
                font-weight: 600;
            }}
            QToolButton#formulaOpBtn:hover {{
                background: {pal.hover};
                color: {pal.text_primary};
            }}
            QToolButton#formulaOpTextBtn {{
                background: transparent;
                color: {pal.text_muted};
                border: none;
                border-radius: 5px;
                padding: 2px 7px;
                font-size: 12px;
            }}
            QToolButton#formulaOpTextBtn:hover {{
                background: {pal.hover};
                color: {pal.text_primary};
            }}
            QFrame#formulaAbStrip {{
                background: {card_bg};
                border: 1px solid {pal.border};
                border-radius: 7px;
            }}
            QLabel#formulaStatusLabel {{
                font-size: 12px;
            }}
            QFrame#formulaPreviewCard {{
                background: {card_bg};
                border: 1px solid {pal.border};
                border-radius: 9px;
            }}
            QFrame#formulaPreviewDiv {{
                background: {pal.border};
                border: none;
            }}
            QLabel#formulaMetricTitle {{
                color: {pal.text_muted};
                font-size: 11.5px;
            }}
            QLabel#formulaMetricValue {{
                color: {pal.text_primary};
                font-size: 17px;
                font-weight: 700;
            }}
            QLabel#formulaMetricUnit {{
                color: {pal.text_muted};
                font-size: 11.5px;
                padding-bottom: 1px;
            }}
            QFrame#formulaDialogFooter {{
                background: {dlg_bg};
                border-top: 1px solid {pal.border};
            }}
            QLabel#formulaDirtyLabel {{
                color: {pal.text_muted};
                font-size: 12px;
            }}
            QPushButton#formulaCancelBtn {{
                background: {input_bg};
                color: {pal.text_primary};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 7px 20px;
                font-size: 13px;
                font-weight: 500;
            }}
            QPushButton#formulaCancelBtn:hover {{
                background: {pal.hover};
            }}
            QPushButton#formulaPrimaryBtn {{
                background: {primary_bg};
                color: {primary_fg};
                border: none;
                border-radius: 7px;
                padding: 7px 22px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#formulaPrimaryBtn:hover {{
                background: {primary_hover};
            }}
            QPushButton#formulaPrimaryBtn:disabled {{
                background: {primary_dis_bg};
                color: {primary_dis_fg};
            }}
            """
            + self.resource_panel.build_stylesheet(mode)
        )
        self.edit_expr.apply_theme(mode)
        self.resource_panel.apply_theme(mode, apply_qss=False)


__all__ = [
    "ComputedSignalDialogV2",
    "SaveTemplateDialog",
    "SaveVariableDialog",
    "SignalDetailPopover",
    "VariableRebindDialog",
]
