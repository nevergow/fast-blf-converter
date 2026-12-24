"""Stage C (C2 & C4): Single-screen WYSIWYG External Data Import Preview Dialog.

Key guarantees:
- Displays strictly <= 50 raw rows from Rust `core.inspect_external_table(...)` (decoupled from total file length).
- Color-coded rows & cells WITH explicit text legend:
  * Gray: 备注 / 跳过行
  * Blue: 表头行 (right-click any row -> "设为表头行")
  * Green: 有效时间戳
  * Red: 时间/数值解析失败
- Plain-language cleaning toggles (去除反引号 / 去除配对引号 / 去除首尾空格 / 跳过空行与备注行).
- Time column + optional Date+Time dual-column merge + format preset + ambiguity warning banner.
- C4 AI collaboration: "导出前 20 行样例给 AI" (strictly <= 20 raw rows) & "粘贴配方 JSON" + "保存为设备配方".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import fast_blf_core as core

try:
    import external_preview
    import external_recipes
    import theme_tokens
except ImportError:
    from gui import external_preview, external_recipes, theme_tokens

MAX_PREVIEW_ROWS = 50


class ExternalImportDialog(QDialog):
    """Single-screen WYSIWYG preview, cleaning, time recognition & recipe dialog (C2 & C4)."""

    def __init__(
        self,
        *,
        file_path: str | Path,
        initial_recipe: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"导入外部台架数据 — {Path(file_path).name}")
        self.setSizeGripEnabled(True)
        self.resize(1080, 680)
        self.setMinimumSize(860, 560)

        self._file_path = str(Path(file_path).expanduser().resolve())
        self._inspect = core.inspect_external_table(
            self._file_path,
            (initial_recipe or {}).get("sheet_name"),
            MAX_PREVIEW_ROWS,
        )
        if initial_recipe is not None:
            # Editing a saved recipe: keep the user's explicit choices.
            self._recipe = external_recipes.validate_recipe(initial_recipe)
            if self._inspect.get("file_kind") == "xlsx" and not self._recipe.get("sheet_name"):
                # 旧配方/旧工程可能没有记录工作表；补成 inspect 实际选中的那张表，
                # 使预览与正式导入读取同一工作表。
                self._recipe["sheet_name"] = self._inspect.get("selected_sheet")
        else:
            self._recipe = external_recipes.make_default_recipe_from_inspect(self._inspect)
            # New imports always open in "auto" mode; the 50-row probe/preview
            # runs immediately at the end of __init__.
            self._recipe["time_config"]["format"] = "auto"
        self._header_row = int(self._recipe["header_row"])
        self._data_start_row = int(self._recipe.get("data_start_row", self._header_row + 1))
        self._selected_cols: dict[int, tuple[str, str]] = {
            int(c["index"]): (str(c["name"]), str(c.get("unit") or ""))
            for c in self._recipe["columns"]
        }
        self._build_ui()
        self._refresh_preview_table()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # ---- Top bar: Sheet selector (xlsx) + cleaning toggles + AI recipe buttons ----
        top = QHBoxLayout()
        top.setSpacing(10)
        self.lbl_sheet = QLabel("工作表：", self)
        self.combo_sheet = QComboBox(self)
        sheets = list(self._inspect.get("sheets") or [])
        for sh in sheets:
            self.combo_sheet.addItem(
                f"{sh['name']} ({sh['valid_rows']} 行有效数据)",
                sh["name"],
            )
        sel_sheet = self._inspect.get("selected_sheet")
        if sel_sheet:
            idx = self.combo_sheet.findData(sel_sheet)
            if idx >= 0:
                self.combo_sheet.setCurrentIndex(idx)
        self.combo_sheet.currentIndexChanged.connect(self._on_sheet_changed)
        has_sheets = bool(sheets)
        self.lbl_sheet.setVisible(has_sheets)
        self.combo_sheet.setVisible(has_sheets)
        top.addWidget(self.lbl_sheet)
        top.addWidget(self.combo_sheet)

        top.addWidget(QLabel("表头行：", self))
        self.spin_header = QSpinBox(self)
        self.spin_header.setRange(0, MAX_PREVIEW_ROWS - 1)
        self.spin_header.setValue(self._header_row)
        self.spin_header.valueChanged.connect(self._on_header_row_changed)
        top.addWidget(self.spin_header)

        top.addStretch(1)

        self.btn_export_ai = QPushButton("导出前 20 行样例给 AI", self)
        self.btn_export_ai.clicked.connect(self._on_export_ai_sample)
        top.addWidget(self.btn_export_ai)

        self.btn_paste_recipe = QPushButton("粘贴配方 JSON", self)
        self.btn_paste_recipe.clicked.connect(self._on_paste_recipe)
        top.addWidget(self.btn_paste_recipe)

        self.btn_save_recipe = QPushButton("保存为设备配方", self)
        self.btn_save_recipe.clicked.connect(self._on_save_recipe)
        top.addWidget(self.btn_save_recipe)
        root.addLayout(top)

        # ---- Cleaning & Time config strip ----
        opt_row = QHBoxLayout()
        opt_row.setSpacing(12)
        cleaning = self._recipe.get("cleaning") or {}
        self.chk_backticks = QCheckBox("去除包裹反引号 (`)", self)
        self.chk_backticks.setChecked(bool(cleaning.get("strip_backticks", True)))
        self.chk_quotes = QCheckBox("去除配对引号", self)
        self.chk_quotes.setChecked(bool(cleaning.get("strip_quotes", True)))
        self.chk_ws = QCheckBox("去除首尾空格", self)
        self.chk_ws.setChecked(bool(cleaning.get("strip_whitespace", True)))
        self.chk_skip_empty = QCheckBox("跳过空行/备注行", self)
        self.chk_skip_empty.setChecked(bool(cleaning.get("skip_empty_rows", True)))
        self.chk_time_suffix = QCheckBox("剥离时间末尾单位 (s / sec)", self)
        self.chk_time_suffix.setChecked(bool(cleaning.get("strip_time_suffix", True)))
        self.chk_time_suffix.setToolTip("如 2026/11/24 18:52:33.0s → 2026/11/24 18:52:33.0（仅当前一字符为数字时剥离）")
        for cb in (self.chk_backticks, self.chk_quotes, self.chk_ws, self.chk_skip_empty, self.chk_time_suffix):
            cb.toggled.connect(self._refresh_preview_table)
            opt_row.addWidget(cb)
        opt_row.addStretch(1)
        root.addLayout(opt_row)

        time_row = QHBoxLayout()
        time_row.setSpacing(8)
        time_row.addWidget(QLabel("时间列：", self))
        self.combo_time_col = QComboBox(self)
        time_row.addWidget(self.combo_time_col, 1)

        time_row.addWidget(QLabel("日期列（可选拼合）：", self))
        self.combo_date_col = QComboBox(self)
        time_row.addWidget(self.combo_date_col, 1)

        time_row.addWidget(QLabel("时间格式：", self))
        self.combo_time_fmt = QComboBox(self)
        for fmt_id, fmt_lbl in (
            ("auto", "自动识别"),
            ("iso", "ISO (YYYY-MM-DD HH:MM:SS)"),
            ("slash_ymd", "斜杠日期 (YYYY/MM/DD HH:MM:SS)"),
            ("compact_ymd", "紧凑日期 (YYYYMMDDHHMMSS)"),
            ("excel_serial_1900", "Excel 1900 序列"),
            ("excel_serial_1904", "Excel 1904 序列"),
            ("unix_s", "Unix 秒"),
            ("unix_ms", "Unix 毫秒"),
            ("unix_us", "Unix 微秒"),
            ("relative_s", "相对秒 (s)"),
            ("relative_ms", "相对毫秒 (ms)"),
        ):
            self.combo_time_fmt.addItem(fmt_lbl, fmt_id)
        self.combo_time_fmt.addItem(
            "自定义 (Excel 样式)", external_preview.CUSTOM_FORMAT_OPTION
        )
        combo_id, custom_text = external_preview.split_time_format(
            str(self._recipe["time_config"]["format"])
        )
        fidx = self.combo_time_fmt.findData(combo_id)
        if fidx >= 0:
            self.combo_time_fmt.setCurrentIndex(fidx)
        self.combo_time_fmt.currentIndexChanged.connect(self._on_time_format_changed)
        time_row.addWidget(self.combo_time_fmt, 1)
        root.addLayout(time_row)

        # ---- Excel-like custom time format + presets ----
        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        self.lbl_custom_fmt = QLabel("自定义时间格式：", self)
        self.edit_custom_fmt = QLineEdit(self)
        self.edit_custom_fmt.setObjectName("externalCustomTimeFormatEdit")
        self.edit_custom_fmt.setPlaceholderText('例如 yyyy/MM/dd HH:mm:ss.f"s"  （Excel 风格）')
        self.edit_custom_fmt.setClearButtonEnabled(True)
        self.edit_custom_fmt.setText(custom_text)
        self.edit_custom_fmt.textChanged.connect(self._refresh_preview_table)
        custom_row.addWidget(self.lbl_custom_fmt)
        custom_row.addWidget(self.edit_custom_fmt, 1)
        root.addLayout(custom_row)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(QLabel("常用预设：", self))
        for preset in external_preview.PREVIEW_TIME_FORMAT_PRESETS:
            btn_preset = QPushButton(preset, self)
            btn_preset.setObjectName("externalTimeFormatPresetBtn")
            btn_preset.setToolTip(f"使用自定义时间格式 {preset}")
            btn_preset.setStyleSheet("QPushButton { font-size: 11px; padding: 3px 8px; }")
            btn_preset.clicked.connect(
                lambda _c=False, pat=preset: self._apply_custom_format_preset(pat)
            )
            preset_row.addWidget(btn_preset)
        preset_row.addStretch(1)
        root.addLayout(preset_row)
        self._sync_time_format_enabled()

        # ---- Color Legend + Ambiguity/Status Banner ----

        # ---- Color Legend + Ambiguity/Status Banner ----
        leg_row = QHBoxLayout()
        leg_row.setSpacing(12)
        for bg_hex, label in (
            ("#ECEAE4", "灰：备注 / 跳过行"),
            ("#DFECF7", "蓝：表头行（右键任意行可设为表头）"),
            ("#E4F3EA", "绿：有效时间戳"),
            ("#FBE6E5", "红：解析失败值"),
        ):
            chip = QLabel(f"  {label}  ", self)
            chip.setStyleSheet(
                f"background: {bg_hex}; color: #1C1B19; border-radius: 4px; font-size: 11px; padding: 2px 4px;"
            )
            leg_row.addWidget(chip)
        leg_row.addStretch(1)
        self.lbl_stats = QLabel("", self)
        leg_row.addWidget(self.lbl_stats)
        root.addLayout(leg_row)

        self.lbl_warning = QLabel("", self)
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.setVisible(False)
        root.addWidget(self.lbl_warning)

        # ---- Preview Table (strictly <= 50 raw rows) ----
        self.table = QTableWidget(self)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        root.addWidget(self.table, 3)

        # ---- Selected columns & units table ----
        root.addWidget(QLabel("选择待导入数值列及单位：", self))
        self.col_table = QTableWidget(self)
        self.col_table.setColumnCount(4)
        self.col_table.setHorizontalHeaderLabels(["导入", "列索引", "信号名", "单位"])
        self.col_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.col_table.setMaximumHeight(150)
        root.addWidget(self.col_table, 1)

        # ---- Footer ----
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("确认导入", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        foot.addWidget(btn_cancel)
        foot.addWidget(self.btn_ok)
        root.addLayout(foot)

        self._rebuild_column_controls()
        self.col_table.itemChanged.connect(self._on_column_selection_changed)
        self.combo_time_col.currentIndexChanged.connect(self._refresh_preview_table)
        self.combo_date_col.currentIndexChanged.connect(self._refresh_preview_table)

    def _on_sheet_changed(self) -> None:
        sheet = str(self.combo_sheet.currentData() or "")
        if not sheet:
            return
        self._inspect = core.inspect_external_table(self._file_path, sheet, MAX_PREVIEW_ROWS)
        self._recipe = external_recipes.make_default_recipe_from_inspect(self._inspect)
        self._recipe["time_config"]["format"] = "auto"
        self._header_row = int(self._recipe["header_row"])
        self._data_start_row = int(self._recipe.get("data_start_row", self._header_row + 1))
        self.spin_header.blockSignals(True)
        self.spin_header.setValue(self._header_row)
        self.spin_header.blockSignals(False)
        self._selected_cols = {
            int(c["index"]): (str(c["name"]), str(c.get("unit") or ""))
            for c in self._recipe["columns"]
        }
        self._rebuild_column_controls()
        self._refresh_preview_table()

    def _on_header_row_changed(self, row: int) -> None:
        self._header_row = int(row)
        self._data_start_row = self._header_row + 1
        self._rebuild_column_controls()
        self._refresh_preview_table()

    def _on_column_selection_changed(self, _item) -> None:  # noqa: ANN001
        # 勾选/取消数值列后，预览只对这些列做数值校验。
        self._refresh_preview_table()

    def _on_table_context_menu(self, pos) -> None:  # noqa: ANN001
        item = self.table.itemAt(pos)
        if item is None:
            return
        r = item.row()
        menu = QMenu(self)
        act_hdr = menu.addAction(f"将第 {r + 1} 行设为表头行")
        if menu.exec(self.table.viewport().mapToGlobal(pos)) is act_hdr:
            self.spin_header.setValue(r)

    def _sync_time_format_enabled(self) -> None:
        is_custom = (
            self.combo_time_fmt.currentData()
            == external_preview.CUSTOM_FORMAT_OPTION
        )
        self.edit_custom_fmt.setEnabled(is_custom)
        self.lbl_custom_fmt.setEnabled(is_custom)

    def _on_time_format_changed(self) -> None:
        self._sync_time_format_enabled()
        self._refresh_preview_table()

    def _apply_custom_format_preset(self, pattern: str) -> None:
        idx = self.combo_time_fmt.findData(external_preview.CUSTOM_FORMAT_OPTION)
        if idx >= 0 and idx != self.combo_time_fmt.currentIndex():
            self.combo_time_fmt.blockSignals(True)
            self.combo_time_fmt.setCurrentIndex(idx)
            self.combo_time_fmt.blockSignals(False)
        self._sync_time_format_enabled()
        self.edit_custom_fmt.setText(pattern)
        self._refresh_preview_table()

    def _cleaning_config(self) -> dict[str, Any]:
        return {
            "strip_backticks": self.chk_backticks.isChecked(),
            "strip_quotes": self.chk_quotes.isChecked(),
            "strip_whitespace": self.chk_ws.isChecked(),
            "skip_empty_rows": self.chk_skip_empty.isChecked(),
            "strip_time_suffix": self.chk_time_suffix.isChecked(),
            "comment_prefixes": ["#", "//"],
        }

    def _current_time_format(self) -> str:
        return external_preview.combine_time_format(
            str(self.combo_time_fmt.currentData() or "auto"),
            self.edit_custom_fmt.text(),
        )

    def _preview_spec(self) -> dict[str, Any]:
        tcol = self.combo_time_col.currentData()
        dcol = self.combo_date_col.currentData()
        return external_preview.build_preview_spec(
            header_row=int(self._header_row),
            data_start_row=int(self._data_start_row),
            time_col_index=int(tcol) if tcol is not None else 0,
            date_col_index=int(dcol) if dcol is not None else None,
            time_format=self._current_time_format(),
            timezone_offset_s=int(self._recipe["time_config"].get("timezone_offset_s", 0)),
            date1904=bool(self._inspect.get("date1904")),
            cleaning=self._cleaning_config(),
            selected_columns=self._selected_column_indices(),
        )

    def _selected_column_indices(self) -> list[int]:
        """当前勾选参与导入的数值列索引；与 build_recipe 读取同一份表格状态。"""
        indices: list[int] = []
        rows = self.col_table.rowCount()
        if rows > 0:
            for r in range(rows):
                chk = self.col_table.item(r, 0)
                if chk is not None and chk.checkState() == Qt.CheckState.Checked:
                    indices.append(r)
            return indices
        return sorted(self._selected_cols)

    def _current_sheet_name(self) -> str | None:
        """当前预览/即将导入的实际工作表。不得依据控件是否可见判断。"""
        if self.combo_sheet.count() > 0:
            data = self.combo_sheet.currentData()
            if data:
                return str(data)
        sel = self._inspect.get("selected_sheet")
        return str(sel) if sel else None

    def _evaluate_preview(self) -> dict[str, Any]:
        rows = list(self._inspect.get("preview_rows") or [])[:MAX_PREVIEW_ROWS]
        return external_preview.evaluate_preview(rows, self._preview_spec())

    def _current_headers(self) -> list[str]:
        rows = list(self._inspect.get("preview_rows") or [])
        if self._header_row < len(rows):
            # 表头文本使用与真实导入相同的 Rust 清洗规则生成。
            ev = self._evaluate_preview()
            ev_rows = ev.get("rows") or []
            if self._header_row < len(ev_rows):
                cells = ev_rows[self._header_row].get("cells") or []
                if cells:
                    return [str(c.get("cleaned") or "") for c in cells]
            return [str(c or "") for c in rows[self._header_row]]
        return []

    def _rebuild_column_controls(self) -> None:
        # 重建勾选状态期间不要触发 itemChanged → 预览刷新级联。
        self.col_table.blockSignals(True)
        headers = self._current_headers()
        self.combo_time_col.blockSignals(True)
        self.combo_date_col.blockSignals(True)
        self.combo_time_col.clear()
        self.combo_date_col.clear()
        self.combo_date_col.addItem("（无 — 单列时间）", None)
        for i, h in enumerate(headers):
            lbl = f"[{i}] {h or f'Col{i+1}'}"
            self.combo_time_col.addItem(lbl, i)
            self.combo_date_col.addItem(lbl, i)

        tc = self._recipe["time_config"]
        t_idx = self.combo_time_col.findData(int(tc["col_index"]))
        if t_idx >= 0:
            self.combo_time_col.setCurrentIndex(t_idx)
        d_idx = self.combo_date_col.findData(tc.get("date_col_index"))
        if d_idx >= 0:
            self.combo_date_col.setCurrentIndex(d_idx)
        self.combo_time_col.blockSignals(False)
        self.combo_date_col.blockSignals(False)

        self.col_table.setRowCount(len(headers))
        tcol = int(self.combo_time_col.currentData() or 0)
        dcol = self.combo_date_col.currentData()
        for i, h in enumerate(headers):
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            is_sel = i in self._selected_cols if self._selected_cols else (i != tcol and i != dcol)
            chk_item.setCheckState(Qt.CheckState.Checked if is_sel else Qt.CheckState.Unchecked)
            self.col_table.setItem(i, 0, chk_item)

            idx_item = QTableWidgetItem(str(i))
            idx_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.col_table.setItem(i, 1, idx_item)

            def_name, def_unit = self._selected_cols.get(i, (h or f"Col{i+1}", ""))
            self.col_table.setItem(i, 2, QTableWidgetItem(def_name))
            self.col_table.setItem(i, 3, QTableWidgetItem(def_unit))
        self.col_table.blockSignals(False)

    def _refresh_preview_table(self) -> None:
        rows = list(self._inspect.get("preview_rows") or [])[:MAX_PREVIEW_ROWS]
        ncols = max((len(r) for r in rows), default=0)
        self.table.setRowCount(len(rows))
        self.table.setColumnCount(ncols)
        self.table.setHorizontalHeaderLabels([f"列 {i}" for i in range(ncols)])

        ev = self._evaluate_preview()
        ev_rows = ev.get("rows") or []

        c_gray = QColor("#ECEAE4")
        c_blue = QColor("#DFECF7")
        c_green = QColor("#E4F3EA")
        c_red = QColor("#FBE6E5")

        for r_idx, raw_row in enumerate(rows):
            row_ev = ev_rows[r_idx] if r_idx < len(ev_rows) else {}
            kind = str(row_ev.get("kind") or "before")
            cells = row_ev.get("cells") or []
            for c_idx in range(ncols):
                raw_val = raw_row[c_idx] if c_idx < len(raw_row) else ""
                cell_ev = cells[c_idx] if c_idx < len(cells) else {}
                cleaned = str(cell_ev.get("cleaned") or "")
                it = QTableWidgetItem(raw_val)
                if cleaned != raw_val:
                    it.setToolTip(f"清洗后：{cleaned}")
                if kind == "header":
                    it.setBackground(c_blue)
                elif kind in ("skip", "before"):
                    it.setBackground(c_gray)
                elif kind == "data":
                    if cell_ev.get("time_ok") is True:
                        it.setBackground(c_green)
                    elif cell_ev.get("time_ok") is False:
                        it.setBackground(c_red)
                    elif cell_ev.get("value_ok") is False:
                        it.setBackground(c_red)
                self.table.setItem(r_idx, c_idx, it)

        ok_time = int(ev.get("ok_time") or 0)
        fail_time = int(ev.get("fail_time") or 0)
        fail_vals = int(ev.get("fail_values") or 0)
        data_rows = int(ev.get("data_rows") or 0)
        self.lbl_stats.setText(
            f"预览 {len(rows)} 行（封顶 50）· 有效时间 {ok_time} 行"
            f" · 时间失败 {fail_time} 行 · 异常数值 {fail_vals} 格"
        )

        warn_msgs: list[str] = []
        fmt_err = ev.get("format_error")
        if fmt_err:
            warn_msgs.append(f"自定义时间格式无效：{fmt_err}")
        tcands = list(self._inspect.get("time_candidates") or [])
        for cand in tcands[:2]:
            if cand.get("warning"):
                warn_msgs.append(str(cand["warning"]))
        if data_rows > 0 and ok_time == 0 and not fmt_err:
            warn_msgs.append(
                "当前设置下没有任何一行能解析出有效时间，直接确认导入会失败；"
                "请调整时间列 / 时间格式（可试自定义格式）或清洗选项。"
            )
        if warn_msgs:
            pal = theme_tokens.current()
            self.lbl_warning.setStyleSheet(f"color: {pal.warning}; font-size: 12px;")
            self.lbl_warning.setText("⚠ " + "；".join(warn_msgs))
            self.lbl_warning.setVisible(True)
        else:
            self.lbl_warning.setVisible(False)

    def build_recipe(self) -> dict[str, Any]:
        ev = self._evaluate_preview()
        fmt_err = ev.get("format_error")
        if fmt_err:
            raise ValueError(f"自定义时间格式无效：{fmt_err}")
        headers = self._current_headers()
        cols: list[dict[str, Any]] = []
        for r in range(self.col_table.rowCount()):
            chk = self.col_table.item(r, 0)
            if chk is None or chk.checkState() != Qt.CheckState.Checked:
                continue
            nm = (self.col_table.item(r, 2).text() if self.col_table.item(r, 2) else f"Col{r+1}").strip()
            un = (self.col_table.item(r, 3).text() if self.col_table.item(r, 3) else "").strip()
            cols.append({"index": r, "name": nm or f"Col{r+1}", "unit": un})
        if not cols:
            raise ValueError("请至少勾选 1 个需要导入的数值列")
        sheet_name = self._current_sheet_name()
        return external_recipes.validate_recipe(
            {
                "schema_version": external_recipes.RECIPE_SCHEMA_VERSION,
                "id": self._recipe["id"],
                "name": self._recipe["name"],
                "file_kind": self._inspect["file_kind"],
                # 对话框 accept 后已不可见（isVisible() 为 False），这里必须取控件
                # 当前实际选中的数据，而不是用可见性决定工作表。
                "sheet_name": sheet_name,
                "encoding": self._recipe.get("encoding", "auto"),
                "delimiter": self._recipe.get("delimiter", "auto"),
                "header_row": int(self._header_row),
                "data_start_row": int(self._data_start_row),
                "header_fingerprint": external_preview.header_fingerprint(
                    str(self._inspect["file_kind"]), headers
                ),
                "header_columns": headers,
                "cleaning": self._cleaning_config(),
                "time_config": {
                    "col_index": int(self.combo_time_col.currentData() or 0),
                    "date_col_index": self.combo_date_col.currentData(),
                    "format": self._current_time_format(),
                    "timezone_offset_s": int(self._recipe["time_config"].get("timezone_offset_s", 0)),
                    "default_offset_strategy": "absolute_origin",
                },
                "columns": cols,
            }
        )

    def _on_export_ai_sample(self) -> None:
        sample = external_recipes.export_ai_sample_payload(self._inspect, max_rows=20)
        text = json.dumps(sample, ensure_ascii=False, indent=2)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self.lbl_stats.setText(f"✓ 已复制前 {sample['sample_rows_count']} 行样例 JSON 到剪贴板（严格封顶 20 行）")

    def _on_paste_recipe(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("粘贴设备导入配方 JSON")
        dlg.resize(540, 380)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("粘贴符合 external_recipe_v1.schema.json 的声明式配方 JSON：", dlg))
        ed = QPlainTextEdit(dlg)
        lay.addWidget(ed, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_c = QPushButton("取消", dlg)
        b_c.clicked.connect(dlg.reject)
        b_o = QPushButton("校验并应用到预览", dlg)
        b_o.clicked.connect(dlg.accept)
        btns.addWidget(b_c)
        btns.addWidget(b_o)
        lay.addLayout(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.apply_recipe_json_text(ed.toPlainText())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "配方校验失败", str(exc))
            return

    def apply_recipe_json_text(self, raw_text: str) -> None:
        """粘贴配方的应用入口（GUI 与测试共用）。校验失败时抛出异常且不改动状态。"""
        parsed = external_recipes.parse_recipe_json_text(raw_text)
        self._apply_parsed_recipe(parsed)

    def _recipe_cleaned_headers(
        self,
        insp: dict[str, Any],
        parsed: dict[str, Any],
    ) -> list[str]:
        """按配方配置（与真实导入同一 Rust 清洗）求值配方表头行的清洗后表头。"""
        rows = list(insp.get("preview_rows") or [])[:MAX_PREVIEW_ROWS]
        hrow = int(parsed["header_row"])
        tc = parsed["time_config"]
        spec = external_preview.build_preview_spec(
            header_row=hrow,
            data_start_row=int(parsed.get("data_start_row", hrow + 1)),
            time_col_index=int(tc["col_index"]),
            date_col_index=tc.get("date_col_index"),
            time_format=str(tc["format"]),
            timezone_offset_s=int(tc.get("timezone_offset_s", 0)),
            date1904=bool(insp.get("date1904")),
            cleaning=parsed.get("cleaning") or {},
            selected_columns=[int(c["index"]) for c in parsed["columns"]],
        )
        ev = external_preview.evaluate_preview(rows, spec)
        ev_rows = ev.get("rows") or []
        if hrow >= len(ev_rows):
            raise ValueError(f"配方 header_row={hrow} 超出工作表预览范围（共 {len(rows)} 行）")
        return [str(c.get("cleaned") or "") for c in (ev_rows[hrow].get("cells") or [])]

    def _validated_recipe_target(
        self, parsed: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """校验粘贴配方与当前文件/工作表的映射；返回 (recipe, inspect)，不修改状态。"""
        insp = self._inspect
        file_kind = str(insp.get("file_kind") or "")
        if str(parsed.get("file_kind") or "") != file_kind:
            raise ValueError(
                f"配方 file_kind={parsed.get('file_kind')!r} 与当前文件类型 {file_kind!r} 不一致"
            )
        target = dict(parsed)
        if file_kind == "xlsx":
            sheets = [str(s.get("name") or "") for s in (insp.get("sheets") or [])]
            req = parsed.get("sheet_name")
            sheet_name = str(req) if req else (self._current_sheet_name() or "")
            if not sheet_name or sheet_name not in sheets:
                avail = "、".join(sheets) or "（无）"
                raise ValueError(f"配方指定的工作表不存在：{req!r}（可用工作表：{avail}）")
            # 必须按配方指定的工作表重新读取，不能沿用当前预览的缓存。
            insp = core.inspect_external_table(self._file_path, sheet_name, MAX_PREVIEW_ROWS)
            if str(insp.get("selected_sheet") or "") != sheet_name:
                raise ValueError(f"无法读取配方指定的工作表：{sheet_name!r}")
            target["sheet_name"] = sheet_name
        label = str(target.get("sheet_name") or Path(self._file_path).name)
        rows = list(insp.get("preview_rows") or [])[:MAX_PREVIEW_ROWS]
        hrow = int(parsed["header_row"])
        if hrow < 0 or hrow >= len(rows):
            raise ValueError(
                f"配方 header_row={hrow} 超出工作表「{label}」的预览行范围（共 {len(rows)} 行）"
            )
        width = max((len(r) for r in rows), default=0)
        tc = parsed["time_config"]
        needed = [int(tc["col_index"])]
        if tc.get("date_col_index") is not None:
            needed.append(int(tc["date_col_index"]))
        needed += [int(c["index"]) for c in parsed["columns"]]
        bad = sorted({i for i in needed if i < 0 or i >= width})
        if bad:
            raise ValueError(
                f"配方列索引超出工作表「{label}」的列范围（该表共 {width} 列）：{bad}"
            )
        actual_headers = self._recipe_cleaned_headers(insp, parsed)
        expected_headers = parsed.get("header_columns")
        if expected_headers:
            exp = [str(x) for x in expected_headers]
            mismatched = [
                i
                for i in range(max(len(exp), len(actual_headers)))
                if (exp[i][:256] if i < len(exp) else None)
                != (actual_headers[i][:256] if i < len(actual_headers) else None)
            ]
            if mismatched:
                i = mismatched[0]
                exp_v = exp[i] if i < len(exp) else "（缺）"
                act_v = actual_headers[i] if i < len(actual_headers) else "（缺）"
                raise ValueError(
                    f"配方表头与工作表「{label}」第 {hrow + 1} 行不一致"
                    f"（列 {i}：配方 {exp_v!r}，实际 {act_v!r}，共 {len(mismatched)} 列不匹配）"
                )
        actual_fp = external_preview.header_fingerprint(file_kind, actual_headers)
        if str(parsed.get("header_fingerprint") or "") != actual_fp:
            raise ValueError(
                f"配方表头指纹与工作表「{label}」第 {hrow + 1} 行的实际表头不一致："
                "配方可能来自其他工作表/文件，或表头行已变化"
            )
        return target, insp

    def _apply_parsed_recipe(self, parsed: dict[str, Any]) -> None:
        """把通过校验的配方应用到预览（事务式：校验失败不改任何状态）。"""
        target, insp = self._validated_recipe_target(parsed)
        self._inspect = insp
        self._recipe = target
        self._header_row = int(target["header_row"])
        self._data_start_row = int(target.get("data_start_row", self._header_row + 1))
        self._selected_cols = {
            int(c["index"]): (str(c["name"]), str(c.get("unit") or ""))
            for c in target["columns"]
        }
        sheet_name = target.get("sheet_name")
        if sheet_name:
            idx = self.combo_sheet.findData(sheet_name)
            if idx >= 0 and idx != self.combo_sheet.currentIndex():
                self.combo_sheet.blockSignals(True)
                self.combo_sheet.setCurrentIndex(idx)
                self.combo_sheet.blockSignals(False)
        self._apply_recipe_to_controls()
        self._rebuild_column_controls()
        self._refresh_preview_table()

    def _apply_recipe_to_controls(self) -> None:
        """把（外来的）配方同步回所有可见控件；不触发级联刷新。"""
        cleaning = self._recipe.get("cleaning") or {}
        for cb, key in (
            (self.chk_backticks, "strip_backticks"),
            (self.chk_quotes, "strip_quotes"),
            (self.chk_ws, "strip_whitespace"),
            (self.chk_skip_empty, "skip_empty_rows"),
            (self.chk_time_suffix, "strip_time_suffix"),
        ):
            cb.blockSignals(True)
            cb.setChecked(bool(cleaning.get(key, True)))
            cb.blockSignals(False)
        combo_id, custom_text = external_preview.split_time_format(
            str((self._recipe.get("time_config") or {}).get("format") or "auto")
        )
        self.combo_time_fmt.blockSignals(True)
        idx = self.combo_time_fmt.findData(combo_id)
        if idx >= 0:
            self.combo_time_fmt.setCurrentIndex(idx)
        self.combo_time_fmt.blockSignals(False)
        self.edit_custom_fmt.blockSignals(True)
        self.edit_custom_fmt.setText(custom_text)
        self.edit_custom_fmt.blockSignals(False)
        self._sync_time_format_enabled()
        self.spin_header.blockSignals(True)
        self.spin_header.setValue(int(self._recipe["header_row"]))
        self.spin_header.blockSignals(False)
        self._header_row = int(self._recipe["header_row"])

    def _on_save_recipe(self) -> None:
        try:
            rcp = self.build_recipe()
            external_recipes.save_recipe(rcp)
            self.lbl_stats.setText(f"✓ 设备配方「{rcp['name']}」已保存，下次同结构文件将自动命中")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存配方失败", str(exc))


__all__ = ["ExternalImportDialog", "MAX_PREVIEW_ROWS"]
