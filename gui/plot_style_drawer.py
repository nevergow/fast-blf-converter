#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图表与曲线样式设置面板及弹出浮层（``gui/plot_style_drawer.py``）。

包含 :class:`ChartStyleDrawer` 与 :class:`CurveStylePopover`。
完全通过 Qt Signal 发出用户样式变更意图，不直接访问画布、会话或主窗口内部状态。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import palettes as color_palettes  # type: ignore
    import platform_polish  # type: ignore
    import theme_tokens  # type: ignore
    from plot_dialogs import CurveColorPickerDialog  # type: ignore
    from plot_format import (  # type: ignore
        TIME_FORMAT_CHOICES,
        _color_dot_icon,
        _finite,
        _fmt_num,
        _remap_theme_color,
        series_color,
    )
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import palettes as color_palettes  # type: ignore
    from gui import platform_polish  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_dialogs import CurveColorPickerDialog  # type: ignore
    from gui.plot_format import (  # type: ignore
        TIME_FORMAT_CHOICES,
        _color_dot_icon,
        _finite,
        _fmt_num,
        _remap_theme_color,
        series_color,
    )


class ChartStyleDrawer(QWidget):
    """右侧曲线与图表格式设置面板（目标曲线 / 配色 / 线型 / 线宽 / Y 轴 / 时间轴）。"""

    color_changed = Signal(str, str)
    line_style_changed = Signal(str, str)
    pen_style_changed = Signal(str, str)
    line_width_changed = Signal(str, float)
    palette_changed = Signal(str, bool)
    mean_toggled = Signal(bool)
    y_range_changed = Signal(str, object, object)
    outlier_filter_changed = Signal(str, object)
    time_format_changed = Signal(str)
    minimap_toggled = Signal(bool)
    target_changed = Signal(str)

    def __init__(self, *, time_choices: list[tuple[str, str]] | None = None,
                 include_global: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chartStyleDrawer")
        self._series_items: list[dict] = []
        self._series_by_key: dict[str, dict] = {}
        self._selected_key: str | None = None
        self._time_choices = list(time_choices or TIME_FORMAT_CHOICES)
        self._include_global = bool(include_global)
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._pending_palette_id: str | None = None
        self._recent_colors: list[str] = []
        self._guard = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setObjectName("chartStyleScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll = scroll
        outer.addWidget(scroll, 1)

        body = QWidget(scroll)
        body.setObjectName("chartStyleBody")
        body.setMinimumWidth(0)
        self._body = body
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 10, 12, 14)
        lay.setSpacing(9)

        # ---- Section 0: 配色方案（多风格学术/统计/多信号色板） ----
        pal_hdr = QHBoxLayout()
        pal_hdr.setContentsMargins(0, 0, 0, 0)
        pal_hdr.setSpacing(6)
        sec_pal = QLabel("配色方案", body)
        sec_pal.setObjectName("drawerSectionTitle")
        pal_hdr.addWidget(sec_pal, 0)
        pal_hdr.addStretch(1)
        self._btn_recolor_all = QToolButton(body)
        self._btn_recolor_all.setObjectName("styleCustomColorBtn")
        self._btn_recolor_all.setText("重绘全部")
        self._btn_recolor_all.setFixedHeight(21)
        self._btn_recolor_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_recolor_all.setToolTip("使用当前配色方案重新着色所有已有曲线（信号多时自动组合虚线/点划线）")
        self._btn_recolor_all.clicked.connect(self._on_recolor_all_clicked)
        pal_hdr.addWidget(self._btn_recolor_all, 0)
        lay.addLayout(pal_hdr)

        self.combo_palette = QComboBox(body)
        self.combo_palette.setObjectName("styleTargetCombo")
        self.combo_palette.setIconSize(QSize(56, 12))
        self.combo_palette.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_palette.setMinimumContentsLength(8)
        self.combo_palette.setMinimumWidth(0)
        self.combo_palette.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_palette_choices()
        self.combo_palette.currentIndexChanged.connect(self._on_palette_combo_changed)
        lay.addWidget(self.combo_palette)

        # 切换配色后的轻量内联选择条：「重绘全部信号」 / 「仅用于新加入」
        self._palette_apply_bar = QFrame(body)
        self._palette_apply_bar.setObjectName("paletteApplyBar")
        pa_lay = QHBoxLayout(self._palette_apply_bar)
        pa_lay.setContentsMargins(6, 4, 6, 4)
        pa_lay.setSpacing(4)
        self._lbl_pal_apply = QLabel("应用到：", self._palette_apply_bar)
        self._lbl_pal_apply.setObjectName("styleFieldLabel")
        pa_lay.addWidget(self._lbl_pal_apply, 0)
        self._btn_pal_apply_all = QToolButton(self._palette_apply_bar)
        self._btn_pal_apply_all.setObjectName("styleCustomColorBtn")
        self._btn_pal_apply_all.setText("全部信号")
        self._btn_pal_apply_all.setFixedHeight(22)
        self._btn_pal_apply_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pal_apply_all.clicked.connect(lambda: self._commit_pending_palette(True))
        pa_lay.addWidget(self._btn_pal_apply_all, 1)
        self._btn_pal_apply_new = QToolButton(self._palette_apply_bar)
        self._btn_pal_apply_new.setObjectName("styleCustomColorBtn")
        self._btn_pal_apply_new.setText("仅新信号")
        self._btn_pal_apply_new.setFixedHeight(22)
        self._btn_pal_apply_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pal_apply_new.clicked.connect(lambda: self._commit_pending_palette(False))
        pa_lay.addWidget(self._btn_pal_apply_new, 1)
        self._palette_apply_bar.setVisible(False)
        lay.addWidget(self._palette_apply_bar)

        lay.addWidget(self._make_divider(body))

        # ---- Section 1: 当前选中曲线 ----
        sec1 = QLabel("当前选中曲线", body)
        sec1.setObjectName("drawerSectionTitle")
        lay.addWidget(sec1)

        self.combo_target = QComboBox(body)
        self.combo_target.setObjectName("styleTargetCombo")
        self.combo_target.setIconSize(QSize(10, 10))
        self.combo_target.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_target.setMinimumContentsLength(8)
        self.combo_target.setMinimumWidth(0)
        self.combo_target.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_target.currentIndexChanged.connect(self._on_target_index_changed)
        lay.addWidget(self.combo_target)

        # 颜色色板（动态展示当前配色方案的全部颜色，支持 8~64 色滚动 + 最近使用 + 自定义取色）
        col_hdr = QHBoxLayout()
        col_hdr.setContentsMargins(0, 0, 0, 0)
        col_hdr.setSpacing(6)
        lbl_col = QLabel("曲线颜色", body)
        lbl_col.setObjectName("styleFieldLabel")
        col_hdr.addWidget(lbl_col, 0)
        self._lbl_pal_count = QLabel("", body)
        self._lbl_pal_count.setObjectName("styleOutlierHint")
        col_hdr.addWidget(self._lbl_pal_count, 0)
        col_hdr.addStretch(1)
        self._btn_custom_color = QToolButton(body)
        self._btn_custom_color.setObjectName("styleCustomColorBtn")
        self._btn_custom_color.setText("自定义…")
        self._btn_custom_color.setFixedHeight(22)
        self._btn_custom_color.setToolTip("打开取色器选择自定义曲线颜色")
        self._btn_custom_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_custom_color.clicked.connect(self._on_pick_custom_color)
        col_hdr.addWidget(self._btn_custom_color, 0)
        lay.addLayout(col_hdr)

        self._swatch_scroll = QScrollArea(body)
        self._swatch_scroll.setObjectName("styleSwatchScroll")
        self._swatch_scroll.setWidgetResizable(True)
        self._swatch_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._swatch_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._swatch_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._swatch_wrap = QWidget(self._swatch_scroll)
        self._swatch_wrap.setMinimumWidth(0)
        self._swatch_grid = QGridLayout(self._swatch_wrap)
        self._swatch_grid.setContentsMargins(2, 4, 2, 4)
        self._swatch_grid.setHorizontalSpacing(5)
        self._swatch_grid.setVerticalSpacing(5)
        self._swatch_scroll.setWidget(self._swatch_wrap)
        self._swatch_buttons: list[tuple[QToolButton, str]] = []
        lay.addWidget(self._swatch_scroll)

        # 最近自定义颜色行（默认隐藏，选过自定义颜色后出现）
        self._recent_wrap = QWidget(body)
        rec_v = QVBoxLayout(self._recent_wrap)
        rec_v.setContentsMargins(0, 0, 0, 0)
        rec_v.setSpacing(3)
        lbl_rec = QLabel("最近使用", self._recent_wrap)
        lbl_rec.setObjectName("styleOutlierHint")
        rec_v.addWidget(lbl_rec)
        self._recent_row = QHBoxLayout()
        self._recent_row.setContentsMargins(2, 0, 2, 0)
        self._recent_row.setSpacing(5)
        rec_v.addLayout(self._recent_row)
        self._recent_buttons: list[tuple[QToolButton, str]] = []
        self._recent_wrap.setVisible(False)
        lay.addWidget(self._recent_wrap)

        self._rebuild_swatches()

        # 线型分段按钮：折线 | 阶梯 | 散点
        lbl_ls = QLabel("绘制方式", body)
        lbl_ls.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_ls)

        seg_frame = QFrame(body)
        seg_frame.setObjectName("styleSegGroup")
        seg_row = QHBoxLayout(seg_frame)
        seg_row.setContentsMargins(2, 2, 2, 2)
        seg_row.setSpacing(2)
        self._line_style_btns: dict[str, QToolButton] = {}
        for short_label, value in (("折线", "line"), ("阶梯", "step"), ("散点", "scatter")):
            b = QToolButton(seg_frame)
            b.setObjectName("styleSegBtn")
            b.setText(short_label)
            b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(26)
            b.clicked.connect(lambda _c=False, v=value: self._on_line_style_clicked(v))
            seg_row.addWidget(b, 1)
            self._line_style_btns[value] = b
        lay.addWidget(seg_frame)

        # 线条样式分段按钮：实线 | 虚线 | 点划线 | 点线
        lbl_ps = QLabel("线条样式", body)
        lbl_ps.setObjectName("styleFieldLabel")
        lay.addWidget(lbl_ps)

        pen_frame = QFrame(body)
        pen_frame.setObjectName("styleSegGroup")
        pen_row = QHBoxLayout(pen_frame)
        pen_row.setContentsMargins(2, 2, 2, 2)
        pen_row.setSpacing(2)
        self._pen_style_btns: dict[str, QToolButton] = {}
        for short_label, value in (("实线", "solid"), ("虚线", "dash"), ("点划线", "dashdot"), ("点线", "dot")):
            b = QToolButton(pen_frame)
            b.setObjectName("styleSegBtn")
            b.setText(short_label)
            b.setCheckable(True)
            b.setChecked(value == "solid")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, v=value: self._on_pen_style_clicked(v))
            pen_row.addWidget(b, 1)
            self._pen_style_btns[value] = b
        lay.addWidget(pen_frame)

        # 线宽滑条（1.0 - 3.5 px）
        lw_hdr = QHBoxLayout()
        lw_hdr.setContentsMargins(0, 0, 0, 0)
        lbl_lw = QLabel("线宽", body)
        lbl_lw.setObjectName("styleFieldLabel")
        lw_hdr.addWidget(lbl_lw)
        lw_hdr.addStretch(1)
        self._lbl_lw_val = QLabel("1.5 px", body)
        self._lbl_lw_val.setObjectName("styleMonoVal")
        lw_hdr.addWidget(self._lbl_lw_val)
        lay.addLayout(lw_hdr)

        self.slider_width = QSlider(Qt.Orientation.Horizontal, body)
        self.slider_width.setObjectName("styleWidthSlider")
        self.slider_width.setMinimumWidth(0)
        self.slider_width.setFixedHeight(22)
        self.slider_width.setRange(10, 35)  # 1.0 .. 3.5 px
        self.slider_width.setSingleStep(1)
        self.slider_width.setPageStep(5)
        self.slider_width.setValue(15)
        self.slider_width.valueChanged.connect(self._on_width_slider_changed)
        lay.addWidget(self.slider_width)

        lay.addWidget(self._make_divider(body))

        # ---- Section 2: 该曲线 Y 轴量程 ----
        sec2 = QLabel("曲线 Y 轴范围", body)
        sec2.setObjectName("drawerSectionTitle")
        lay.addWidget(sec2)

        self.chk_y_auto = QCheckBox("自动适配", body)
        self.chk_y_auto.setChecked(True)
        self.chk_y_auto.toggled.connect(self._on_y_auto_toggled)
        lay.addWidget(self.chk_y_auto)

        self._y_manual_wrap = QWidget(body)
        self._y_manual_wrap.setMinimumWidth(0)
        y_grid = QGridLayout(self._y_manual_wrap)
        y_grid.setContentsMargins(0, 2, 0, 0)
        y_grid.setHorizontalSpacing(8)
        y_grid.setVerticalSpacing(4)
        lbl_ymin = QLabel("最小值", self._y_manual_wrap)
        lbl_ymin.setObjectName("styleFieldLabel")
        lbl_ymax = QLabel("最大值", self._y_manual_wrap)
        lbl_ymax.setObjectName("styleFieldLabel")
        self.edit_y_min = QLineEdit(self._y_manual_wrap)
        self.edit_y_min.setObjectName("styleNumInput")
        self.edit_y_min.setMinimumWidth(0)
        self.edit_y_max = QLineEdit(self._y_manual_wrap)
        self.edit_y_max.setObjectName("styleNumInput")
        self.edit_y_max.setMinimumWidth(0)
        for edit in (self.edit_y_min, self.edit_y_max):
            val = QDoubleValidator(edit)
            val.setNotation(QDoubleValidator.Notation.StandardNotation)
            edit.setValidator(val)
            edit.editingFinished.connect(self._apply_manual_y_range)
            edit.returnPressed.connect(self._apply_manual_y_range)
        y_grid.addWidget(lbl_ymin, 0, 0)
        y_grid.addWidget(lbl_ymax, 0, 1)
        y_grid.addWidget(self.edit_y_min, 1, 0)
        y_grid.addWidget(self.edit_y_max, 1, 1)
        y_grid.setColumnStretch(0, 1)
        y_grid.setColumnStretch(1, 1)
        self._y_manual_wrap.setVisible(False)
        lay.addWidget(self._y_manual_wrap)

        lay.addWidget(self._make_divider(body))

        # ---- Section 3: 按信号异常值剔除（可手动调阈值） ----
        sec_out = QLabel("异常值剔除", body)
        sec_out.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_out)

        out_seg = QFrame(body)
        out_seg.setObjectName("styleSegGroup")
        out_row = QHBoxLayout(out_seg)
        out_row.setContentsMargins(2, 2, 2, 2)
        out_row.setSpacing(2)
        self._outlier_mode_btns: dict[str, QToolButton] = {}
        for short_lbl, mode_val, tip in (
            ("关闭", "off", "不过滤，保留全部原始采样"),
            ("区间", "range", "设定有效数值上下限，剔除超界错误码/失效值"),
            ("尖峰", "spike", "按 5 点局部中值偏离 Δy 剔除单/双帧突变毛刺（保留真实阶跃）"),
            ("离群", "mad", "按鲁棒中位数 ± k×MAD 自动剔除统计离群点"),
        ):
            b = QToolButton(out_seg)
            b.setObjectName("styleSegBtn")
            b.setText(short_lbl)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setChecked(mode_val == "off")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, m=mode_val: self._on_outlier_mode_clicked(m))
            out_row.addWidget(b, 1)
            self._outlier_mode_btns[mode_val] = b
        lay.addWidget(out_seg)

        # (a) 有效区间上下限
        self._out_range_wrap = QWidget(body)
        self._out_range_wrap.setMinimumWidth(0)
        or_grid = QGridLayout(self._out_range_wrap)
        or_grid.setContentsMargins(0, 2, 0, 0)
        or_grid.setHorizontalSpacing(6)
        or_grid.setVerticalSpacing(4)
        lbl_omin = QLabel("下限 (≥)", self._out_range_wrap)
        lbl_omin.setObjectName("styleFieldLabel")
        lbl_omax = QLabel("上限 (≤)", self._out_range_wrap)
        lbl_omax.setObjectName("styleFieldLabel")
        self.edit_out_min = QLineEdit(self._out_range_wrap)
        self.edit_out_min.setObjectName("styleNumInput")
        self.edit_out_min.setPlaceholderText("不限")
        self.edit_out_min.setMinimumWidth(0)
        self.edit_out_max = QLineEdit(self._out_range_wrap)
        self.edit_out_max.setObjectName("styleNumInput")
        self.edit_out_max.setPlaceholderText("不限")
        self.edit_out_max.setMinimumWidth(0)
        for edit in (self.edit_out_min, self.edit_out_max):
            val = QDoubleValidator(edit)
            val.setNotation(QDoubleValidator.Notation.StandardNotation)
            edit.setValidator(val)
            edit.returnPressed.connect(self._apply_outlier_range)
        self.btn_out_range_apply = QToolButton(self._out_range_wrap)
        self.btn_out_range_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_range_apply.setText("应用")
        self.btn_out_range_apply.setFixedHeight(24)
        self.btn_out_range_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_range_apply.clicked.connect(self._apply_outlier_range)
        or_grid.addWidget(lbl_omin, 0, 0)
        or_grid.addWidget(lbl_omax, 0, 1)
        or_grid.addWidget(self.edit_out_min, 1, 0)
        or_grid.addWidget(self.edit_out_max, 1, 1)
        or_grid.addWidget(self.btn_out_range_apply, 1, 2)
        or_grid.setColumnStretch(0, 1)
        or_grid.setColumnStretch(1, 1)
        self._out_range_wrap.setVisible(False)
        lay.addWidget(self._out_range_wrap)

        # (b) 尖峰突变阈值 Δy
        self._out_spike_wrap = QWidget(body)
        self._out_spike_wrap.setMinimumWidth(0)
        os_lay = QVBoxLayout(self._out_spike_wrap)
        os_lay.setContentsMargins(0, 2, 0, 0)
        os_lay.setSpacing(4)
        os_row = QHBoxLayout()
        os_row.setContentsMargins(0, 0, 0, 0)
        os_row.setSpacing(6)
        lbl_spk = QLabel("跳变阈值 Δy", self._out_spike_wrap)
        lbl_spk.setObjectName("styleFieldLabel")
        self.edit_out_spike = QLineEdit(self._out_spike_wrap)
        self.edit_out_spike.setObjectName("styleNumInput")
        self.edit_out_spike.setPlaceholderText("例如 20")
        self.edit_out_spike.setMinimumWidth(0)
        spk_val = QDoubleValidator(1e-9, 1e18, 6, self.edit_out_spike)
        spk_val.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_out_spike.setValidator(spk_val)
        self.edit_out_spike.returnPressed.connect(self._apply_outlier_spike)
        self.btn_out_spike_apply = QToolButton(self._out_spike_wrap)
        self.btn_out_spike_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_spike_apply.setText("应用")
        self.btn_out_spike_apply.setFixedHeight(24)
        self.btn_out_spike_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_spike_apply.clicked.connect(self._apply_outlier_spike)
        os_row.addWidget(lbl_spk, 0)
        os_row.addWidget(self.edit_out_spike, 1)
        os_row.addWidget(self.btn_out_spike_apply, 0)
        os_lay.addLayout(os_row)
        lbl_spk_hint = QLabel("偏离 5 点局部中值超过 Δy 视为尖峰，保留真实阶跃", self._out_spike_wrap)
        lbl_spk_hint.setObjectName("styleOutlierHint")
        lbl_spk_hint.setWordWrap(True)
        os_lay.addWidget(lbl_spk_hint)
        self._out_spike_wrap.setVisible(False)
        lay.addWidget(self._out_spike_wrap)

        # (c) 统计离群 MAD 倍数 k（滑条 + 手动精确输入）
        self._out_mad_wrap = QWidget(body)
        self._out_mad_wrap.setMinimumWidth(0)
        om_lay = QVBoxLayout(self._out_mad_wrap)
        om_lay.setContentsMargins(0, 2, 0, 0)
        om_lay.setSpacing(4)
        om_hdr = QHBoxLayout()
        om_hdr.setContentsMargins(0, 0, 0, 0)
        om_hdr.setSpacing(6)
        lbl_mad = QLabel("阈值倍数 k", self._out_mad_wrap)
        lbl_mad.setObjectName("styleFieldLabel")
        om_hdr.addWidget(lbl_mad, 0)
        om_hdr.addStretch(1)
        self._lbl_mad_val = QLabel("3.5 × MAD", self._out_mad_wrap)
        self._lbl_mad_val.setObjectName("styleMonoVal")
        om_hdr.addWidget(self._lbl_mad_val, 0)
        om_lay.addLayout(om_hdr)

        self.slider_out_mad = QSlider(Qt.Orientation.Horizontal, self._out_mad_wrap)
        self.slider_out_mad.setObjectName("styleWidthSlider")
        self.slider_out_mad.setMinimumWidth(0)
        self.slider_out_mad.setFixedHeight(22)
        self.slider_out_mad.setRange(5, 150)  # 0.5 .. 15.0
        self.slider_out_mad.setSingleStep(5)
        self.slider_out_mad.setPageStep(10)
        self.slider_out_mad.setValue(35)
        self.slider_out_mad.valueChanged.connect(self._on_mad_slider_changed)
        om_lay.addWidget(self.slider_out_mad)

        om_in = QHBoxLayout()
        om_in.setContentsMargins(0, 0, 0, 0)
        om_in.setSpacing(6)
        self.edit_out_mad = QLineEdit(self._out_mad_wrap)
        self.edit_out_mad.setObjectName("styleNumInput")
        self.edit_out_mad.setText("3.5")
        self.edit_out_mad.setMinimumWidth(0)
        mad_val = QDoubleValidator(0.1, 1000.0, 3, self.edit_out_mad)
        mad_val.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.edit_out_mad.setValidator(mad_val)
        self.edit_out_mad.returnPressed.connect(self._apply_outlier_mad_from_edit)
        self.btn_out_mad_apply = QToolButton(self._out_mad_wrap)
        self.btn_out_mad_apply.setObjectName("styleCustomColorBtn")
        self.btn_out_mad_apply.setText("应用")
        self.btn_out_mad_apply.setFixedHeight(24)
        self.btn_out_mad_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_out_mad_apply.clicked.connect(self._apply_outlier_mad_from_edit)
        om_in.addWidget(self.edit_out_mad, 1)
        om_in.addWidget(self.btn_out_mad_apply, 0)
        om_lay.addLayout(om_in)
        self._out_mad_wrap.setVisible(False)
        lay.addWidget(self._out_mad_wrap)

        self._mad_debounce = QTimer(self)
        self._mad_debounce.setSingleShot(True)
        self._mad_debounce.setInterval(140)
        self._mad_debounce.timeout.connect(self._emit_outlier_mad_slider)

        self._lbl_outlier_status = QLabel("", body)
        self._lbl_outlier_status.setObjectName("styleOutlierStatus")
        self._lbl_outlier_status.setWordWrap(True)
        self._lbl_outlier_status.setVisible(False)
        lay.addWidget(self._lbl_outlier_status)

        # ---- 可选全局控件（已迁移至右侧平级「坐标轴与视图」栏，仅在 include_global=True 时展示） ----
        self._global_wrap = QWidget(body)
        g_lay = QVBoxLayout(self._global_wrap)
        g_lay.setContentsMargins(0, 4, 0, 0)
        g_lay.setSpacing(8)
        g_lay.addWidget(self._make_divider(self._global_wrap))
        sec3 = QLabel("全局显示与时间轴", self._global_wrap)
        sec3.setObjectName("drawerSectionTitle")
        g_lay.addWidget(sec3)

        self.chk_mean = QCheckBox("叠加均值线", self._global_wrap)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(self._on_mean_toggled)
        g_lay.addWidget(self.chk_mean)

        lbl_tf = QLabel("时间口径", self._global_wrap)
        lbl_tf.setObjectName("styleFieldLabel")
        g_lay.addWidget(lbl_tf)

        self.combo_time = QComboBox(self._global_wrap)
        self.combo_time.setObjectName("styleTimeCombo")
        self.combo_time.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_time.setMinimumContentsLength(8)
        self.combo_time.setMinimumWidth(0)
        self.combo_time.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_time_choices()
        self.combo_time.currentIndexChanged.connect(self._on_time_combo_changed)
        g_lay.addWidget(self.combo_time)

        self.chk_minimap = QCheckBox("概览缩略条", self._global_wrap)
        self.chk_minimap.setChecked(False)
        self.chk_minimap.toggled.connect(self._on_minimap_toggled)
        g_lay.addWidget(self.chk_minimap)

        self._global_wrap.setVisible(self._include_global)
        lay.addWidget(self._global_wrap)

        lay.addStretch(1)
        scroll.setWidget(body)
        self.apply_theme()
        self._sync_controls_enabled()

    @staticmethod
    def _make_divider(parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setObjectName("drawerDivider")
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        return line

    def _populate_palette_choices(self) -> None:
        self._guard = True
        try:
            mode = theme_tokens.get_mode()
            self.combo_palette.clear()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                label = f"[{spec.category}] {spec.name}"
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=56, height=12)
                self.combo_palette.addItem(icon, label, spec.id)
                self.combo_palette.setItemData(idx, spec.description or label, Qt.ItemDataRole.ToolTipRole)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def set_palette_id(self, palette_id: str) -> None:
        spec = color_palettes.get_palette(palette_id)
        if spec.id == self._palette_id:
            return
        self._palette_id = spec.id
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self._guard = True
        try:
            for idx in range(self.combo_palette.count()):
                if self.combo_palette.itemData(idx) == spec.id:
                    self.combo_palette.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False
        self._rebuild_swatches()
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")

    def _on_palette_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if not pid:
            return
        spec = color_palettes.get_palette(pid)
        self._palette_id = spec.id
        self._rebuild_swatches()
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")
        if self._series_items:
            self._pending_palette_id = spec.id
            self._lbl_pal_apply.setText(f"{spec.name}：")
            self._palette_apply_bar.setVisible(True)
        else:
            self._pending_palette_id = None
            self._palette_apply_bar.setVisible(False)
            self.palette_changed.emit(spec.id, False)

    def _commit_pending_palette(self, recolor_all: bool) -> None:
        pid = self._pending_palette_id or self._palette_id
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self.palette_changed.emit(pid, bool(recolor_all))

    def _on_recolor_all_clicked(self) -> None:
        self._pending_palette_id = None
        self._palette_apply_bar.setVisible(False)
        self.palette_changed.emit(self._palette_id, True)

    def _rebuild_swatches(self) -> None:
        colors = color_palettes.palette_colors(self._palette_id, theme_tokens.get_mode())
        self._lbl_pal_count.setText(f"（{len(colors)} 色）")
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        if len(colors) == len(self._swatch_buttons):
            for idx, hex_col in enumerate(colors):
                btn, _old = self._swatch_buttons[idx]
                btn.setEnabled(has_target)
                btn.setToolTip(hex_col)
                self._swatch_buttons[idx] = (btn, hex_col)
            return
        while self._swatch_grid.count() > 0:
            it = self._swatch_grid.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._swatch_buttons.clear()
        cols = 8 if len(colors) > 12 else 6
        sw = 20 if cols == 8 else 22
        for idx, hex_col in enumerate(colors):
            btn = QToolButton(self._swatch_wrap)
            btn.setObjectName("styleColorSwatch")
            btn.setFixedSize(sw, sw)
            btn.setAutoRaise(False)
            btn.setEnabled(has_target)
            btn.setToolTip(hex_col)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, i=idx: self._on_swatch_clicked(i))
            row_i, col_i = idx // cols, idx % cols
            self._swatch_grid.addWidget(btn, row_i, col_i)
            self._swatch_grid.setRowMinimumHeight(row_i, sw + 2)
            self._swatch_buttons.append((btn, hex_col))
        self._swatch_grid.setColumnStretch(cols, 1)
        rows = max(1, (len(colors) + cols - 1) // cols)
        natural_h = rows * (sw + 5) + 10
        self._swatch_scroll.setFixedHeight(min(116, natural_h))

    def _add_recent_color(self, hex_col: str) -> None:
        norm = str(hex_col or "").strip().upper()
        if not QColor(norm).isValid():
            return
        self._recent_colors = [norm, *[c for c in self._recent_colors if c != norm]][:8]
        self._rebuild_recent_colors()

    def _rebuild_recent_colors(self) -> None:
        while self._recent_row.count() > 0:
            it = self._recent_row.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._recent_buttons.clear()
        if not self._recent_colors:
            self._recent_wrap.setVisible(False)
            return
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        for hx in self._recent_colors:
            btn = QToolButton(self._recent_wrap)
            btn.setObjectName("styleColorSwatch")
            btn.setFixedSize(20, 20)
            btn.setEnabled(has_target)
            btn.setToolTip(f"最近使用：{hx}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, c=hx: self._on_recent_color_clicked(c))
            self._recent_row.addWidget(btn, 0)
            self._recent_buttons.append((btn, hx))
        self._recent_row.addStretch(1)
        self._recent_wrap.setVisible(True)
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")

    def _on_recent_color_clicked(self, hex_col: str) -> None:
        if self._guard or not self._selected_key:
            return
        self.sync_series_state(self._selected_key, color=hex_col)
        self.color_changed.emit(self._selected_key, hex_col)

    def _populate_time_choices(self) -> None:
        self._guard = True
        try:
            self.combo_time.clear()
            for label, value in self._time_choices:
                self.combo_time.addItem(label, value)
        finally:
            self._guard = False

    def set_time_choices(self, choices: list[tuple[str, str]]) -> None:
        current = self.combo_time.currentData()
        self._time_choices = list(choices or TIME_FORMAT_CHOICES)
        self._populate_time_choices()
        if current:
            self.set_global_state(time_format=str(current))

    def set_series_list(self, series_items: list[dict],
                        selected_key: str | None = None) -> None:
        self._series_items = [dict(item) for item in (series_items or [])]
        self._series_by_key = {str(item["key"]): item for item in self._series_items if item.get("key")}
        if selected_key and selected_key in self._series_by_key:
            self._selected_key = selected_key
        elif self._selected_key not in self._series_by_key:
            self._selected_key = self._series_items[0]["key"] if self._series_items else None
        self._guard = True
        try:
            self.combo_target.clear()
            if not self._series_items:
                self.combo_target.addItem("暂无可见曲线", "")
            else:
                target_idx = 0
                for idx, item in enumerate(self._series_items):
                    key = str(item["key"])
                    name = str(item.get("name") or key)
                    unit = str(item.get("unit") or "").strip()
                    label = f"{name} [{unit}]" if unit else name
                    color = str(item.get("color") or theme_tokens.current().accent)
                    self.combo_target.addItem(_color_dot_icon(color, 10), label, key)
                    if key == self._selected_key:
                        target_idx = idx
                self.combo_target.setCurrentIndex(target_idx)
        finally:
            self._guard = False
        self._sync_controls_enabled()
        self._load_selected_into_controls()

    def select_series(self, key: str | None) -> None:
        if not key or key not in self._series_by_key:
            return
        self._selected_key = key
        self._guard = True
        try:
            for idx in range(self.combo_target.count()):
                if self.combo_target.itemData(idx) == key:
                    self.combo_target.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False
        self._load_selected_into_controls()

    def sync_series_state(self, key: str, *, color: str | None = None,
                          line_style: str | None = None,
                          pen_style: str | None = None,
                          line_width: float | None = None,
                          y_override: tuple[float, float] | None = None,
                          y_auto: tuple[float, float] | None = None,
                          update_override: bool = False,
                          outlier_filter: dict | None = None,
                          update_outlier: bool = False) -> None:
        item = self._series_by_key.get(key)
        if item is None:
            return
        if color is not None:
            item["color"] = color
            for idx in range(self.combo_target.count()):
                if self.combo_target.itemData(idx) == key:
                    self.combo_target.setItemIcon(idx, _color_dot_icon(color, 10))
                    break
        if line_style is not None:
            item["line_style"] = line_style
        if pen_style is not None:
            item["pen_style"] = pen_style
        if line_width is not None:
            item["line_width"] = float(line_width)
        if y_auto is not None:
            item["y_auto"] = y_auto
        if update_override:
            item["y_override"] = y_override
        if update_outlier:
            item["outlier_filter"] = dict(outlier_filter) if outlier_filter else None
        if key == self._selected_key:
            self._load_selected_into_controls()

    def set_global_state(self, *, show_mean: bool | None = None,
                         time_format: str | None = None,
                         minimap_visible: bool | None = None) -> None:
        self._guard = True
        try:
            if show_mean is not None:
                self.chk_mean.setChecked(bool(show_mean))
            if time_format is not None:
                for idx in range(self.combo_time.count()):
                    if self.combo_time.itemData(idx) == time_format:
                        self.combo_time.setCurrentIndex(idx)
                        break
            if minimap_visible is not None:
                self.chk_minimap.setChecked(bool(minimap_visible))
        finally:
            self._guard = False

    def _sync_controls_enabled(self) -> None:
        has_target = bool(self._selected_key and self._selected_key in self._series_by_key)
        self.combo_target.setEnabled(has_target)
        for btn, _c in self._swatch_buttons:
            btn.setEnabled(has_target)
        for btn, _c in self._recent_buttons:
            btn.setEnabled(has_target)
        self._btn_custom_color.setEnabled(has_target)
        for btn in self._line_style_btns.values():
            btn.setEnabled(has_target)
        for btn in self._pen_style_btns.values():
            btn.setEnabled(has_target)
        self.slider_width.setEnabled(has_target)
        self.chk_y_auto.setEnabled(has_target)
        self._y_manual_wrap.setEnabled(has_target)
        for btn in self._outlier_mode_btns.values():
            btn.setEnabled(has_target)
        self._out_range_wrap.setEnabled(has_target)
        self._out_spike_wrap.setEnabled(has_target)
        self._out_mad_wrap.setEnabled(has_target)

    def _load_selected_into_controls(self) -> None:
        item = self._series_by_key.get(self._selected_key or "")
        self._guard = True
        try:
            if item is None:
                self._refresh_swatch_styles("")
                for val, btn in self._line_style_btns.items():
                    btn.setChecked(val == "line")
                for val, btn in self._pen_style_btns.items():
                    btn.setChecked(val == "solid")
                self.slider_width.setValue(15)
                self._lbl_lw_val.setText("1.5 px")
                self.chk_y_auto.setChecked(True)
                self._y_manual_wrap.setVisible(False)
                self._set_outlier_ui_mode("off")
                self._lbl_outlier_status.setVisible(False)
                return
            color = str(item.get("color") or "")
            self._refresh_swatch_styles(color)
            ls = str(item.get("line_style") or "line")
            for val, btn in self._line_style_btns.items():
                btn.setChecked(val == ls)
            ps = str(item.get("pen_style") or "solid")
            for val, btn in self._pen_style_btns.items():
                btn.setChecked(val == ps)
            lw = max(1.0, min(3.5, float(item.get("line_width", 1.5) or 1.5)))
            self.slider_width.setValue(int(round(lw * 10)))
            self._lbl_lw_val.setText(f"{lw:.1f} px")
            y_ov = item.get("y_override")
            is_auto = (y_ov is None)
            self.chk_y_auto.setChecked(is_auto)
            self._y_manual_wrap.setVisible(not is_auto)
            lo_hi = y_ov if y_ov is not None else item.get("y_auto")
            if lo_hi and len(lo_hi) == 2:
                self.edit_y_min.setText(_fmt_num(lo_hi[0], 6))
                self.edit_y_max.setText(_fmt_num(lo_hi[1], 6))
            else:
                self.edit_y_min.setText("")
                self.edit_y_max.setText("")
            flt = item.get("outlier_filter") if isinstance(item.get("outlier_filter"), dict) else None
            mode = str(flt.get("mode") or "off") if flt else "off"
            if mode not in ("off", "range", "spike", "mad"):
                mode = "off"
            self._set_outlier_ui_mode(mode)
            if flt and mode == "range":
                lo_v = flt.get("min")
                hi_v = flt.get("max")
                self.edit_out_min.setText(_fmt_num(lo_v, 6) if _finite(lo_v) else "")
                self.edit_out_max.setText(_fmt_num(hi_v, 6) if _finite(hi_v) else "")
            elif flt and mode == "spike":
                thr = flt.get("threshold")
                self.edit_out_spike.setText(_fmt_num(thr, 6) if _finite(thr) else "")
            elif flt and mode == "mad":
                k = float(flt.get("threshold") or 3.5)
                self.slider_out_mad.setValue(max(5, min(150, int(round(k * 10.0)))))
                self._lbl_mad_val.setText(f"{k:.1f} × MAD")
                self.edit_out_mad.setText(_fmt_num(k, 3))
            self._update_outlier_status_label(flt)
        finally:
            self._guard = False

    def _refresh_swatch_styles(self, active_color: str) -> None:
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        active_norm = active_color.strip().lower()
        ring = "rgba(0, 0, 0, 0.16)" if is_light else "rgba(255, 255, 255, 0.22)"
        sel_ring = pal.text_primary
        colors = color_palettes.palette_colors(self._palette_id, pal.mode)
        for idx, (btn, _old_col) in enumerate(self._swatch_buttons):
            hex_col = colors[idx % len(colors)] if colors else _old_col
            self._swatch_buttons[idx] = (btn, hex_col)
            btn.setProperty("swatchColor", hex_col)
            btn.setToolTip(hex_col)
            is_sel = (hex_col.lower() == active_norm)
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            btn.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 0px; min-height: 0px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )
        for btn, hex_col in self._recent_buttons:
            is_sel = (hex_col.lower() == active_norm)
            bw = "2px" if is_sel else "1px"
            bc = sel_ring if is_sel else ring
            btn.setStyleSheet(
                f"QToolButton#styleColorSwatch {{ background-color: {hex_col}; "
                f"border: {bw} solid {bc}; border-radius: 5px; padding: 0px; margin: 0px; "
                f"min-width: 0px; min-height: 0px; }}"
                f"QToolButton#styleColorSwatch:hover {{ border: 2px solid {sel_ring}; }}"
            )

    def _on_target_index_changed(self, index: int) -> None:
        if self._guard:
            return
        key = str(self.combo_target.itemData(index) or "")
        if key and key in self._series_by_key:
            self._selected_key = key
            self._load_selected_into_controls()
            self.target_changed.emit(key)

    def _on_swatch_clicked(self, index: int) -> None:
        if self._guard or not self._selected_key or index >= len(self._swatch_buttons):
            return
        hex_col = self._swatch_buttons[index][1]
        self.sync_series_state(self._selected_key, color=hex_col)
        self.color_changed.emit(self._selected_key, hex_col)

    def _on_pick_custom_color(self) -> None:
        if self._guard or not self._selected_key:
            return
        item = self._series_by_key.get(self._selected_key) or {}
        current = QColor(str(item.get("color") or series_color(0, self._palette_id)))
        chosen = CurveColorPickerDialog.pick_color(
            current,
            palette_id=self._palette_id,
            title="选择曲线颜色",
            initial_tab=1,
            parent=self,
        )
        if chosen is not None and chosen.isValid():
            hex_col = chosen.name().upper()
            self._add_recent_color(hex_col)
            self.sync_series_state(self._selected_key, color=hex_col)
            self.color_changed.emit(self._selected_key, hex_col)

    def _on_pen_style_clicked(self, value: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            for k, btn in self._pen_style_btns.items():
                btn.setChecked(k == value)
        finally:
            self._guard = False
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["pen_style"] = value
        self.pen_style_changed.emit(self._selected_key, value)

    def _on_line_style_clicked(self, value: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            for k, btn in self._line_style_btns.items():
                btn.setChecked(k == value)
        finally:
            self._guard = False
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["line_style"] = value
        self.line_style_changed.emit(self._selected_key, value)

    def _on_width_slider_changed(self, raw_value: int) -> None:
        width = round(float(raw_value) / 10.0, 1)
        self._lbl_lw_val.setText(f"{width:.1f} px")
        if self._guard or not self._selected_key:
            return
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["line_width"] = width
        self.line_width_changed.emit(self._selected_key, width)

    def _on_mean_toggled(self, checked: bool) -> None:
        if not self._guard:
            self.mean_toggled.emit(bool(checked))

    def _on_y_auto_toggled(self, checked: bool) -> None:
        self._y_manual_wrap.setVisible(not checked)
        if self._guard or not self._selected_key:
            return
        if checked:
            if self._selected_key in self._series_by_key:
                self._series_by_key[self._selected_key]["y_override"] = None
            self.y_range_changed.emit(self._selected_key, None, None)
        else:
            item = self._series_by_key.get(self._selected_key) or {}
            lo_hi = item.get("y_override") or item.get("y_auto")
            if lo_hi and len(lo_hi) == 2:
                self.edit_y_min.setText(_fmt_num(lo_hi[0], 6))
                self.edit_y_max.setText(_fmt_num(lo_hi[1], 6))
                self._apply_manual_y_range()

    def _apply_manual_y_range(self) -> None:
        if self._guard or not self._selected_key or self.chk_y_auto.isChecked():
            return
        try:
            lo = float(self.edit_y_min.text().strip())
            hi = float(self.edit_y_max.text().strip())
        except ValueError:
            return
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
            return
        if self._selected_key in self._series_by_key:
            self._series_by_key[self._selected_key]["y_override"] = (lo, hi)
        self.y_range_changed.emit(self._selected_key, lo, hi)

    def _on_time_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        value = self.combo_time.itemData(index)
        if value:
            self.time_format_changed.emit(str(value))

    def _on_minimap_toggled(self, checked: bool) -> None:
        if not self._guard:
            self.minimap_toggled.emit(bool(checked))

    def _set_outlier_ui_mode(self, mode: str) -> None:
        for k, btn in self._outlier_mode_btns.items():
            btn.setChecked(k == mode)
        self._out_range_wrap.setVisible(mode == "range")
        self._out_spike_wrap.setVisible(mode == "spike")
        self._out_mad_wrap.setVisible(mode == "mad")

    def _update_outlier_status_label(self, flt: dict | None) -> None:
        if not isinstance(flt, dict) or str(flt.get("mode") or "off") == "off":
            self._lbl_outlier_status.setVisible(False)
            self._lbl_outlier_status.setText("")
            return
        removed = int(flt.get("removed") or 0)
        kept = int(flt.get("kept") or 0)
        mode = str(flt.get("mode") or "")
        lo = flt.get("lo")
        hi = flt.get("hi")
        parts = [f"已剔除 {removed:,} 点"]
        if kept > 0:
            parts.append(f"保留 {kept:,} 点")
        if mode == "mad" and _finite(lo) and _finite(hi):
            parts.append(f"有效 [{_fmt_num(lo, 4)}, {_fmt_num(hi, 4)}]")
        self._lbl_outlier_status.setText(" · ".join(parts))
        self._lbl_outlier_status.setVisible(True)

    def _on_outlier_mode_clicked(self, mode: str) -> None:
        if self._guard or not self._selected_key:
            return
        self._mad_debounce.stop()
        self._guard = True
        try:
            self._set_outlier_ui_mode(mode)
            item = self._series_by_key.get(self._selected_key) or {}
            lo_hi = item.get("y_auto")
            if mode == "range":
                if not self.edit_out_min.text().strip() and not self.edit_out_max.text().strip():
                    if lo_hi and len(lo_hi) == 2 and _finite(lo_hi[0]) and _finite(lo_hi[1]):
                        self.edit_out_min.setText(_fmt_num(lo_hi[0], 6))
                        self.edit_out_max.setText(_fmt_num(lo_hi[1], 6))
            elif mode == "spike":
                if not self.edit_out_spike.text().strip():
                    span = 10.0
                    if lo_hi and len(lo_hi) == 2 and _finite(lo_hi[0]) and _finite(lo_hi[1]):
                        raw_span = abs(float(lo_hi[1]) - float(lo_hi[0]))
                        if raw_span > 1e-6:
                            span = round(max(1e-3, raw_span * 0.15), 4)
                    self.edit_out_spike.setText(_fmt_num(span, 4))
            elif mode == "mad":
                if not self.edit_out_mad.text().strip():
                    self.edit_out_mad.setText("3.5")
                    self.slider_out_mad.setValue(35)
                    self._lbl_mad_val.setText("3.5 × MAD")
        finally:
            self._guard = False

        if mode == "off":
            self._lbl_outlier_status.setVisible(False)
            self.outlier_filter_changed.emit(self._selected_key, None)
        elif mode == "range":
            self._apply_outlier_range()
        elif mode == "spike":
            self._apply_outlier_spike()
        elif mode == "mad":
            self._apply_outlier_mad_from_edit()

    def _apply_outlier_range(self) -> None:
        if self._guard or not self._selected_key:
            return
        lo_txt = self.edit_out_min.text().strip()
        hi_txt = self.edit_out_max.text().strip()
        lo = None
        hi = None
        try:
            if lo_txt:
                lo = float(lo_txt)
            if hi_txt:
                hi = float(hi_txt)
        except ValueError:
            return
        if lo is not None and hi is not None and lo > hi:
            self._lbl_outlier_status.setText("下限不能大于上限")
            self._lbl_outlier_status.setVisible(True)
            return
        if lo is None and hi is None:
            self.outlier_filter_changed.emit(self._selected_key, None)
            return
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "range", "min": lo, "max": hi},
        )

    def _apply_outlier_spike(self) -> None:
        if self._guard or not self._selected_key:
            return
        try:
            thr = float(self.edit_out_spike.text().strip())
        except ValueError:
            return
        if not math.isfinite(thr) or thr <= 0.0:
            self._lbl_outlier_status.setText("跳变阈值 Δy 必须大于 0")
            self._lbl_outlier_status.setVisible(True)
            return
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "spike", "threshold": thr},
        )

    def _on_mad_slider_changed(self, raw_value: int) -> None:
        k = round(float(raw_value) / 10.0, 1)
        self._lbl_mad_val.setText(f"{k:.1f} × MAD")
        if self._guard or not self._selected_key:
            return
        self._guard = True
        try:
            self.edit_out_mad.setText(f"{k:.1f}")
        finally:
            self._guard = False
        self._mad_debounce.start()

    def _emit_outlier_mad_slider(self) -> None:
        if self._guard or not self._selected_key:
            return
        if not self._outlier_mode_btns["mad"].isChecked():
            return
        k = round(float(self.slider_out_mad.value()) / 10.0, 1)
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "mad", "threshold": k},
        )

    def _apply_outlier_mad_from_edit(self) -> None:
        if self._guard or not self._selected_key:
            return
        self._mad_debounce.stop()
        try:
            k = float(self.edit_out_mad.text().strip())
        except ValueError:
            return
        if not math.isfinite(k) or k <= 0.0:
            self._lbl_outlier_status.setText("离群系数 k 必须大于 0")
            self._lbl_outlier_status.setVisible(True)
            return
        self._guard = True
        try:
            self.slider_out_mad.setValue(max(5, min(150, int(round(k * 10.0)))))
            self._lbl_mad_val.setText(f"{k:.1f} × MAD")
        finally:
            self._guard = False
        self.outlier_filter_changed.emit(
            self._selected_key,
            {"mode": "mad", "threshold": k},
        )

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        mono = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", monospace'
        self.setStyleSheet(
            f"QWidget#chartStyleDrawer, QScrollArea#chartStyleScroll, QWidget#chartStyleBody "
            f"{{ background: {pal.surface}; }}"
            f"QLabel#drawerSectionTitle {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-weight: 700; letter-spacing: 0.4px; }}"
            f"QLabel#styleFieldLabel {{ color: {pal.text_secondary}; font-size: 12px; }}"
            f"QLabel#styleMonoVal {{ color: {pal.text_primary}; font-size: 11px; font-family: {mono}; }}"
            f"QFrame#drawerDivider {{ background: {pal.border}; border: none; }}"
            f"QFrame#styleSegGroup {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 6px; }}"
            f"QToolButton#styleSegBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: none; border-radius: 4px; font-size: 12px; font-weight: 500; }}"
            f"QToolButton#styleSegBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QToolButton#styleSegBtn:checked {{ background: {pal.surface}; color: {pal.accent}; "
            f"border: 1px solid {pal.border}; font-weight: 600; }}"
            f"QToolButton#styleCustomColorBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; font-size: 11px; padding: 0px 8px; }}"
            f"QToolButton#styleCustomColorBtn:hover {{ border-color: {pal.border_hover}; "
            f"color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QComboBox#styleTargetCombo, QComboBox#styleTimeCombo {{ min-width: 0px; }}"
            f"QLineEdit#styleNumInput {{ background: {pal.control}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; padding: 4px 6px; "
            f"font-family: {mono}; font-size: 11px; }}"
            f"QLineEdit#styleNumInput:focus {{ border-color: {pal.accent}; }}"
            f"QLabel#styleOutlierHint {{ color: {pal.text_muted}; font-size: 10.5px; }}"
            f"QLabel#styleOutlierStatus {{ color: {pal.accent}; font-size: 11px; font-family: {mono}; }}"
            f"QFrame#paletteApplyBar {{ background: {pal.accent_soft_bg}; "
            f"border: 1px solid {pal.accent_soft_border}; border-radius: 5px; }}"
            f"QScrollArea#styleSwatchScroll {{ background: transparent; border: none; }}"
        )
        self._populate_palette_choices()
        self._rebuild_swatches()
        for s_item in self._series_by_key.values():
            if s_item.get("color") and not s_item.get("custom_color"):
                s_item["color"] = _remap_theme_color(str(s_item["color"]))
        item = self._series_by_key.get(self._selected_key or "")
        self._refresh_swatch_styles(str(item.get("color") or "") if item else "")
        for idx in range(self.combo_target.count()):
            key = str(self.combo_target.itemData(idx) or "")
            s_item = self._series_by_key.get(key)
            if s_item is not None and s_item.get("color"):
                self.combo_target.setItemIcon(idx, _color_dot_icon(str(s_item["color"]), 10))


