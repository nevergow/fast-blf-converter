#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""坐标轴、参考线与视图设置面板（``gui/plot_axis_panel.py``）。

包含 :class:`_RefLineRow` 与 :class:`AxisViewPanel`。
纯 Signal 驱动，不持有主窗口、画布或会话的私有内部状态。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
    import palettes as color_palettes  # type: ignore
    import theme_tokens  # type: ignore
    from plot_format import (  # type: ignore
        TIME_FORMAT_CHOICES,
        _color_dot_icon,
        _fmt_num,
    )
except ImportError:
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore
    from gui import palettes as color_palettes  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.plot_format import (  # type: ignore
        TIME_FORMAT_CHOICES,
        _color_dot_icon,
        _fmt_num,
    )


def _make_divider(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("drawerDivider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


class _RefLineRow(QFrame):
    """支持双击直接编辑的参考线条目卡片。"""

    double_clicked = Signal(str)

    def __init__(self, ref_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ref_id = str(ref_id)
        self.setObjectName("axisRefRow")

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.double_clicked.emit(self._ref_id)
        super().mouseDoubleClickEvent(event)


class AxisViewPanel(QFrame):
    """右侧栏平级可折叠分区：坐标轴与视图（X 轴时间口径 / X-Y 自定义轴 / 视图显示 / 平行参考线）。"""

    collapse_toggled = Signal(bool)
    time_format_changed = Signal(str)
    minimap_toggled = Signal(bool)
    mean_toggled = Signal(bool)
    show_units_toggled = Signal(bool)
    palette_changed = Signal(str, bool)
    x_mode_changed = Signal(str)           # "time" | "xy"
    xy_signal_changed = Signal(str)        # x_key
    xy_y_signal_changed = Signal(str)      # primary y_key
    xy_swap_requested = Signal()           # swap X <-> Y
    xy_plot_requested = Signal()           # explicit draw/recompute X-Y
    xy_align_changed = Signal(str)         # "zoh" | "linear"
    xy_style_changed = Signal(str)         # "scatter" | "line"
    add_ref_line_requested = Signal()
    ref_line_toggled = Signal(str, bool)
    ref_line_edit_requested = Signal(str)
    ref_line_delete_requested = Signal(str)

    def __init__(self, *, time_choices: list[tuple[str, str]] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("axisViewPanel")
        self._time_choices = list(time_choices or TIME_FORMAT_CHOICES)
        self._collapsed: bool = False
        self._guard: bool = False
        self._x_mode: str = "time"
        self._active_tab: str = "view"
        self._ref_count: int = 0
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._pending_palette_id: str | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("sidebarSectionHeader")
        header.setFixedHeight(34)
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(8, 0, 6, 0)
        h_row.setSpacing(4)

        self.btn_collapse = QToolButton(header)
        self.btn_collapse.setObjectName("sectionCollapseBtn")
        self.btn_collapse.setText("坐标轴与视图")
        self.btn_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_collapse.setIconSize(QSize(15, 15))
        self.btn_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setToolTip("折叠或展开「坐标轴与视图」栏")
        self.btn_collapse.clicked.connect(lambda: self.set_collapsed(not self._collapsed, emit=True))
        h_row.addWidget(self.btn_collapse, 0)
        h_row.addStretch(1)
        outer.addWidget(header, 0)

        # 紧凑双 Tab 切换条：融合「视图与坐标轴」与「参考线」
        self._tab_bar = QFrame(self)
        self._tab_bar.setObjectName("axisTabBar")
        tb_lay = QHBoxLayout(self._tab_bar)
        tb_lay.setContentsMargins(10, 6, 10, 6)
        tb_lay.setSpacing(0)
        tab_seg = QFrame(self._tab_bar)
        tab_seg.setObjectName("styleSegGroup")
        ts_row = QHBoxLayout(tab_seg)
        ts_row.setContentsMargins(2, 2, 2, 2)
        ts_row.setSpacing(2)
        self._tab_btns: dict[str, QToolButton] = {}
        for tab_id, label in (("view", "视图与坐标轴"), ("ref_lines", "参考线")):
            b = QToolButton(tab_seg)
            b.setObjectName("styleSegBtn")
            b.setText(i18n.tr(label))
            b.setCheckable(True)
            b.setChecked(tab_id == "view")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(24)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, t=tab_id: self.set_active_tab(t))
            ts_row.addWidget(b, 1)
            self._tab_btns[tab_id] = b
        tb_lay.addWidget(tab_seg, 1)
        outer.addWidget(self._tab_bar, 0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("axisViewScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll, 1)

        body = QWidget(self._scroll)
        body.setObjectName("axisViewBody")
        body.setMinimumWidth(0)
        self._body = body
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(12, 8, 12, 12)
        body_lay.setSpacing(8)

        # Tab 1：视图与坐标轴容器
        self._view_section = QWidget(body)
        lay = QVBoxLayout(self._view_section)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # ---- 1. X 轴 ----
        sec_x = QLabel("X 轴", body)
        sec_x.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_x)

        xmode_frame = QFrame(body)
        xmode_frame.setObjectName("styleSegGroup")
        xm_row = QHBoxLayout(xmode_frame)
        xm_row.setContentsMargins(2, 2, 2, 2)
        xm_row.setSpacing(2)
        self._x_mode_btns: dict[str, QToolButton] = {}
        for lbl, val in (("时间轴 (T-Y)", "time"), ("信号 (X-Y)", "xy")):
            b = QToolButton(xmode_frame)
            b.setObjectName("styleSegBtn")
            b.setText(lbl)
            b.setCheckable(True)
            b.setChecked(val == "time")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setFixedHeight(25)
            b.clicked.connect(lambda _c=False, v=val: self._on_x_mode_clicked(v))
            xm_row.addWidget(b, 1)
            self._x_mode_btns[val] = b
        lay.addWidget(xmode_frame)

        # T-Y 时间口径子区
        self._time_wrap = QWidget(body)
        tw_lay = QVBoxLayout(self._time_wrap)
        tw_lay.setContentsMargins(0, 2, 0, 0)
        tw_lay.setSpacing(4)
        lbl_tf = QLabel("时间口径", self._time_wrap)
        lbl_tf.setObjectName("styleFieldLabel")
        tw_lay.addWidget(lbl_tf)
        self.combo_time = QComboBox(self._time_wrap)
        self.combo_time.setObjectName("styleTimeCombo")
        self.combo_time.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_time.setMinimumContentsLength(8)
        self.combo_time.setMinimumWidth(0)
        self.combo_time.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_time_choices()
        self.combo_time.currentIndexChanged.connect(self._on_time_combo_changed)
        tw_lay.addWidget(self.combo_time)
        lay.addWidget(self._time_wrap)

        # X-Y 自定义信号子区（默认隐藏，切换至 X-Y 模式时显身：先选 X 轴，再选 Y 轴，支持一键互换）
        self._xy_wrap = QWidget(body)
        xy_lay = QVBoxLayout(self._xy_wrap)
        xy_lay.setContentsMargins(0, 2, 0, 0)
        xy_lay.setSpacing(6)
        x_hdr = QHBoxLayout()
        x_hdr.setContentsMargins(0, 0, 0, 0)
        x_hdr.setSpacing(4)
        lbl_xsig = QLabel("1. X 轴信号（横轴）", self._xy_wrap)
        lbl_xsig.setObjectName("styleFieldLabel")
        x_hdr.addWidget(lbl_xsig, 1)
        self.btn_xy_swap = QToolButton(self._xy_wrap)
        self.btn_xy_swap.setObjectName("axisRefActionBtn")
        self.btn_xy_swap.setText("⇄ 互换")
        self.btn_xy_swap.setFixedHeight(20)
        self.btn_xy_swap.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_swap.setToolTip("一键互换 X 轴与 Y 轴信号")
        self.btn_xy_swap.clicked.connect(self.xy_swap_requested.emit)
        x_hdr.addWidget(self.btn_xy_swap, 0)
        xy_lay.addLayout(x_hdr)

        self.combo_x_signal = QComboBox(self._xy_wrap)
        self.combo_x_signal.setObjectName("styleTargetCombo")
        self.combo_x_signal.setIconSize(QSize(10, 10))
        self.combo_x_signal.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_x_signal.setMinimumContentsLength(8)
        self.combo_x_signal.setMinimumWidth(0)
        self.combo_x_signal.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_x_signal.currentIndexChanged.connect(self._on_x_signal_changed)
        xy_lay.addWidget(self.combo_x_signal)

        lbl_ysig = QLabel("2. Y 轴信号（纵轴）", self._xy_wrap)
        lbl_ysig.setObjectName("styleFieldLabel")
        xy_lay.addWidget(lbl_ysig)
        self.combo_y_signal = QComboBox(self._xy_wrap)
        self.combo_y_signal.setObjectName("styleTargetCombo")
        self.combo_y_signal.setIconSize(QSize(10, 10))
        self.combo_y_signal.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_y_signal.setMinimumContentsLength(8)
        self.combo_y_signal.setMinimumWidth(0)
        self.combo_y_signal.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_y_signal.currentIndexChanged.connect(self._on_y_signal_changed)
        xy_lay.addWidget(self.combo_y_signal)

        xy_opt_row = QHBoxLayout()
        xy_opt_row.setContentsMargins(0, 0, 0, 0)
        xy_opt_row.setSpacing(6)
        self.combo_xy_align = QComboBox(self._xy_wrap)
        self.combo_xy_align.setObjectName("styleTimeCombo")
        self.combo_xy_align.addItem("零阶保持 (ZOH)", "zoh")
        self.combo_xy_align.addItem("线性插值", "linear")
        self.combo_xy_align.currentIndexChanged.connect(self._on_xy_align_changed)
        xy_opt_row.addWidget(self.combo_xy_align, 1)

        self.combo_xy_style = QComboBox(self._xy_wrap)
        self.combo_xy_style.setObjectName("styleTimeCombo")
        self.combo_xy_style.addItem("散点", "scatter")
        self.combo_xy_style.addItem("轨迹连线", "line")
        self.combo_xy_style.currentIndexChanged.connect(self._on_xy_style_changed)
        xy_opt_row.addWidget(self.combo_xy_style, 1)
        xy_lay.addLayout(xy_opt_row)

        self.btn_xy_plot = QPushButton("绘制 X-Y 图", self._xy_wrap)
        self.btn_xy_plot.setObjectName("primaryButton")
        self.btn_xy_plot.setFixedHeight(28)
        self.btn_xy_plot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_plot.setToolTip("按当前所选 X 轴与 Y 轴信号计算并绘制 X-Y 关系图")
        self.btn_xy_plot.clicked.connect(self.xy_plot_requested.emit)
        xy_lay.addWidget(self.btn_xy_plot)

        self._xy_wrap.setVisible(False)
        lay.addWidget(self._xy_wrap)

        self.chk_minimap = QCheckBox("显示概览缩略条", body)
        self.chk_minimap.setChecked(False)
        self.chk_minimap.toggled.connect(lambda c: (not self._guard) and self.minimap_toggled.emit(bool(c)))
        lay.addWidget(self.chk_minimap)

        lay.addWidget(_make_divider(body))

        # ---- 2. Y 轴与显示 ----
        sec_y = QLabel("Y 轴与显示", body)
        sec_y.setObjectName("drawerSectionTitle")
        lay.addWidget(sec_y)

        self.chk_mean = QCheckBox("叠加均值线", body)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(lambda c: (not self._guard) and self.mean_toggled.emit(bool(c)))
        lay.addWidget(self.chk_mean)

        self.chk_show_units = QCheckBox("图例 Y 值后显示单位", body)
        self.chk_show_units.setChecked(True)
        self.chk_show_units.toggled.connect(
            lambda c: (not self._guard) and self.show_units_toggled.emit(bool(c))
        )
        lay.addWidget(self.chk_show_units)

        # 曲线配色方案（直接置于视图栏，便于一键切换风格）
        pal_hdr = QHBoxLayout()
        pal_hdr.setContentsMargins(0, 4, 0, 0)
        pal_hdr.setSpacing(6)
        lbl_pal = QLabel("曲线配色方案", body)
        lbl_pal.setObjectName("styleFieldLabel")
        pal_hdr.addWidget(lbl_pal, 0)
        pal_hdr.addStretch(1)
        self.btn_axis_recolor = QToolButton(body)
        self.btn_axis_recolor.setObjectName("styleCustomColorBtn")
        self.btn_axis_recolor.setText("重绘全部")
        self.btn_axis_recolor.setFixedHeight(21)
        self.btn_axis_recolor.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_axis_recolor.setToolTip("按所选配色方案重新着色全部曲线")
        self.btn_axis_recolor.clicked.connect(
            lambda: self._commit_axis_palette(True)
        )
        pal_hdr.addWidget(self.btn_axis_recolor, 0)
        lay.addLayout(pal_hdr)

        self.combo_palette = QComboBox(body)
        self.combo_palette.setObjectName("styleTargetCombo")
        self.combo_palette.setIconSize(QSize(52, 11))
        self.combo_palette.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_palette.setMinimumContentsLength(8)
        self.combo_palette.setMinimumWidth(0)
        self.combo_palette.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._populate_axis_palettes()
        self.combo_palette.currentIndexChanged.connect(self._on_axis_palette_changed)
        lay.addWidget(self.combo_palette)

        self._axis_pal_bar = QFrame(body)
        self._axis_pal_bar.setObjectName("paletteApplyBar")
        ap_lay = QHBoxLayout(self._axis_pal_bar)
        ap_lay.setContentsMargins(6, 4, 6, 4)
        ap_lay.setSpacing(4)
        ap_lbl = QLabel("应用：", self._axis_pal_bar)
        ap_lbl.setObjectName("styleFieldLabel")
        ap_lay.addWidget(ap_lbl, 0)
        btn_ap_all = QToolButton(self._axis_pal_bar)
        btn_ap_all.setObjectName("styleCustomColorBtn")
        btn_ap_all.setText("全部信号")
        btn_ap_all.setFixedHeight(21)
        btn_ap_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ap_all.clicked.connect(lambda: self._commit_axis_palette(True))
        ap_lay.addWidget(btn_ap_all, 1)
        btn_ap_new = QToolButton(self._axis_pal_bar)
        btn_ap_new.setObjectName("styleCustomColorBtn")
        btn_ap_new.setText("仅新信号")
        btn_ap_new.setFixedHeight(21)
        btn_ap_new.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ap_new.clicked.connect(lambda: self._commit_axis_palette(False))
        ap_lay.addWidget(btn_ap_new, 1)
        self._axis_pal_bar.setVisible(False)
        lay.addWidget(self._axis_pal_bar)
        body_lay.addWidget(self._view_section, 0)

        # Tab 2：平行参考线容器（测试判定阈值线）
        self._ref_section = QWidget(body)
        ref_sec_lay = QVBoxLayout(self._ref_section)
        ref_sec_lay.setContentsMargins(0, 0, 0, 0)
        ref_sec_lay.setSpacing(8)

        ref_hdr = QHBoxLayout()
        ref_hdr.setContentsMargins(0, 0, 0, 0)
        ref_hdr.setSpacing(6)
        sec_ref = QLabel("平行参考线", self._ref_section)
        sec_ref.setObjectName("drawerSectionTitle")
        ref_hdr.addWidget(sec_ref, 0)
        ref_hdr.addStretch(1)
        self.btn_add_ref = QToolButton(self._ref_section)
        self.btn_add_ref.setObjectName("styleCustomColorBtn")
        self.btn_add_ref.setText("+ 添加")
        self.btn_add_ref.setFixedHeight(22)
        self.btn_add_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_ref.setToolTip("为指定曲线窗口添加水平判定参考线（也可在画布右键快速添加）")
        self.btn_add_ref.clicked.connect(self.add_ref_line_requested.emit)
        ref_hdr.addWidget(self.btn_add_ref, 0)
        ref_sec_lay.addLayout(ref_hdr)

        self._ref_list_wrap = QWidget(self._ref_section)
        self._ref_list_lay = QVBoxLayout(self._ref_list_wrap)
        self._ref_list_lay.setContentsMargins(0, 0, 0, 0)
        self._ref_list_lay.setSpacing(4)
        self._ref_empty = QLabel("暂无参考线（可在画布右键或点上方「+ 添加」）", self._ref_list_wrap)
        self._ref_empty.setObjectName("axisRefEmpty")
        self._ref_empty.setWordWrap(True)
        self._ref_list_lay.addWidget(self._ref_empty)
        ref_sec_lay.addWidget(self._ref_list_wrap)
        body_lay.addWidget(self._ref_section, 0)

        body_lay.addStretch(1)
        self._scroll.setWidget(body)
        self.set_active_tab("view")
        self.apply_theme()

    def _populate_axis_palettes(self) -> None:
        self._guard = True
        try:
            mode = theme_tokens.get_mode()
            self.combo_palette.clear()
            target_idx = 0
            for idx, spec in enumerate(color_palettes.PALETTES):
                label = f"[{spec.category}] {spec.name}"
                icon = color_palettes.palette_strip_icon(spec.id, mode, width=52, height=11)
                self.combo_palette.addItem(icon, label, spec.id)
                self.combo_palette.setItemData(idx, spec.description or label, Qt.ItemDataRole.ToolTipRole)
                if spec.id == self._palette_id:
                    target_idx = idx
            self.combo_palette.setCurrentIndex(target_idx)
        finally:
            self._guard = False

    def set_palette_id(self, palette_id: str) -> None:
        spec = color_palettes.get_palette(palette_id)
        self._palette_id = spec.id
        self._pending_palette_id = None
        self._axis_pal_bar.setVisible(False)
        self._guard = True
        try:
            for idx in range(self.combo_palette.count()):
                if self.combo_palette.itemData(idx) == spec.id:
                    self.combo_palette.setCurrentIndex(idx)
                    break
        finally:
            self._guard = False

    def _on_axis_palette_changed(self, index: int) -> None:
        if self._guard:
            return
        pid = str(self.combo_palette.itemData(index) or "")
        if not pid:
            return
        self._palette_id = color_palettes.get_palette(pid).id
        self._pending_palette_id = self._palette_id
        self._axis_pal_bar.setVisible(True)

    def _commit_axis_palette(self, recolor_all: bool) -> None:
        pid = self._pending_palette_id or self._palette_id
        self._pending_palette_id = None
        self._axis_pal_bar.setVisible(False)
        self.palette_changed.emit(pid, bool(recolor_all))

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
            self.set_state(time_format=str(current))

    def set_state(self, *, time_format: str | None = None,
                  minimap_visible: bool | None = None,
                  show_mean: bool | None = None,
                  show_units: bool | None = None,
                  x_mode: str | None = None,
                  xy_align: str | None = None,
                  xy_style: str | None = None) -> None:
        self._guard = True
        try:
            if time_format is not None:
                for idx in range(self.combo_time.count()):
                    if self.combo_time.itemData(idx) == time_format:
                        self.combo_time.setCurrentIndex(idx)
                        break
            if minimap_visible is not None:
                self.chk_minimap.setChecked(bool(minimap_visible))
            if show_mean is not None:
                self.chk_mean.setChecked(bool(show_mean))
            if show_units is not None:
                self.chk_show_units.setChecked(bool(show_units))
            if x_mode in ("time", "xy"):
                self._x_mode = x_mode
                for k, b in self._x_mode_btns.items():
                    b.setChecked(k == x_mode)
                self._time_wrap.setVisible(x_mode == "time")
                self._xy_wrap.setVisible(x_mode == "xy")
            if xy_align is not None:
                for idx in range(self.combo_xy_align.count()):
                    if self.combo_xy_align.itemData(idx) == xy_align:
                        self.combo_xy_align.setCurrentIndex(idx)
                        break
            if xy_style is not None:
                for idx in range(self.combo_xy_style.count()):
                    if self.combo_xy_style.itemData(idx) == xy_style:
                        self.combo_xy_style.setCurrentIndex(idx)
                        break
        finally:
            self._guard = False

    def set_x_signal_options(
        self,
        series_items: list[dict],
        selected_x_key: str | None = None,
        selected_y_key: str | None = None,
    ) -> None:
        self._guard = True
        try:
            self.combo_x_signal.clear()
            self.combo_y_signal.clear()
            if not series_items:
                self.combo_x_signal.addItem("暂无可选信号", "")
                self.combo_x_signal.setEnabled(False)
                self.combo_y_signal.addItem("暂无可选信号", "")
                self.combo_y_signal.setEnabled(False)
                self.btn_xy_swap.setEnabled(False)
                self.btn_xy_plot.setEnabled(False)
                return
            self.combo_x_signal.setEnabled(True)
            has_two = len(series_items) >= 2
            self.combo_y_signal.setEnabled(has_two)
            self.btn_xy_swap.setEnabled(has_two)
            self.btn_xy_plot.setEnabled(has_two)
            x_idx = 0
            y_idx = -1
            if len(series_items) < 2:
                self.combo_y_signal.addItem("请再添加 1 个信号作为 Y 轴", "")
            for idx, item in enumerate(series_items):
                key = str(item.get("key") or "")
                name = str(item.get("name") or key)
                unit = str(item.get("unit") or "").strip()
                label = f"{name} [{unit}]" if unit else name
                color = str(item.get("color") or theme_tokens.current().accent)
                icon = _color_dot_icon(color, 10)
                self.combo_x_signal.addItem(icon, label, key)
                if selected_x_key and key == selected_x_key:
                    x_idx = idx
                if len(series_items) >= 2:
                    self.combo_y_signal.addItem(icon, label, key)
                    if selected_y_key and key == selected_y_key:
                        y_idx = idx
            self.combo_x_signal.setCurrentIndex(x_idx)
            if len(series_items) >= 2:
                if y_idx < 0:
                    y_idx = 1 if x_idx == 0 else 0
                self.combo_y_signal.setCurrentIndex(y_idx)
        finally:
            self._guard = False

    def active_tab(self) -> str:
        return self._active_tab

    def set_active_tab(self, tab: str) -> None:
        target = "ref_lines" if str(tab) == "ref_lines" else "view"
        self._active_tab = target
        for tid, btn in self._tab_btns.items():
            btn.setChecked(tid == target)
        self._view_section.setVisible(target == "view")
        self._ref_section.setVisible(target == "ref_lines")

    def _refresh_tab_labels(self) -> None:
        self._tab_btns["view"].setText(i18n.tr("视图与坐标轴"))
        ref_base = i18n.tr("参考线")
        self._tab_btns["ref_lines"].setText(f"{ref_base} ({self._ref_count})" if self._ref_count > 0 else ref_base)

    def set_reference_lines(self, lines: list[dict]) -> None:
        """刷新参考线列表 UI。每项含 id/target_label/value/unit/label/color/pen_style/width/visible。"""
        self._ref_count = len(lines or ())
        self._refresh_tab_labels()
        while self._ref_list_lay.count() > 0:
            item = self._ref_list_lay.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._ref_empty:
                w.deleteLater()
        if not lines:
            self._ref_empty.setVisible(True)
            self._ref_list_lay.addWidget(self._ref_empty)
            return
        self._ref_empty.setVisible(False)
        pal = theme_tokens.current()
        for entry in lines:
            rid = str(entry.get("id") or "")
            row = _RefLineRow(rid, self._ref_list_wrap)
            row.double_clicked.connect(self.ref_line_edit_requested.emit)
            row.setToolTip("双击整行可编辑此参考线")
            v_lay = QVBoxLayout(row)
            v_lay.setContentsMargins(6, 5, 6, 5)
            v_lay.setSpacing(4)

            top_lay = QHBoxLayout()
            top_lay.setContentsMargins(0, 0, 0, 0)
            top_lay.setSpacing(6)

            chk = QCheckBox(row)
            chk.setChecked(bool(entry.get("visible", True)))
            chk.setToolTip("显示/隐藏此参考线")
            chk.toggled.connect(lambda c, i=rid: self.ref_line_toggled.emit(i, bool(c)))
            top_lay.addWidget(chk, 0)

            swatch = QLabel(row)
            swatch.setFixedSize(10, 10)
            col = str(entry.get("color") or pal.error)
            swatch.setStyleSheet(f"background-color: {col}; border-radius: 2px;")
            top_lay.addWidget(swatch, 0)

            val = entry.get("value")
            unit = str(entry.get("unit") or "").strip()
            lbl_txt = str(entry.get("label") or "").strip()
            t_lbl = str(entry.get("target_label") or "全局")
            val_txt = f"{_fmt_num(float(val), 6)}{(' ' + unit) if unit else ''}" if val is not None else "—"
            desc_text = f"{lbl_txt} ({val_txt})" if lbl_txt else val_txt
            info_lbl = QLabel(desc_text, row)
            info_lbl.setObjectName("axisRefText")
            info_lbl.setWordWrap(False)
            info_lbl.setToolTip(f"{desc_text} · 目标：{t_lbl}（双击编辑）")
            top_lay.addWidget(info_lbl, 1)
            v_lay.addLayout(top_lay)

            bot_lay = QHBoxLayout()
            bot_lay.setContentsMargins(20, 0, 0, 0)
            bot_lay.setSpacing(4)
            target_lbl = QLabel(t_lbl, row)
            target_lbl.setObjectName("axisRefTarget")
            target_lbl.setWordWrap(False)
            target_lbl.setToolTip(f"目标曲线：{t_lbl}")
            bot_lay.addWidget(target_lbl, 1)

            btn_edit = QToolButton(row)
            btn_edit.setObjectName("axisRefActionBtn")
            btn_edit.setText("编辑")
            btn_edit.setFixedHeight(20)
            btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_edit.setToolTip("编辑参考线的数值、标签、颜色或目标曲线")
            btn_edit.clicked.connect(lambda _c=False, i=rid: self.ref_line_edit_requested.emit(i))
            bot_lay.addWidget(btn_edit, 0)

            btn_del = QToolButton(row)
            btn_del.setObjectName("axisRefDangerBtn")
            btn_del.setText("删除")
            btn_del.setFixedHeight(20)
            btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_del.setToolTip("删除此参考线（可在通知栏一键撤销）")
            btn_del.clicked.connect(lambda _c=False, i=rid: self.ref_line_delete_requested.emit(i))
            bot_lay.addWidget(btn_del, 0)
            v_lay.addLayout(bot_lay)

            self._ref_list_lay.addWidget(row)

    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def set_collapsed(self, collapsed: bool, *, emit: bool = False) -> None:
        flag = bool(collapsed)
        if flag == self._collapsed:
            return
        self._collapsed = flag
        self._tab_bar.setVisible(not flag)
        self._scroll.setVisible(not flag)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed if flag else QSizePolicy.Policy.Preferred,
        )
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if flag else "chevron-down", size=15)
        )
        if emit:
            self.collapse_toggled.emit(flag)

    def _on_x_mode_clicked(self, mode: str) -> None:
        if self._guard:
            return
        self.set_state(x_mode=mode)
        self.x_mode_changed.emit(mode)

    def _on_time_combo_changed(self, index: int) -> None:
        if self._guard:
            return
        val = self.combo_time.itemData(index)
        if val:
            self.time_format_changed.emit(str(val))

    def _on_x_signal_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_x_signal.itemData(index) or "")
        if val:
            self.xy_signal_changed.emit(val)

    def _on_y_signal_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_y_signal.itemData(index) or "")
        if val:
            self.xy_y_signal_changed.emit(val)

    def _on_xy_align_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_xy_align.itemData(index) or "zoh")
        self.xy_align_changed.emit(val)

    def _on_xy_style_changed(self, index: int) -> None:
        if self._guard:
            return
        val = str(self.combo_xy_style.itemData(index) or "scatter")
        self.xy_style_changed.emit(val)

    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self._refresh_tab_labels()
        self.btn_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._collapsed else "chevron-down", size=15)
        )
        self.setStyleSheet(
            f"QFrame#axisViewPanel, QFrame#axisTabBar, QScrollArea#axisViewScroll, QWidget#axisViewBody "
            f"{{ background: {pal.surface}; border: none; }}"
            f"QFrame#axisViewPanel {{ border-top: 1px solid {pal.border}; }}"
            f"QLabel#drawerSectionTitle {{ color: {pal.text_muted}; font-size: 11px; "
            f"font-weight: 700; letter-spacing: 0.4px; }}"
            f"QLabel#styleFieldLabel {{ color: {pal.text_secondary}; font-size: 12px; }}"
            f"QLabel#axisRefEmpty {{ color: {pal.text_muted}; font-size: 11px; padding: 4px 0px; }}"
            f"QFrame#axisRefRow {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 5px; }}"
            f"QLabel#axisRefText {{ color: {pal.text_primary}; font-size: 11px; font-weight: 500; }}"
            f"QLabel#axisRefTarget {{ color: {pal.text_muted}; font-size: 10.5px; }}"
            f"QToolButton#axisRefActionBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 4px; font-size: 10.5px; padding: 0px 6px; }}"
            f"QToolButton#axisRefActionBtn:hover {{ color: {pal.text_primary}; border-color: {pal.border_hover}; "
            f"background: {pal.hover}; }}"
            f"QToolButton#axisRefDangerBtn {{ background: transparent; color: {pal.error}; "
            f"border: 1px solid {pal.border}; border-radius: 4px; font-size: 10.5px; padding: 0px 6px; }}"
            f"QToolButton#axisRefDangerBtn:hover {{ background: {pal.error}; color: #FFFFFF; "
            f"border-color: {pal.error}; }}"
            f"QFrame#paletteApplyBar {{ background: {pal.accent_soft_bg}; "
            f"border: 1px solid {pal.accent_soft_border}; border-radius: 5px; }}"
            f"QFrame#drawerDivider {{ background: {pal.border}; border: none; }}"
            f"QFrame#styleSegGroup {{ background: {pal.surface_header}; border: 1px solid {pal.border}; "
            f"border-radius: 6px; }}"
            f"QToolButton#styleSegBtn {{ background: transparent; color: {pal.text_secondary}; "
            f"border: none; border-radius: 4px; font-size: 11.5px; font-weight: 500; }}"
            f"QToolButton#styleSegBtn:hover {{ color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QToolButton#styleSegBtn:checked {{ background: {pal.surface}; color: {pal.accent}; "
            f"border: 1px solid {pal.border}; font-weight: 600; }}"
            f"QToolButton#styleCustomColorBtn {{ background: {pal.control}; color: {pal.text_secondary}; "
            f"border: 1px solid {pal.border}; border-radius: 5px; font-size: 11px; padding: 0px 8px; }}"
            f"QToolButton#styleCustomColorBtn:hover {{ border-color: {pal.border_hover}; "
            f"color: {pal.text_primary}; background: {pal.hover}; }}"
            f"QComboBox#styleTargetCombo, QComboBox#styleTimeCombo {{ min-width: 0px; }}"
        )
        self._populate_axis_palettes()
