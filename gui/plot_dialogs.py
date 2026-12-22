#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预览样式与配置弹窗（``gui/plot_dialogs.py``）。

包含曲线取色弹窗、平行参考线编辑弹窗与信号显示设置弹窗。
所有弹窗只接收纯值参数，通过 ``QDialog.Accepted`` 与只读结果方法向调用方返回数据，不持有主窗口或会话私有状态。
"""

from __future__ import annotations

import math
import os
import time

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import palettes as color_palettes  # type: ignore
    import theme_tokens  # type: ignore
    from plot_format import (  # type: ignore
        COMMON_UNIT_SUGGESTIONS,
        REF_PEN_STYLES,
        ReferenceLine,
        _color_dot_icon,
        _fmt_num,
        series_color,
    )
except ImportError:
    from gui import palettes as color_palettes  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_format import (  # type: ignore
        COMMON_UNIT_SUGGESTIONS,
        REF_PEN_STYLES,
        ReferenceLine,
        _color_dot_icon,
        _fmt_num,
        series_color,
    )


class _ColorTileButton(QToolButton):
    """支持单击选中与双击确认的颜色色块按钮。"""

    double_clicked = Signal(str)

    def __init__(self, hex_color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hex = str(hex_color)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self._hex)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CurveColorPickerDialog(QDialog):
    """双标签页曲线取色对话框：
    * 第 1 页「配色方案」：列出当前选中配色方案的全部颜色（亦可切换浏览 21 套方案），单击预览、双击立选；
    * 第 2 页「自定义颜色」：内嵌完整自定义调色板（色轮 / HSV / RGB / HTML 十六进制），与既有体验一致。
    """

    def __init__(
        self,
        current_color: QColor | str,
        *,
        palette_id: str | None = None,
        title: str = "选择曲线颜色",
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("curveColorPickerDialog")
        self.setWindowTitle(title)
        self.resize(520, 470)
        self.setMinimumSize(460, 420)

        col = QColor(current_color) if isinstance(current_color, str) else QColor(current_color)
        if not col.isValid():
            col = QColor(series_color(0, palette_id))
        self._color: QColor = col
        self._palette_id: str = color_palettes.get_palette(palette_id).id
        self._guard: bool = False
        self._swatch_buttons: list[tuple[str, _ColorTileButton]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # ---- 顶部当前选中颜色预览条 ----
        preview_row = QHBoxLayout()
        preview_row.setSpacing(10)
        self._preview_swatch = QLabel(self)
        self._preview_swatch.setFixedSize(28, 22)
        preview_row.addWidget(self._preview_swatch, 0)

        self._preview_hex = QLabel("", self)
        self._preview_hex.setStyleSheet("font-family: monospace; font-weight: 600;")
        preview_row.addWidget(self._preview_hex, 0)

        self._preview_desc = QLabel("", self)
        self._preview_desc.setObjectName("hintLabel")
        preview_row.addWidget(self._preview_desc, 1)
        root.addLayout(preview_row)

        # ---- 双标签页 ----
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("colorPickerTabs")

        # Tab 1：配色方案色板
        tab_pal = QWidget(self.tabs)
        tp_lay = QVBoxLayout(tab_pal)
        tp_lay.setContentsMargins(10, 10, 10, 10)
        tp_lay.setSpacing(10)

        pal_hdr = QHBoxLayout()
        pal_hdr.setSpacing(8)
        lbl_pal = QLabel("配色方案：", tab_pal)
        lbl_pal.setObjectName("styleFieldLabel")
        pal_hdr.addWidget(lbl_pal, 0)

        self.combo_palette = QComboBox(tab_pal)
        self.combo_palette.setObjectName("styleTimeCombo")
        self.combo_palette.setIconSize(QSize(56, 12))
        self._populate_palettes()
        self.combo_palette.currentIndexChanged.connect(self._on_palette_combo_changed)
        pal_hdr.addWidget(self.combo_palette, 1)
        tp_lay.addLayout(pal_hdr)

        self._lbl_pal_info = QLabel("", tab_pal)
        self._lbl_pal_info.setObjectName("hintLabel")
        self._lbl_pal_info.setWordWrap(True)
        tp_lay.addWidget(self._lbl_pal_info)

        self._swatch_scroll = QScrollArea(tab_pal)
        self._swatch_scroll.setWidgetResizable(True)
        self._swatch_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._swatch_host = QWidget(self._swatch_scroll)
        self._swatch_grid = QGridLayout(self._swatch_host)
        self._swatch_grid.setContentsMargins(2, 2, 2, 2)
        self._swatch_grid.setSpacing(8)
        self._swatch_scroll.setWidget(self._swatch_host)
        tp_lay.addWidget(self._swatch_scroll, 1)

        hint_pal = QLabel("提示：单击选中颜色，双击色块直接确认；可切换上方下拉浏览全部 21 套方案。", tab_pal)
        hint_pal.setObjectName("hintLabel")
        hint_pal.setWordWrap(True)
        tp_lay.addWidget(hint_pal)
        self.tabs.addTab(tab_pal, "配色方案")

        # Tab 2：自定义颜色（内嵌完整 QColorDialog）
        tab_custom = QWidget(self.tabs)
        tc_lay = QVBoxLayout(tab_custom)
        tc_lay.setContentsMargins(4, 6, 4, 4)
        tc_lay.setSpacing(0)
        self.custom_dialog = QColorDialog(self._color, tab_custom)
        self.custom_dialog.setWindowFlags(Qt.WindowType.Widget)
        self.custom_dialog.setOptions(
            QColorDialog.ColorDialogOption.NoButtons
            | QColorDialog.ColorDialogOption.DontUseNativeDialog
        )
        self.custom_dialog.currentColorChanged.connect(self._on_custom_color_changed)
        tc_lay.addWidget(self.custom_dialog, 1)
        self.tabs.addTab(tab_custom, "自定义颜色")

        self.tabs.setCurrentIndex(1 if initial_tab == 1 else 0)
        root.addWidget(self.tabs, 1)

        # ---- 底部确认 / 取消 ----
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("ghostButton")
        self.btn_cancel.setFixedHeight(30)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setFixedHeight(30)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        footer.addWidget(self.btn_cancel)
        footer.addWidget(self.btn_ok)
        root.addLayout(footer)

        self._rebuild_palette_swatches()
        self._sync_preview()

    def _populate_palettes(self) -> None:
        self._guard = True
        try:
            self.combo_palette.clear()
            mode = theme_tokens.get_mode()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=56, height=12)
                label = f"{spec.category} · {spec.name}（{len(spec.colors)}色）"
                self.combo_palette.addItem(icon, label, spec.id)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def _on_palette_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if pid:
            self._palette_id = color_palettes.get_palette(pid).id
            self._rebuild_palette_swatches()

    def _rebuild_palette_swatches(self) -> None:
        while self._swatch_grid.count() > 0:
            item = self._swatch_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._swatch_buttons.clear()

        spec = color_palettes.get_palette(self._palette_id)
        mode = theme_tokens.get_mode()
        colors = color_palettes.palette_colors(spec.id, mode)
        self._lbl_pal_info.setText(
            f"{spec.name} · 共 {len(colors)} 色"
            + (f" — {spec.description}" if spec.description else "")
        )

        cols = 8
        for idx, hex_col in enumerate(colors):
            btn = _ColorTileButton(hex_col, self._swatch_host)
            btn.setFixedSize(44, 34)
            btn.setToolTip(f"#{idx + 1} · {hex_col.upper()}（单击选中，双击确认）")
            btn.clicked.connect(lambda _c=False, h=hex_col: self._select_palette_color(h))
            btn.double_clicked.connect(self._accept_palette_color)
            self._swatch_grid.addWidget(btn, idx // cols, idx % cols)
            self._swatch_buttons.append((hex_col.upper(), btn))
        self._swatch_grid.setRowStretch((len(colors) + cols - 1) // cols + 1, 1)
        self._refresh_swatch_borders()

    def _refresh_swatch_borders(self) -> None:
        cur_hex = self._color.name().upper()
        pal = theme_tokens.current()
        for hex_col, btn in self._swatch_buttons:
            active = hex_col == cur_hex
            border = f"2.5px solid {pal.text_primary}" if active else f"1px solid {pal.border}"
            btn.setStyleSheet(
                f"QToolButton {{ background-color: {hex_col}; border: {border}; border-radius: 6px; }}"
                f"QToolButton:hover {{ border: 2px solid {pal.accent}; }}"
            )

    def _select_palette_color(self, hex_col: str) -> None:
        c = QColor(hex_col)
        if not c.isValid():
            return
        self._color = c
        self._guard = True
        try:
            self.custom_dialog.setCurrentColor(c)
        finally:
            self._guard = False
        self._refresh_swatch_borders()
        self._sync_preview(source="来自当前配色方案")

    def _accept_palette_color(self, hex_col: str) -> None:
        self._select_palette_color(hex_col)
        self.accept()

    def _on_custom_color_changed(self, color: QColor) -> None:
        if self._guard or not color.isValid():
            return
        self._color = QColor(color)
        self._refresh_swatch_borders()
        self._sync_preview(source="自定义颜色")

    def _sync_preview(self, *, source: str = "") -> None:
        hex_txt = self._color.name().upper()
        pal = theme_tokens.current()
        self._preview_swatch.setStyleSheet(
            f"background-color: {hex_txt}; border: 1px solid {pal.border}; border-radius: 4px;"
        )
        self._preview_hex.setText(hex_txt)
        if source:
            self._preview_desc.setText(source)
        else:
            spec = color_palettes.get_palette(self._palette_id)
            in_pal = any(h == hex_txt for h, _ in self._swatch_buttons)
            self._preview_desc.setText(f"当前配色方案：{spec.name}" if in_pal else "当前颜色")

    def selected_color(self) -> QColor:
        return QColor(self._color)

    @classmethod
    def pick_color(
        cls,
        current_color: QColor | str,
        *,
        palette_id: str | None = None,
        title: str = "选择曲线颜色",
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> QColor | None:
        dlg = cls(
            current_color,
            palette_id=palette_id,
            title=title,
            initial_tab=initial_tab,
            parent=parent,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            col = dlg.selected_color()
            return col if col.isValid() else None
        return None


class ReferenceLineDialog(QDialog):
    """添加 / 编辑平行判定参考线对话框（目标信号、Y 数值、标签、颜色、线型、粗细）。"""

    def __init__(self, series_items: list[dict], *,
                 existing: ReferenceLine | None = None,
                 default_target: str | None = None,
                 default_value: float | None = None,
                 allow_x_axis: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("refLineDialog")
        self.setWindowTitle("编辑平行参考线" if existing is not None else "添加平行参考线")
        self.setMinimumWidth(340)
        self._existing = existing
        self._color: str = existing.color if existing is not None else theme_tokens.current().error
        self._pen_style: str = existing.pen_style if existing is not None else "dash"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # 目标信号/曲线窗口
        lbl_t = QLabel("所属曲线 / 窗口", self)
        lbl_t.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_t)
        self.combo_target = QComboBox(self)
        self.combo_target.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo_target.setMinimumContentsLength(10)
        self.combo_target.setIconSize(QSize(10, 10))
        target_sel = existing.target_key if existing is not None else (default_target or "")
        sel_idx = 0
        for idx, item in enumerate(series_items):
            key = str(item.get("key") or "")
            name = str(item.get("name") or key)
            unit = str(item.get("unit") or "").strip()
            lbl = f"{name} [{unit}]" if unit else name
            col = str(item.get("color") or theme_tokens.current().accent)
            self.combo_target.addItem(_color_dot_icon(col, 10), lbl, key)
            if target_sel and key == target_sel:
                sel_idx = idx
        self.combo_target.addItem("全部窗口（全局）", "")
        if existing is not None and not target_sel:
            sel_idx = self.combo_target.count() - 1
        self.combo_target.setCurrentIndex(sel_idx)
        lay.addWidget(self.combo_target)

        # 方向（仅 X-Y 模式时可选垂直 X 轴）
        self.combo_axis = QComboBox(self)
        self.combo_axis.addItem("水平平行线（Y 阈值）", "y")
        self.combo_axis.addItem("垂直平行线（X 阈值）", "x")
        if existing is not None and existing.axis == "x":
            self.combo_axis.setCurrentIndex(1)
        if allow_x_axis:
            lbl_ax = QLabel("方向", self)
            lbl_ax.setObjectName("styleFieldLabel")
            lay.addWidget(lbl_ax)
            lay.addWidget(self.combo_axis)
        else:
            self.combo_axis.setVisible(False)

        # 数值 + 标签
        val_grid = QGridLayout()
        val_grid.setContentsMargins(0, 0, 0, 0)
        val_grid.setHorizontalSpacing(8)
        val_grid.setVerticalSpacing(4)
        val_grid.addWidget(QLabel("判定数值", self), 0, 0)
        val_grid.addWidget(QLabel("标注文字（可选）", self), 0, 1)
        self.edit_value = QLineEdit(self)
        val_check = QDoubleValidator(self.edit_value)
        val_check.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_value.setValidator(val_check)
        init_val = existing.value if existing is not None else default_value
        self.edit_value.setText(_fmt_num(init_val, 6) if (init_val is not None and math.isfinite(init_val)) else "0")
        self.edit_label = QLineEdit(self)
        self.edit_label.setPlaceholderText("如：过温上限")
        self.edit_label.setText(existing.label if existing is not None else "")
        val_grid.addWidget(self.edit_value, 1, 0)
        val_grid.addWidget(self.edit_label, 1, 1)
        val_grid.setColumnStretch(0, 1)
        val_grid.setColumnStretch(1, 1)
        lay.addLayout(val_grid)

        # 颜色选择（2×6 规整色板 + 自定义）
        col_hdr = QHBoxLayout()
        col_hdr.setContentsMargins(0, 0, 0, 0)
        col_hdr.addWidget(QLabel("参考线颜色", self))
        col_hdr.addStretch(1)
        self._btn_custom = QToolButton(self)
        self._btn_custom.setObjectName("styleCustomColorBtn")
        self._btn_custom.setText("自定义…")
        self._btn_custom.setFixedHeight(22)
        self._btn_custom.clicked.connect(self._pick_custom_color)
        col_hdr.addWidget(self._btn_custom)
        lay.addLayout(col_hdr)

        sw_wrap = QWidget(self)
        sw_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sw_grid = QGridLayout(sw_wrap)
        sw_grid.setContentsMargins(2, 4, 2, 4)
        sw_grid.setHorizontalSpacing(7)
        sw_grid.setVerticalSpacing(7)
        self._swatches: list[tuple[QToolButton, str]] = []
        pal_cols = theme_tokens.current().series_palette
        for idx, hex_col in enumerate(pal_cols):
            b = QToolButton(sw_wrap)
            b.setObjectName("styleColorSwatch")
            b.setFixedSize(24, 24)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, c=hex_col: self._set_color(c))
            r_i, c_i = idx // 6, idx % 6
            sw_grid.addWidget(b, r_i, c_i)
            sw_grid.setRowMinimumHeight(r_i, 26)
            self._swatches.append((b, hex_col))
        sw_grid.setColumnStretch(6, 1)
        lay.addWidget(sw_wrap)
        self._refresh_swatches()

        # 线型分段
        lay.addWidget(QLabel("线型", self))
        seg = QFrame(self)
        seg.setObjectName("styleSegGroup")
        s_row = QHBoxLayout(seg)
        s_row.setContentsMargins(2, 2, 2, 2)
        s_row.setSpacing(2)
        self._pen_btns: dict[str, QToolButton] = {}
        for lbl, val in REF_PEN_STYLES:
            b = QToolButton(seg)
            b.setObjectName("styleSegBtn")
            b.setText(lbl)
            b.setCheckable(True)
            b.setChecked(val == self._pen_style)
            b.setFixedHeight(26)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _c=False, v=val: self._set_pen_style(v))
            s_row.addWidget(b, 1)
            self._pen_btns[val] = b
        lay.addWidget(seg)

        # 线宽滑条
        w_hdr = QHBoxLayout()
        w_hdr.setContentsMargins(0, 0, 0, 0)
        w_hdr.addWidget(QLabel("线宽", self))
        w_hdr.addStretch(1)
        init_w = float(existing.width) if existing is not None else 1.6
        self._lbl_w = QLabel(f"{init_w:.1f} px", self)
        w_hdr.addWidget(self._lbl_w)
        lay.addLayout(w_hdr)
        self.slider_w = QSlider(Qt.Orientation.Horizontal, self)
        self.slider_w.setRange(8, 40)
        self.slider_w.setValue(int(round(init_w * 10)))
        self.slider_w.valueChanged.connect(lambda v: self._lbl_w.setText(f"{v / 10.0:.1f} px"))
        lay.addWidget(self.slider_w)

        # 确定 / 取消
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("保存" if existing is not None else "添加", self)
        btn_ok.setObjectName("primaryButton")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _set_color(self, hex_col: str) -> None:
        self._color = str(hex_col)
        self._refresh_swatches()

    def _pick_custom_color(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._color), self, "选择参考线颜色")
        if chosen.isValid():
            self._set_color(chosen.name())

    def _refresh_swatches(self) -> None:
        pal = theme_tokens.current()
        ring = "rgba(0, 0, 0, 0.16)" if pal.mode == theme_tokens.LIGHT_MODE else "rgba(255, 255, 255, 0.22)"
        sel_ring = pal.text_primary
        cur = self._color.strip().lower()
        for b, hex_col in self._swatches:
            is_sel = hex_col.lower() == cur
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            b.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )

    def _set_pen_style(self, val: str) -> None:
        self._pen_style = val
        for k, b in self._pen_btns.items():
            b.setChecked(k == val)

    def _on_accept(self) -> None:
        try:
            v = float(self.edit_value.text().strip())
        except ValueError:
            self.edit_value.setFocus()
            return
        if not math.isfinite(v):
            self.edit_value.setFocus()
            return
        self.accept()

    def result_line(self) -> ReferenceLine:
        rid = self._existing.id if self._existing is not None else f"ref_{int(time.time() * 1000)}_{os.getpid() % 1000}"
        return ReferenceLine(
            id=rid,
            target_key=str(self.combo_target.currentData() or ""),
            value=float(self.edit_value.text().strip()),
            label=self.edit_label.text().strip(),
            color=self._color,
            pen_style=self._pen_style,
            width=round(self.slider_w.value() / 10.0, 1),
            visible=self._existing.visible if self._existing is not None else True,
            axis=str(self.combo_axis.currentData() or "y"),
        )


class SignalDisplayDialog(QDialog):
    """按信号自定义显示单位与小数位数（参考 CANalyzer 显示设置，不做数值换算）。"""

    def __init__(
        self,
        *,
        signal_name: str,
        original_unit: str = "",
        current_unit_override: str | None = None,
        current_decimals: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"显示设置 · {signal_name}")
        self.setMinimumWidth(340)
        self._original_unit = str(original_unit or "").strip()
        self._use_original_unit = (current_unit_override is None)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl_sig = QLabel(f"信号：{signal_name}", self)
        lbl_sig.setStyleSheet("font-weight: 600;")
        lay.addWidget(lbl_sig)

        orig_text = self._original_unit or "无（DBC 未定义）"
        lbl_orig = QLabel(f"DBC 原始单位：{orig_text}", self)
        lbl_orig.setObjectName("hintLabel")
        lay.addWidget(lbl_orig)

        # 显示单位行
        u_row = QHBoxLayout()
        u_row.setSpacing(6)
        u_row.addWidget(QLabel("显示单位：", self), 0)
        self.combo_unit = QComboBox(self)
        self.combo_unit.setEditable(True)
        for u in COMMON_UNIT_SUGGESTIONS:
            self.combo_unit.addItem(u)
        initial_unit = self._original_unit if current_unit_override is None else str(current_unit_override)
        self.combo_unit.setEditText(initial_unit)
        self.combo_unit.editTextChanged.connect(self._on_unit_edited)
        u_row.addWidget(self.combo_unit, 1)

        self.btn_reset_unit = QPushButton("恢复原单位", self)
        self.btn_reset_unit.setObjectName("ghostButton")
        self.btn_reset_unit.clicked.connect(self._reset_unit)
        u_row.addWidget(self.btn_reset_unit, 0)
        lay.addLayout(u_row)

        # 小数位数行
        d_row = QHBoxLayout()
        d_row.setSpacing(6)
        d_row.addWidget(QLabel("小数位数：", self), 0)
        self.combo_decimals = QComboBox(self)
        self.combo_decimals.addItem("自动（按量程自适应）", None)
        for d in range(0, 7):
            self.combo_decimals.addItem(f"{d} 位小数", d)
        if isinstance(current_decimals, int) and 0 <= current_decimals <= 6:
            self.combo_decimals.setCurrentIndex(current_decimals + 1)
        else:
            self.combo_decimals.setCurrentIndex(0)
        d_row.addWidget(self.combo_decimals, 1)
        lay.addLayout(d_row)

        hint = QLabel("注：自定义单位仅影响图例、坐标轴、同单位分组、游标与窗口 CSV 导出的显示，不改变原始采样数值。", self)
        hint.setWordWrap(True)
        hint.setObjectName("hintLabel")
        lay.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("确定", self)
        btn_ok.setDefault(True)
        btn_ok.setObjectName("primaryButton")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _on_unit_edited(self, _text: str) -> None:
        self._use_original_unit = False

    def _reset_unit(self) -> None:
        self.combo_unit.blockSignals(True)
        try:
            self.combo_unit.setEditText(self._original_unit)
        finally:
            self.combo_unit.blockSignals(False)
        self._use_original_unit = True

    def result_overrides(self) -> tuple[str | None, int | None]:
        """返回 ``(unit_override, decimals_override)``；``unit_override=None`` 表示恢复 DBC 原单位。"""
        text = self.combo_unit.currentText().strip()
        if self._use_original_unit or text == self._original_unit:
            unit_ov: str | None = None
        else:
            unit_ov = text
        dec = self.combo_decimals.currentData()
        dec_ov = int(dec) if isinstance(dec, int) and 0 <= dec <= 6 else None
        return unit_ov, dec_ov