class CurveStylePopover(QFrame):
    """点击图例行内 ⚙ 齿轮弹出的轻量气泡浮层：专注单曲线样式（颜色 / 线型 / 线宽 / Y 范围）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("curveStylePopover")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(268, 280)
        self.setMaximumSize(760, 900)
        self._user_resized = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("popoverHeader")
        self._header.setFixedHeight(32)
        h_row = QHBoxLayout(self._header)
        h_row.setContentsMargins(12, 0, 6, 0)
        h_row.setSpacing(6)
        self._title = QLabel("曲线样式设置", self._header)
        self._title.setObjectName("dockDrawerTitle")
        h_row.addWidget(self._title, 1)
        self._btn_close = QToolButton(self._header)
        self._btn_close.setObjectName("panelActionBtn")
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setIconSize(QSize(14, 14))
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setToolTip("关闭")
        self._btn_close.clicked.connect(self.hide)
        h_row.addWidget(self._btn_close, 0)
        outer.addWidget(self._header, 0)

        self.style_panel = ChartStyleDrawer(include_global=False, parent=self)
        outer.addWidget(self.style_panel, 1)
        self._resize_ctrl = platform_polish.FramelessResizeController(
            self, on_resized=self._on_user_resized
        )
        self.resize(300, 400)
        self.apply_theme()

    def _on_user_resized(self) -> None:
        self._user_resized = True

    def show_near(self, global_pos: QPoint) -> None:
        """在目标行齿轮左侧弹出并自动避让屏幕边缘。"""
        if self._user_resized:
            w = max(self.minimumWidth(), self.width())
            h = max(self.minimumHeight(), self.height())
        else:
            self.adjustSize()
            w = max(300, self.width())
            h = max(380, min(560, self.sizeHint().height() + 4))
        self.resize(w, h)
        x = global_pos.x() - w - 10
        y = global_pos.y() - 28
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if x < avail.left() + 8:
                x = min(avail.right() - w - 8, global_pos.x() + 14)
            x = max(avail.left() + 8, min(x, avail.right() - w - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - h - 8))
        self.move(int(x), int(y))
        self.show()
        self.raise_()

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._btn_close.setIcon(ui_icons.icon("x", size=14))
        self.setStyleSheet(
            f"QFrame#curveStylePopover {{ background: {pal.surface}; "
            f"border: 1px solid {pal.border_hover}; border-radius: 8px; }}"
            f"QFrame#popoverHeader {{ background: {pal.surface_header}; "
            f"border-bottom: 1px solid {pal.border}; border-top-left-radius: 7px; border-top-right-radius: 7px; }}"
            f"QLabel#dockDrawerTitle {{ color: {pal.text_primary}; font-size: 12px; font-weight: 600; }}"
        )
        self.style_panel.apply_theme()
