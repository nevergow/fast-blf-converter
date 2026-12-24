#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step 18：基于 ``PlotSession`` 的预览窗口（``gui/plot_view.py``）。

设计要点（与 ``docs/INTERFACE.md`` §1.4 / §5 第 17–20 条一一对应）：

* **唯一数据通道**：窗口持有 ``fast_blf_core.PlotSession``。可见窗口的数据只在
  "窗口变化"时调用一次 ``session.view(t0, t1, width_px)``，返回的数组缓存在
  :class:`PlotCanvas` 里；``paintEvent`` 只读缓存，**绝不访问内核**。
* **恒定绘制量**：``view()`` 每信号最多返回 ``width_px`` 个桶；画布再把桶几何
  缓存成 ``QPainterPath`` / ``QPolygonF``，十字线和图例高亮只触发 ``update()``。
  因此单帧成本是 O(可见信号 × 画布宽度)，与文件里有多少采样点无关。
* **粗粒度交互**：滚轮 / 拖动期间用 ``width_px=400`` 取数，松手 / 停手后用实际
  像素宽度再取一次精化；模式切换和时间口径切换是纯布局 / 纯显示层变化，不取数。
* **三种显示模式**：车道（默认）/ 多 Y 轴叠加 / 单 Y 轴。
* **每信号样式**：颜色（QColorDialog）、线型（折线 / 阶梯 / 散点）、可见性。
* **单复选框全选**：面板顶部只有一个三态 ``QCheckBox``，没有"全选/全不选/反选"
  三个按钮；三态口径 = 全部信号行（与名字过滤无关）。
* **缓存超额**：不弹模态错误框；在窗口内显示红色内联横幅 + 三个动作按钮。

本模块不 import ``fast_blf_core``：会话对象由 ``gui/main.py`` 的 Worker 线程创建
后注入，保证打开会话 / 建缓存都不在 GUI 线程里阻塞。
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import (
    QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QDoubleValidator, QDrag, QFont, QFontMetrics, QIcon,
    QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
    QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTabWidget, QToolButton, QToolTip,
    QVBoxLayout, QWidget,
)

try:
    import computed_expr  # type: ignore
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
    import palettes as color_palettes  # type: ignore
    import plot_enum  # type: ignore
    import plot_format  # type: ignore
    from plot_refinement import LatestViewRefiner  # type: ignore
    import plot_render_buffer  # type: ignore
    import plot_clipboard  # type: ignore
    import plot_color_actions  # type: ignore
    import plot_lane_heights  # type: ignore
    import plot_lane_popup  # type: ignore
    import plot_resolution  # type: ignore
    import plot_transport  # type: ignore
    import plot_viewport  # type: ignore
    import plot_session_range  # type: ignore
    import plot_signal_menu  # type: ignore
    import plot_y_range  # type: ignore
    from plot_live_readouts import LiveReadoutPanel  # type: ignore
    from plot_enum_query import EnumSampleQuery  # type: ignore
    import theme_loader  # type: ignore
    import theme_tokens  # type: ignore
    import view_tabs  # type: ignore
except ImportError:
    from gui import computed_expr  # type: ignore
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore
    from gui import palettes as color_palettes  # type: ignore
    from gui import plot_enum  # type: ignore
    from gui import plot_format  # type: ignore
    from gui.plot_refinement import LatestViewRefiner  # type: ignore
    from gui import plot_render_buffer  # type: ignore
    from gui import plot_clipboard  # type: ignore
    from gui import plot_color_actions  # type: ignore
    from gui import plot_lane_heights  # type: ignore
    from gui import plot_lane_popup  # type: ignore
    from gui import plot_resolution  # type: ignore
    from gui import plot_transport  # type: ignore
    from gui import plot_viewport  # type: ignore
    from gui import plot_session_range  # type: ignore
    from gui import plot_signal_menu  # type: ignore
    from gui import plot_y_range  # type: ignore
    from gui.plot_live_readouts import LiveReadoutPanel  # type: ignore
    from gui.plot_enum_query import EnumSampleQuery  # type: ignore
    from gui import theme_loader  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui import view_tabs  # type: ignore

try:
    from plot_format import (  # type: ignore
        AXIS_WIDTH,
        COARSE_WIDTH,
        COMMON_UNIT_SUGGESTIONS,
        DISPLAY_MODES,
        LANE_HEADER_H,
        LANE_LEFT,
        LANE_MIN_HEIGHT,
        MAX_FETCH_WIDTH,
        LANE_PAD_BOTTOM,
        LANE_PAD_TOP,
        LINE_STYLES,
        LINE_STYLE_LABELS,
        MEAN_ALPHA,
        MIN_SPAN_RATIO,
        PALETTE,
        PLOT_BOTTOM,
        PLOT_TOP,
        REF_PEN_STYLES,
        SIGNAL_DRAG_MIME,
        TICK_COUNT,
        TIME_FORMAT_CHOICES,
        WORKSPACE_DEFAULT_MAX_VISIBLE,
        ReferenceLine,
        SeriesCache,
        SeriesStyle,
        _ABS_RE,
        _COLOR_DOT_ICON_CACHE,
        _LEGACY_DEFAULT_PALETTES,
        _abs_datetime,
        _allowed_keys_from_selection,
        _color_dot_icon,
        _finite,
        _fmt_legend_val,
        _fmt_mib,
        _fmt_num,
        _fmt_points,
        _fmt_readout,
        _format_delta_time,
        _lookup_enum_label,
        _nice_step,
        _nice_ticks,
        _qt_pen_style,
        _remap_theme_color,
        _safe_range,
        _scaled_font,
        _series_key,
        _settings_path,
        format_axis_time,
        format_tick_time,
        is_trackpad_wheel_event,
        load_view_settings,
        save_view_settings,
        series_color,
        series_color_and_pen,
        wheel_zoom_delta,
    )
except ImportError:
    from gui.plot_format import (  # type: ignore
        AXIS_WIDTH,
        COARSE_WIDTH,
        COMMON_UNIT_SUGGESTIONS,
        DISPLAY_MODES,
        LANE_HEADER_H,
        LANE_LEFT,
        LANE_MIN_HEIGHT,
        MAX_FETCH_WIDTH,
        LANE_PAD_BOTTOM,
        LANE_PAD_TOP,
        LINE_STYLES,
        LINE_STYLE_LABELS,
        MEAN_ALPHA,
        MIN_SPAN_RATIO,
        PALETTE,
        PLOT_BOTTOM,
        PLOT_TOP,
        REF_PEN_STYLES,
        SIGNAL_DRAG_MIME,
        TICK_COUNT,
        TIME_FORMAT_CHOICES,
        WORKSPACE_DEFAULT_MAX_VISIBLE,
        ReferenceLine,
        SeriesCache,
        SeriesStyle,
        _ABS_RE,
        _COLOR_DOT_ICON_CACHE,
        _LEGACY_DEFAULT_PALETTES,
        _abs_datetime,
        _allowed_keys_from_selection,
        _color_dot_icon,
        _finite,
        _fmt_legend_val,
        _fmt_mib,
        _fmt_num,
        _fmt_points,
        _fmt_readout,
        _format_delta_time,
        _lookup_enum_label,
        _nice_step,
        _nice_ticks,
        _qt_pen_style,
        _remap_theme_color,
        _safe_range,
        _scaled_font,
        _series_key,
        _settings_path,
        format_axis_time,
        format_tick_time,
        is_trackpad_wheel_event,
        load_view_settings,
        save_view_settings,
        series_color,
        series_color_and_pen,
        wheel_zoom_delta,
    )

try:
    from plot_axis_panel import (  # type: ignore
        AxisViewPanel,
        _RefLineRow,
    )
    from plot_dialogs import (  # type: ignore
        CurveColorPickerDialog,
        ReferenceLineDialog,
        SignalDisplayDialog,
        _ColorTileButton,
    )
    from plot_minimap import (  # type: ignore
        CursorFloatStrip,
        MinimapScrubber,
        PlotScrollArea,
        SignalChipStrip,
    )
    from plot_view_panel_window import ViewRefFloatingWindow  # type: ignore
    from plot_pickers import (  # type: ignore
        AddSignalsWorker,
        ExportProgressDialog,
        LoadedSignalsPickerDialog,
        LoadedSignalsQuickPicker,
        _csv_timestamp_header,
        _fmt_byte_size,
        _format_csv_timestamp,
    )
    from plot_readout_panels import (  # type: ignore
        CursorReadoutDrawer,
        _CursorReadoutRow,
        _DockInspectorDrawer,
        _FallbackSlideDrawer,
        _create_slide_drawer,
    )
    from plot_selected_list import (  # type: ignore
        _SEL_BASE_TIP_ROLE,
        _SEL_COLOR_ROLE,
        _SEL_COMPUTED_ROLE,
        _SEL_CTX_ROLE,
        _SEL_GROUP_COLOR_ROLE,
        _SEL_GROUP_ROLE,
        _SEL_KEY_ROLE,
        _SEL_LINE_STYLE_ROLE,
        _SEL_LOADING_ROLE,
        _SEL_MISSING_REASON_ROLE,
        _SEL_NAME_ROLE,
        _SEL_PENDING_ROLE,
        _SEL_UNIT_ROLE,
        _SEL_VAL_ROLE,
        _SEL_VIS_ROLE,
        _SelectedSignalDelegate,
        _SelectedSignalList,
    )
    from plot_selected_panel import SelectedSignalsPanel  # type: ignore
    from plot_signal_panel import (  # type: ignore
        SignalPanel,
        SignalRow,
        TriStateCheckBox,
    )
    from plot_style_drawer import (  # type: ignore
        ChartStyleDrawer,
        CurveStylePopover,
    )
    from plot_xy import XyPlotCanvas  # type: ignore
except ImportError:
    from gui.plot_axis_panel import (  # type: ignore
        AxisViewPanel,
        _RefLineRow,
    )
    from gui.plot_dialogs import (  # type: ignore
        CurveColorPickerDialog,
        ReferenceLineDialog,
        SignalDisplayDialog,
        _ColorTileButton,
    )
    from gui.plot_minimap import (  # type: ignore
        CursorFloatStrip,
        MinimapScrubber,
        PlotScrollArea,
        SignalChipStrip,
    )
    from gui.plot_view_panel_window import ViewRefFloatingWindow  # type: ignore
    from gui.plot_pickers import (  # type: ignore
        AddSignalsWorker,
        ExportProgressDialog,
        LoadedSignalsPickerDialog,
        LoadedSignalsQuickPicker,
        _csv_timestamp_header,
        _fmt_byte_size,
        _format_csv_timestamp,
    )
    from gui.plot_readout_panels import (  # type: ignore
        CursorReadoutDrawer,
        _CursorReadoutRow,
        _DockInspectorDrawer,
        _FallbackSlideDrawer,
        _create_slide_drawer,
    )
    from gui.plot_selected_list import (  # type: ignore
        _SEL_BASE_TIP_ROLE,
        _SEL_COLOR_ROLE,
        _SEL_COMPUTED_ROLE,
        _SEL_CTX_ROLE,
        _SEL_GROUP_COLOR_ROLE,
        _SEL_GROUP_ROLE,
        _SEL_KEY_ROLE,
        _SEL_LINE_STYLE_ROLE,
        _SEL_LOADING_ROLE,
        _SEL_MISSING_REASON_ROLE,
        _SEL_NAME_ROLE,
        _SEL_PENDING_ROLE,
        _SEL_UNIT_ROLE,
        _SEL_VAL_ROLE,
        _SEL_VIS_ROLE,
        _SelectedSignalDelegate,
        _SelectedSignalList,
    )
    from gui.plot_selected_panel import SelectedSignalsPanel  # type: ignore
    from gui.plot_signal_panel import (  # type: ignore
        SignalPanel,
        SignalRow,
        TriStateCheckBox,
    )
    from gui.plot_style_drawer import (  # type: ignore
        ChartStyleDrawer,
        CurveStylePopover,
    )
    from gui.plot_xy import XyPlotCanvas  # type: ignore

try:
    import ui_kit  # type: ignore
except ImportError:
    try:
        from gui import ui_kit  # type: ignore
    except ImportError:
        ui_kit = None  # type: ignore

#: 关闭预览时若后台 ``add_signals`` 还没跑完，先脱离父对象并在这里保活，
#: 避免 QThread 在窗口销毁后被 C++ 析构（等待太久又会卡住关闭按钮）。
_ORPHAN_WORKERS: set = set()


# ---------------------------------------------------------------------------
# 控件：三态复选框（点击语义 = 用户要的"一个框搞定"）
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# 右侧信号面板：一个三态复选框 + 名字过滤 + 每行色块 / 线型 / 可见性
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 画布：纯自绘、只读缓存
# ---------------------------------------------------------------------------
class PlotCanvas(QWidget):
    """min/max 包络自绘控件（三种模式 / 滚轮缩放 / 拖动平移 / 框选放大 / 双击 FIT ALL）。"""

    view_refreshed = Signal()
    #: 固定读数条：光标处的 ``t`` 与各轴数值（只读缓存，不取数）。
    readout_changed = Signal(str)
    #: 结构化游标读数（供右侧 A/B 读数抽屉使用，只读缓存，不取数）。
    cursor_data_changed = Signal(dict)
    #: 视口范围变更信号：(full_t0, full_t1, view_t0, view_t1)（供 MinimapScrubber 同步）。
    viewport_changed = Signal(float, float, float, float)
    #: 车道/曲线左键点击选中信号（仅点击无拖动且非 A/B 模式时触发）。
    series_clicked = Signal(str)
    #: 右键单击（未拖拽框选）请求画布快捷菜单，携带全局坐标。
    context_menu_requested = Signal(QPoint)
    #: v1.0 泳道内嵌顶条快捷动作（独奏 / 隐藏 / 曲线调参 / 改色）。
    lane_solo_requested = Signal(str)
    lane_hide_requested = Signal(str)
    lane_style_requested = Signal(str, QPoint)
    lane_color_requested = Signal(str)
    lane_heights_changed = Signal()
    lane_popup_requested = Signal(str, list)
    y_axis_clicked = Signal(object)

    def __init__(self, parent: QWidget | None = None, *,
                 time_format: str = "relative_s") -> None:
        super().__init__(parent)
        self.setObjectName("plotCanvas")
        self.setMouseTracking(True)
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAutoFillBackground(True)

        self._session = None
        self._enum_query = EnumSampleQuery(self)
        self._enum_query.changed.connect(self._enum_samples_ready)
        self._point_readouts = EnumSampleQuery(self)
        # Offscreen readouts refresh panels only; they cannot change painted lanes.
        self._point_readouts.changed.connect(self._emit_readout)
        self._enum_buckets = plot_enum.AggregateEnumBuckets()
        self._info: dict = {}
        self._config: dict = {}
        self._static_data: dict | None = None
        self._signal_meta: dict[str, dict] = {}
        self._keys: list[str] = []
        self._stats: dict[str, dict] = {}
        self._styles: dict[str, SeriesStyle] = {}
        self._visible: dict[str, bool] = {}
        self._active_keys: set[str] = set()
        self._cache: dict[str, SeriesCache] = {}
        #: 跨标签页视窗桶缓存：key -> (vp_sig, SeriesCache)，切回已访问标签页时命中则 0 次 FFI 秒画
        self._tab_cache_store: dict[str, tuple[tuple, SeriesCache]] = {}
        self._viewport_requested: set[str] = set()
        self._full_render = False
        self._screenshot_mode = False
        self._viewport_timer = QTimer(self)
        self._viewport_timer.setSingleShot(True)
        self._viewport_timer.timeout.connect(self._sync_viewport_scope)

        self._time_format = time_format or "relative_s"
        self._time_choices = list(TIME_FORMAT_CHOICES)
        self._t_min_str: str | None = None
        self._t_max_str: str | None = None
        self._raw_min = 0.0
        self._raw_max = 1.0
        self._full: list[float] = [0.0, 1.0]
        self._view: list[float] = [0.0, 1.0]
        self._mode = "lanes"
        self._palette_id: str = color_palettes.DEFAULT_PALETTE_ID
        self._show_mean = True
        self._empty_message = "无可见信号 · 请在右侧面板勾选要查看的信号"

        self._hover_t: float | None = None
        self._hover_pos: QPointF | None = None
        self._drag_anchor: QPointF | None = None
        self._drag_moved: bool = False
        self._drag_view = [0.0, 1.0]
        self._plot_rect = QRectF()
        self._last_sticky_top: float = 0.0
        # B：框选状态（与平移 anchor 互斥；框选期间绝不动 _view）。
        self._select_anchor: QPointF | None = None
        self._select_pos: QPointF | None = None
        # A / D：Y 轴覆盖范围（key = series key）。只影响布局，不触发取数。
        self._y_override: dict[str, tuple[float, float]] = {}
        # 按信号异常值剔除配置（key -> {mode, min, max, threshold, removed, kept, lo, hi}）
        self._outlier_filters: dict[str, dict] = {}
        self._static_data_raw: dict | None = None
        # v0.9.1：平行判定参考线 & Common Axis 共轴分组（方案 A：无冲突融入 4 种模式）
        self._ref_lines: list[ReferenceLine] = []
        self._ref_lines_version: int = 0
        self._axis_groups: dict[str, list[str]] = {}
        # v0.11：按信号自定义显示单位与小数位数（仅显示覆盖，不做数值换算）
        self._unit_overrides: dict[str, str] = {}
        self._decimals_overrides: dict[str, int] = {}
        self._last_context_pos: QPointF | None = None
        self._lane_group_rects_cache: tuple[int, list[tuple[str, list[str], QRectF, bool]]] | None = None
        self._lane_action_rects: list[tuple[str, str, QRectF]] = []
        self._lane_heights = plot_lane_heights.LaneHeightState()
        self._unit_lane_heights = plot_lane_heights.LaneHeightState()
        self._dragging_lane_sep: tuple[str, int, float, list[str], list[float]] | None = None
        # E：读数条最后一次光标时间（鼠标离开后保留）。
        self._readout_t: float | None = None
        self._readout_extras: tuple[str, ...] = ()
        self._external_hover = False
        # F：高亮曲线、选中曲线、单游尺 C、A/B 双游标（纯拖拽）、撤销/重做历史栈与离屏静态缓存。
        self._highlight_key: str = ""
        self._selected_key: str | None = None
        self._single_cursor_enabled: bool = False
        self._cursor_c: float | None = None
        self._ab_enabled: bool = False
        self._cursor_a: float | None = None
        self._cursor_b: float | None = None
        self._ab_next_is_a: bool = True
        self._dragging_cursor: str | None = None
        self._hovered_cursor: str | None = None
        self._streaming_active: bool = False
        self._zoom_undo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []
        self._zoom_redo: list[tuple[list[float], dict[str, tuple[float, float]]]] = []
        self._last_wheel_undo_ts: float = 0.0

        self._geometry: dict[str, dict] = {}
        self._multi_axes_cache: tuple[int, list[dict], dict[str, int]] | None = None
        self._lane_rects_cache: tuple[int, list[tuple[str, QRectF]]] | None = None
        self._unit_lane_rects_cache: tuple[int, list[tuple[str, list[str], QRectF]]] | None = None
        self._backing_pixmap: QPixmap | None = None
        self._backing_key: tuple | None = None
        self._backing_builds = 0
        self._backing_hits = 0
        self._data_version = 0
        self._layout_version = 0
        self._last_canvas_width: int = 0
        self._last_container_width: int = 0
        self._suppress_resize_refine: bool = False
        self._resize_deferred: bool = False
        self._deferred_resize_pending: bool = False
        self._deferred_start_width: int = 0
        self._last_fetch_width = 0
        self._view_call_count = 0
        self._last_error: str | None = None

        self._refine_timer = QTimer(self)
        self._refine_timer.setSingleShot(True)
        self._refine_timer.timeout.connect(self._refine_now)
        self._refiner = LatestViewRefiner(self)
        self._refiner.ready.connect(self._on_refined_view)
        self._coarse = False

        self._unsuppress_resize_timer = QTimer(self)
        self._unsuppress_resize_timer.setSingleShot(True)
        self._unsuppress_resize_timer.timeout.connect(self._clear_resize_refine_suppression)

        # 16ms 帧对齐节流：高频滚轮/拖拽期间合并为单次粗粒度 view()
        self._pan_timer = QTimer(self)
        self._pan_timer.setSingleShot(True)
        self._pan_timer.setInterval(16)
        self._pan_timer.timeout.connect(self._flush_pending_coarse_fetch)
        self._pending_coarse_fetch = False

    # ----------------------------------------------------------- 属性 ----
    @property
    def view_call_count(self) -> int:
        """``session.view()`` 调用次数（自检用来证明切模式 / 切口径不取数）。"""
        return self._view_call_count + self._refiner.started

    @property
    def session(self):
        return self._session

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def time_format(self) -> str:
        return self._time_format

    def keys(self) -> list[str]:
        return list(self._keys)

    def visible_keys(self) -> list[str]:
        return [key for key in self._keys if self._visible.get(key)]

    def is_key_visible(self, key: str) -> bool:
        return bool(self._visible.get(key, False))

    def set_key_visible(self, key: str, visible: bool) -> None:
        self.set_series_visible(key, bool(visible))

    def active_keys(self) -> list[str]:
        return [key for key in self._keys if key in self._active_keys]

    def visible_count(self) -> int:
        return len(self.visible_keys())

    def all_visible(self) -> bool:
        return bool(self._keys) and all(self._visible.get(key) for key in self._keys)

    def any_visible(self) -> bool:
        return any(self._visible.get(key) for key in self._keys)

    def style(self, key: str) -> SeriesStyle:
        return self._styles.get(key) or SeriesStyle(series_color(self._keys.index(key)
                                                                 if key in self._keys else 0))

    def stats(self, key: str) -> dict:
        return self._stats.get(key) or {}

    def selected_key(self) -> str | None:
        return self._selected_key

    def set_selected_key(self, key: str | None) -> None:
        cleaned = str(key) if key else None
        if cleaned is not None and cleaned not in self._keys:
            cleaned = None
        if cleaned != self._selected_key:
            self._selected_key = cleaned
            self._backing_pixmap = None
            self.update()

    def set_empty_message(self, text: str) -> None:
        self._empty_message = str(text or "")
        self.update()

    def clear_data(self) -> None:
        """清空当前会话数据与缓存（保留模式/时间口径偏好）。"""
        self._refine_timer.stop()
        self._pan_timer.stop()
        self._pending_coarse_fetch = False
        self._coarse = False
        self.close_session()
        self._static_data = None
        self._info = {}
        self._config = {}
        self._signal_meta.clear()
        self._keys.clear()
        self._stats.clear()
        self._styles.clear()
        self._visible.clear()
        self._active_keys.clear()
        self._tab_cache_store.clear()
        self._cache.clear()
        self._geometry.clear()
        self._y_override.clear()
        self._selected_key = None
        self._highlight_key = ""
        self._cursor_c = None
        self._cursor_a = None
        self._cursor_b = None
        self._ab_next_is_a = True
        self._dragging_cursor = None
        self._hovered_cursor = None
        self._dragging_lane_sep = None
        self._lane_heights.reset_equal()
        self._unit_lane_heights.reset_equal()
        self._streaming_active = False
        self._hover_t = None
        self._hover_pos = None
        self._readout_t = None
        self._readout_extras = ()
        self._external_hover = False
        self._select_anchor = None
        self._select_pos = None
        self._zoom_undo.clear()
        self._zoom_redo.clear()
        self._full = [0.0, 1.0]
        self._view = [0.0, 1.0]
        self._data_version += 1
        self._invalidate_layout()
        self._update_min_height()
        self._emit_viewport()
        self._publish_readout()

    def is_full_view(self) -> bool:
        full_span = self._full[1] - self._full[0]
        if not (math.isfinite(full_span) and full_span > 1e-12):
            return True
        view_span = self._view[1] - self._view[0]
        return view_span >= full_span * 0.995

    def overview_series(self, max_series: int = 3) -> list[dict]:
        """提取前 ``max_series`` 条可见信号的轻量化概览波形（供 MinimapScrubber 绘制）。"""
        items: list[dict] = []
        for key in self.visible_keys()[:max(1, int(max_series))]:
            cache = self._cache.get(key)
            if cache is None or not cache.times:
                continue
            lo, hi = _safe_range(*self._y_range(key))
            items.append({
                "key": key,
                "color": self.style(key).color,
                "times": cache.times,
                "mins": cache.mins,
                "maxs": cache.maxs,
                "means": cache.means,
                "lo": lo,
                "hi": hi,
            })
        return items

    def _emit_viewport(self) -> None:
        try:
            self.viewport_changed.emit(
                float(self._full[0]), float(self._full[1]),
                float(self._view[0]), float(self._view[1]),
            )
        except RuntimeError:
            return

    # ---------------------------------------------- 会话 / 静态数据注入 ----
    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    *, allowed_keys: list[str] | None = None,
                    initial_keys: list[str] | None = None,
                    format_meta: dict | None = None,
                    styles: dict[str, SeriesStyle] | None = None,
                    settings: dict | None = None,
                    max_initial: int | None = 3) -> None:
        """注入 ``PlotSession`` 并完成首次取数（只在打开会话时调用）。"""
        self._cancel_refinement()
        self._session = session
        self._enum_query.set_source(getattr(session, "enum_samples", None))
        self._enum_buckets.set_data(None)
        self._static_data = None
        self._static_data_raw = None
        self._outlier_filters.clear()
        self._streaming_active = False
        self._info = dict(info or {})
        self._signal_meta = {str(item.get("key")): dict(item)
                             for item in (self._info.get("signals") or [])
                             if item.get("key")}
        # 注意：allowed_keys=[] 是显式“当前无允许信号”，不能当作缺省回退到全部信号。
        allowed = list(self._signal_meta.keys()) if allowed_keys is None else list(allowed_keys)
        allowed_set = set(allowed)
        info_order = [key for key in self._signal_meta if key in allowed_set]
        first = [str(key) for key in (initial_keys or []) if str(key) in allowed_set]
        first_set = set(first)
        self._keys = first + [key for key in info_order if key not in first_set]
        if not self._keys:
            self._keys = info_order
        self._stats = {str(item.get("key")): dict(item)
                       for item in (stats or []) if item.get("key")}
        if isinstance(settings, dict) and settings.get("palette_id"):
            self._palette_id = color_palettes.get_palette(str(settings.get("palette_id"))).id
        self._styles = dict(styles or {})
        for index, key in enumerate(self._keys):
            if key not in self._styles:
                col, pen = series_color_and_pen(index, self._palette_id)
                self._styles[key] = SeriesStyle(col, pen_style=pen)
        self._visible = {key: False for key in self._keys}
        self._active_keys = set(first)
        self._apply_format_meta(format_meta)
        self._apply_session_range(self._info)
        self._set_initial_visible(initial_keys or self._keys, max_initial=max_initial)
        self._y_override.clear()
        self._readout_t = None
        self._readout_extras = ()
        self._external_hover = False
        self._hover_t = self._hover_pos = None
        self._select_anchor = None
        self._select_pos = None
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._apply_settings_to_style(settings or {})
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)

    def set_static_data(self, data: dict | None, time_format: str | None = None,
                        settings: dict | None = None,
                        *, max_initial: int | None = 3) -> None:
        """静态回退通道（"不建缓存继续"）：一份一次性抽稀数据，不持有会话。"""
        self._cancel_refinement()
        self._session = None
        self._enum_query.set_source(None)
        self._point_readouts.set_source(None)
        self._viewport_timer.stop()
        self._viewport_requested.clear()
        self._static_data = dict(data or {})
        self._static_data_raw = {
            **self._static_data,
            "series": [dict(s) for s in (self._static_data.get("series") or [])],
        }
        self._outlier_filters.clear()
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._config = {}
        series = list(self._static_data.get("series") or [])
        self._signal_meta = {}
        self._keys = []
        for item in series:
            key = _series_key(item)
            self._keys.append(key)
            self._signal_meta[key] = plot_enum.series_metadata(key, item)
        self._stats = {}
        for key, item in zip(self._keys, series):
            vmin = item.get("vmin")
            vmax = item.get("vmax")
            mean_val = item.get("mean_all")
            if not (_finite(vmin) and _finite(vmax)):
                vals = [
                    float(v)
                    for arr in (item.get("min") or [], item.get("max") or [], item.get("v") or [])
                    for v in arr
                    if _finite(v)
                ]
                if vals:
                    vmin, vmax = min(vals), max(vals)
                    if not _finite(mean_val):
                        mean_val = sum(vals) / len(vals)
            cnt = int(item.get("count") or 0)
            if cnt <= 0 and (item.get("t") or []):
                cnt = len(item.get("t") or [])
            self._stats[key] = {
                "key": key, "count": cnt,
                "vmin": vmin, "vmax": vmax,
                "mean": mean_val, "first": item.get("first"),
                "last": item.get("last"),
            }
        if isinstance(settings, dict) and settings.get("palette_id"):
            self._palette_id = color_palettes.get_palette(str(settings.get("palette_id"))).id
        self._styles = {}
        for index, key in enumerate(self._keys):
            col, pen = series_color_and_pen(index, self._palette_id)
            self._styles[key] = SeriesStyle(col, pen_style=pen)
        self._visible = {key: False for key in self._keys}
        self._active_keys = set(self._keys)
        self._t_min_str = self._static_data.get("t_min_str")
        self._t_max_str = self._static_data.get("t_max_str")
        # 静态数据没有 session 的"unix 偏移"语义：t 数组已经是当前口径坐标。
        self._raw_min = 0.0
        self._raw_max = float(self._static_data.get("t_max") or 0.0)
        self._full = [float(self._static_data.get("t_min") or 0.0),
                      float(self._static_data.get("t_max") or 0.0)]
        if self._full[1] <= self._full[0]:
            self._full[1] = self._full[0] + 1.0
        self._set_initial_window()
        self._set_initial_visible(self._keys, max_initial=max_initial)
        self._y_override.clear()
        self._readout_t = None
        self._readout_extras = ()
        self._external_hover = False
        self._hover_t = self._hover_pos = None
        self._select_anchor = None
        self._select_pos = None
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._apply_settings_to_style(settings or {})
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)
        self.update()

    def update_streaming_data(self, data: dict | None, *,
                              time_format: str | None = None,
                              settings: dict | None = None) -> None:
        """后台建缓存期间增量更新预览曲线（低内存流式预览：保留用户颜色与游尺，不打断缩放）。"""
        if not isinstance(data, dict):
            return
        series = list(data.get("series") or [])
        if not series:
            return
        first_chunk = (not self._streaming_active) or (not self._keys)
        self._streaming_active = True
        self._cancel_refinement()
        self._session = None
        self._enum_query.set_source(None)
        self._point_readouts.set_source(None)
        self._viewport_timer.stop()
        self._viewport_requested.clear()
        if first_chunk:
            self._readout_t = self._hover_t = self._hover_pos = None
            self._readout_extras = ()
            self._external_hover = False
        self._static_data = dict(data)
        if time_format:
            self._time_format = str(time_format)

        old_styles = dict(self._styles)
        old_visible = dict(self._visible)
        was_full = first_chunk or self.is_full_view()

        new_keys: list[str] = []
        new_meta: dict[str, dict] = {}
        new_stats: dict[str, dict] = {}
        for index, item in enumerate(series):
            key = _series_key(item)
            if not key or key in new_meta:
                continue
            new_keys.append(key)
            new_meta[key] = plot_enum.series_metadata(key, item)
            vmin = item.get("vmin")
            vmax = item.get("vmax")
            if not (_finite(vmin) and _finite(vmax)):
                vals = [
                    float(v)
                    for arr in (item.get("min") or [], item.get("max") or [])
                    for v in arr
                    if _finite(v)
                ]
                if vals:
                    vmin, vmax = min(vals), max(vals)
            cnt = int(item.get("count") or len(item.get("t") or []))
            new_stats[key] = {
                "key": key,
                "count": cnt,
                "vmin": vmin,
                "vmax": vmax,
                "mean": item.get("mean_all"),
            }
            if key not in old_styles:
                col, pen = series_color_and_pen(index, self._palette_id)
                old_styles[key] = SeriesStyle(col, pen_style=pen)

        self._keys = new_keys
        self._signal_meta = new_meta
        self._stats = new_stats
        self._styles = {k: old_styles[k] for k in self._keys}
        self._visible = {k: old_visible.get(k, True) for k in self._keys}
        self._active_keys = set(self._keys)
        if data.get("t_min_str"):
            self._t_min_str = str(data.get("t_min_str"))
        if data.get("t_max_str"):
            self._t_max_str = str(data.get("t_max_str"))
        self._raw_min = float(data.get("raw_min") or 0.0)
        self._raw_max = float(data.get("raw_max") or 0.0)
        t_min = float(data.get("t_min") or 0.0)
        t_max = float(data.get("t_max") or 0.0)
        if not (math.isfinite(t_min) and math.isfinite(t_max)):
            t_min, t_max = 0.0, 1.0
        if t_max <= t_min:
            t_max = t_min + 1.0
        self._full = [t_min, t_max]
        if was_full:
            self._view = [t_min, t_max]
            self._emit_viewport()
        else:
            self._prune_view()
        if first_chunk and settings:
            self._apply_settings_to_style(settings)
        self._cache.clear()
        self._geometry.clear()
        self._data_version += 1
        self._layout_version += 1
        self._update_min_height()
        self._request_view(self._actual_width(), force=True)
        self.update()

    def close_session(self) -> None:
        """关闭会话句柄（缓存文件保留，供下次 ``open_plot_session`` 命中）。"""
        session = self._session
        self._cancel_refinement()
        self._session = None
        self._enum_query.set_source(None)
        self._point_readouts.set_source(None)
        self._viewport_timer.stop()
        self._viewport_requested.clear()
        self._enum_buckets.set_data(None)
        if session is not None and self._has_visible_enum():
            self._hover_t = self._hover_pos = None
            self._emit_readout()
            self.update()
        self._tab_cache_store.clear()
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - 关闭阶段不允许把异常抛给 UI
                pass

    # ----------------------------------------------------------- 数据范围 ----
    def _apply_format_meta(self, meta: dict | None) -> None:
        meta = meta or {}
        self._raw_min = float(meta.get("raw_min") or 0.0)
        self._raw_max = float(meta.get("raw_max") or (self._raw_min + 1.0))
        self._t_min_str = meta.get("abs_min_str") or meta.get("t_min_str")
        self._t_max_str = meta.get("abs_max_str") or meta.get("t_max_str")

    def _apply_session_range(self, info: dict) -> None:
        t_min = float(info.get("t_min") or 0.0)
        t_max = float(info.get("t_max") or 0.0)
        if not (math.isfinite(t_min) and math.isfinite(t_max)):
            t_min, t_max = 0.0, 1.0
        if self._time_format == "unix_s":
            self._raw_min = t_min
            self._raw_max = t_max if t_max > t_min else t_min + 1.0
            self._full = [0.0, self._raw_max - self._raw_min]
            if info.get("t_min_str"):
                self._t_min_str = info.get("t_min_str")
                self._t_max_str = info.get("t_max_str")
        else:
            span = (t_max - t_min) if t_max > t_min else 1.0
            self._full = [0.0, span]
            if info.get("t_min_str"):
                self._t_min_str = info.get("t_min_str")
                self._t_max_str = info.get("t_max_str")
        if self._full[1] <= self._full[0]:
            self._full[1] = self._full[0] + 1.0
        self._zoom_undo.clear()
        self._zoom_redo.clear()
        self._cursor_c = None
        self._cursor_a = None
        self._cursor_b = None
        self._dragging_cursor = None
        self._hovered_cursor = None
        self._dragging_lane_sep = None
        self._lane_heights.reset_equal()
        self._unit_lane_heights.reset_equal()
        self._set_initial_window()

    def _set_initial_window(self) -> None:
        """E3：初始窗口 = 最前 2 秒（或全量 2%，取小者），绝不是全域。"""
        span = max(1e-12, self._full[1] - self._full[0])
        initial = min(2.0, span * 0.02)
        if not (initial > 0):
            initial = span
        self._view = [self._full[0], min(self._full[1], self._full[0] + initial)]
        if self._view[1] <= self._view[0]:
            self._view = [self._full[0], self._full[1]]
        self._emit_viewport()

    def refresh_session_range(self, snapshot: dict | None, *,
                              format_changed: bool = False) -> bool:
        """会话数据范围变化后刷新适配范围/时间元数据，保留信号选择与显隐。

        ``snapshot`` 来自 ``plot_session_range.snapshot_session_range``：
        ``{"info": time_bounds(), "format_meta": {...}}``。只更新范围相关字段并重取当前视口，
        不调用 ``_set_initial_window``、不重建会话、不清空 ``_keys/_visible`` 的键集合。
        """
        if self._session is None or not isinstance(snapshot, dict):
            return False
        info = snapshot.get("info") or {}
        try:
            t_min = float(info.get("t_min"))
            t_max = float(info.get("t_max"))
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(t_min) and math.isfinite(t_max)):
            return False
        old_full = (float(self._full[0]), float(self._full[1]))
        was_full = self.is_full_view()
        meta = snapshot.get("format_meta")
        if isinstance(meta, dict) and meta:
            self._apply_format_meta(meta)
        if self._time_format == "unix_s":
            self._raw_min = t_min
            self._raw_max = t_max if t_max > t_min else t_min + 1.0
            self._full = [0.0, self._raw_max - self._raw_min]
        else:
            span = (t_max - t_min) if t_max > t_min else 1.0
            self._full = [0.0, span]
            if self._raw_max <= self._raw_min:
                self._raw_max = self._raw_min + span
        if info.get("t_min_str"):
            self._t_min_str = info.get("t_min_str")
            self._t_max_str = info.get("t_max_str")
        if self._full[1] <= self._full[0]:
            self._full[1] = self._full[0] + 1.0
        full_span = self._full[1] - self._full[0]
        view_span = self._view[1] - self._view[0]
        if (was_full or format_changed
                or not (math.isfinite(view_span) and 0 < view_span < full_span)):
            self._view = [self._full[0], self._full[1]]
        else:
            start = min(max(self._view[0], self._full[0]), self._full[1] - view_span)
            self._view = [start, start + view_span]
        if old_full != (self._full[0], self._full[1]) or format_changed:
            self._zoom_undo.clear()
            self._zoom_redo.clear()
            self._cursor_a = None
            self._cursor_b = None
            self._cursor_c = None
            self._dragging_cursor = None
            self._hovered_cursor = None
        self._enum_query.invalidate()
        self._reset_point_readouts()
        self._invalidate_layout()
        self._emit_viewport()
        coarse = bool(self._coarse)
        self._request_view(self._coarse_width() if coarse else self._actual_width(), force=True)
        if coarse:
            self._schedule_refine(40)
        self._publish_readout()
        self.update()
        return True

    def _set_initial_visible(self, ordered_keys: list[str], *,
                             max_initial: int | None = 3) -> None:
        """设置首屏可见信号：``max_initial=None`` 时全部显示，否则按顺序取前 ``max_initial`` 条。"""
        chosen: list[str] = []
        limit = None if max_initial is None else max(1, int(max_initial))
        for key in ordered_keys:
            if key in self._keys and key not in chosen:
                chosen.append(key)
            if limit is not None and len(chosen) >= limit:
                break
        for key in self._keys:
            self._visible[key] = key in chosen

    def _apply_settings_to_style(self, settings: dict) -> None:
        if not isinstance(settings, dict):
            return
        pal_id = settings.get("palette_id")
        if isinstance(pal_id, str) and pal_id.strip():
            self._palette_id = color_palettes.get_palette(pal_id).id
        mode = settings.get("mode")
        if isinstance(mode, str) and mode in {value for _label, value in DISPLAY_MODES}:
            self._mode = mode
        styles = settings.get("styles")
        if isinstance(styles, dict):
            for key, value in styles.items():
                if key not in self._styles:
                    continue
                if isinstance(value, str) and value in LINE_STYLE_LABELS:
                    self._styles[key].line_style = value
                    continue
                if not isinstance(value, dict):
                    continue
                color = value.get("color")
                line = value.get("line") or value.get("line_style")
                pen = value.get("pen") or value.get("pen_style")
                lw = value.get("line_width")
                is_custom = bool(value.get("custom", False))
                if isinstance(color, str) and QColor(color).isValid():
                    self._styles[key].custom_color = is_custom
                    self._styles[key].color = color if is_custom else _remap_theme_color(color)
                if isinstance(line, str) and line in LINE_STYLE_LABELS:
                    self._styles[key].line_style = line
                if isinstance(pen, str) and pen in color_palettes.PEN_STYLE_LABELS:
                    self._styles[key].pen_style = pen
                if isinstance(lw, (int, float)) and not isinstance(lw, bool) and math.isfinite(float(lw)):
                    self._styles[key].line_width = max(0.5, min(6.0, float(lw)))
        line_widths = settings.get("line_widths")
        if isinstance(line_widths, dict):
            for key, lw in line_widths.items():
                if key not in self._styles:
                    continue
                if isinstance(lw, (int, float)) and not isinstance(lw, bool) and math.isfinite(float(lw)):
                    self._styles[key].line_width = max(0.5, min(6.0, float(lw)))
        visible = settings.get("visible")
        order = settings.get("order")
        if isinstance(visible, list):
            wanted = {str(key) for key in visible}
            known = set(wanted)
            if isinstance(order, list):
                known.update(str(key) for key in order)
            # 只覆盖预设里出现过的 key；用户换了勾选后新增的 key 保留 E4 的初始可见性。
            for key in self._keys:
                if key in known:
                    self._visible[key] = key in wanted
        if isinstance(order, list):
            ordered = [str(key) for key in order if str(key) in self._keys]
            existing = set(ordered)
            self._keys = ordered + [key for key in self._keys if key not in existing]

    # ----------------------------------------------------------- 取数 ----
    def _actual_width(self) -> int:
        return self.waveform_pixel_budget()

    def waveform_pixel_budget(self) -> int:
        return plot_resolution.pixel_budget(self._time_rect().width(), self.devicePixelRatioF())

    def _coarse_width(self) -> int:
        return min(COARSE_WIDTH, self._actual_width())

    def _display_range(self) -> tuple[float, float]:
        offset = self.display_time_offset()
        return self._view[0] + offset, self._view[1] + offset

    def display_time_offset(self) -> float:
        return self._raw_min if self._time_format == "unix_s" else 0.0

    def _view_cache_sig(self, width_px: int) -> tuple:
        t0, t1 = self._display_range()
        return (round(float(t0), 9), round(float(t1), 9), max(1, int(width_px)), str(self._time_format))

    def restore_or_request_view(self) -> None:
        """切页专用取数：若全部当前可见信号均命中跨标签页同视窗桶缓存，直接零 FFI 秒画，否则正常取数。"""
        if self._session is None:
            self.request_view(coarse=False)
            return
        self._cancel_refinement()
        width_px = max(1, int(self._actual_width()))
        vis_active = self._waveform_query_keys()
        if not vis_active:
            self._cache = {}
            self._viewport_requested.clear()
            self._reset_point_readouts()
            self._geometry.clear()
            self._backing_pixmap = None
            self._publish_readout()
            self.update()
            return
        t0_r, t1_r, w_cur, tf_cur = self._view_cache_sig(width_px)
        restored: dict[str, SeriesCache] = {}
        for k in vis_active:
            hit = self._tab_cache_store.get(k)
            if hit is None:
                self.request_view(coarse=False)
                return
            ht0, ht1, hw, htf = hit[0]
            # 同一时间窗口与口径，且像素宽度差在滚动条宽度（≤24px）以内即直接复用缓存桶
            if ht0 != t0_r or ht1 != t1_r or htf != tf_cur or abs(hw - w_cur) > 24:
                self.request_view(coarse=False)
                return
            if hit[1] is not None:
                restored[k] = hit[1]
        self._last_fetch_width = width_px
        self._cache = restored
        self._viewport_requested = set(vis_active)
        self._reset_point_readouts()
        self._data_version += 1
        self._geometry.clear()
        self._layout_version += 1
        self._backing_pixmap = None
        self.view_refreshed.emit()
        self._publish_readout()
        self.update()

    def request_view(self, *, coarse: bool = False) -> None:
        """请求一次取数（仅窗口变化 / 新信号加载后调用，不在 paintEvent 里）。"""
        width = self._coarse_width() if coarse else self._actual_width()
        self._request_view(width, force=True)

    def _request_view(self, width_px: int, *, force: bool = False) -> None:
        width_px = max(1, int(width_px))
        self._refiner.invalidate()
        if width_px >= self._actual_width():
            self._refine_timer.stop()
            self._coarse = False
        self._last_fetch_width = width_px
        if self._session is not None:
            t0, t1 = self._display_range()
            keys = self._waveform_query_keys()
            scope = keys if set(keys) != self._active_keys else None
            try:
                result = plot_viewport.query_view(self._session, float(t0), float(t1), width_px, scope)
            except Exception as exc:  # noqa: BLE001 - 视图失败不能打断窗口
                self._last_error = f"{type(exc).__name__}: {exc}"
                result = {}
            self._view_call_count += 1
            self._apply_session_view(result, width_px, keys)
            return
        elif self._static_data is not None:
            self._enum_buckets.set_data(self._static_data)
            self._cache = self._cache_from_static()
        else:
            self._cache = {}
        self._view_data_changed()

    def _apply_session_view(self, result: dict, width_px: int, keys) -> None:
        self._last_fetch_width = width_px
        self._cache = self._cache_from_view(result)
        self._viewport_requested = set(keys) if result else set()
        self._reset_point_readouts()
        vp_sig = self._view_cache_sig(width_px)
        for k in keys:
            self._tab_cache_store[k] = (vp_sig, self._cache.get(k))
        for k, sc in self._cache.items():
            self._tab_cache_store[k] = (vp_sig, sc)
        if len(self._tab_cache_store) > 512:
            active_set = set(self._cache.keys()) | set(self._active_keys)
            for k in list(self._tab_cache_store.keys()):
                if k not in active_set:
                    self._tab_cache_store.pop(k, None)
                    if len(self._tab_cache_store) <= 384:
                        break
        self._view_data_changed()

    def _view_data_changed(self) -> None:
        self._data_version += 1
        self._geometry.clear()
        self._layout_version += 1
        self._backing_pixmap = None
        self.view_refreshed.emit()
        self._publish_readout()
        self.update()

    def waveform_viewport_keys(self) -> list[str]:
        if self._full_render or not self._is_stacked_mode():
            return self.visible_keys()
        clip = plot_viewport.viewport_rect(self, self._find_scroll_area())
        if self._mode == "lanes":
            groups = [(keys, rect) for _, keys, rect, _ in self._lane_group_rects()]
        else:
            groups = [(keys, rect) for _, keys, rect in self._unit_lane_rects()]
        return plot_viewport.lane_keys(groups, clip)

    def _waveform_query_keys(self) -> list[str]:
        if self._session is None or not hasattr(self._session, "view_keys"):
            return [key for key in self.visible_keys() if key in self._active_keys]
        return [key for key in self.waveform_viewport_keys() if key in self._active_keys]

    def viewport_scrolled(self) -> None:
        """Called by the real scroll area after its viewport changes."""
        if self._session is not None and hasattr(self._session, "view_keys"):
            self._viewport_timer.start(0)
        self.update()

    def _sync_viewport_scope(self) -> None:
        if self._session is None or self._full_render:
            return
        needed = set(self._waveform_query_keys())
        if needed.difference(self._viewport_requested):
            self.restore_or_request_view()

    def _reset_point_readouts(self) -> None:
        if self._session is None or not hasattr(self._session, "view_keys"):
            self._point_readouts.set_source(None)
            return
        self._point_readouts.set_source(plot_viewport.point_sampler(
            self._session, self._display_range(), max(1, self._last_fetch_width),
            {key: self.style(key).line_style for key in self._keys}, self._sample_at_time,
        ))

    def full_window_caches(self) -> dict[str, SeriesCache]:
        """Exports still include every visible active signal, including offscreen lanes."""
        keys = [key for key in self.visible_keys() if key in self._active_keys]
        cached = [self._cache[key] for key in keys if key in self._cache]
        aligned = not cached or all(row.times is cached[0].times or row.times == cached[0].times
                                    for row in cached)
        signature = self._view_cache_sig(self._last_fetch_width)
        cached_signatures = [self._tab_cache_store.get(key, (None,))[0] for key in keys]
        same_window = all(sig is not None and sig[:2] == signature[:2] and sig[3] == signature[3]
                          for sig in cached_signatures)
        if self._session is None or (set(keys).issubset(self._viewport_requested) and aligned and same_window):
            return self._cache
        t0, t1 = self._display_range()
        result = plot_viewport.query_view(self._session, t0, t1, self._actual_width(), keys)
        self._view_call_count += 1
        return self._cache_from_view(result)

    def grab_full_waveform(self) -> QPixmap:
        cache = self._cache
        self._cache = self.full_window_caches()
        self._full_render = True
        self._geometry.clear()
        self._backing_pixmap = None
        try:
            return self.grab()
        finally:
            self._full_render = False
            self._cache = cache
            self._invalidate_layout()

    def _cache_from_view(self, result: dict) -> dict[str, SeriesCache]:
        # P0 修复：当会话口径为 unix_s 时，内核返回的 t 为绝对 Unix 秒，而画布内部 _view
        # 始终使用 [0, span] 相对秒空间，必须统一减去 _raw_min 避免波形与读数偏移到画布外。
        use_offset = (self._time_format == "unix_s" and self._raw_min != 0.0)
        offset = self._raw_min if use_offset else 0.0
        times = plot_transport.time_column(result.get("t"), offset)

        def _parse_anchor(raw) -> tuple[float, float] | None:
            if not raw or len(raw) < 2:
                return None
            try:
                at, av = float(raw[0]) - offset, float(raw[1])
            except (TypeError, ValueError):
                return None
            if math.isfinite(at) and math.isfinite(av):
                return (at, av)
            return None

        def _parse_gaps(raw) -> tuple[tuple[float, float], ...]:
            out: list[tuple[float, float]] = []
            for g in (raw or []):
                try:
                    ga, gb = float(g[0]) - offset, float(g[1]) - offset
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
                if not (math.isfinite(ga) and math.isfinite(gb)):
                    continue
                out.append((ga, gb) if ga <= gb else (gb, ga))
            return tuple(out)

        cache: dict[str, SeriesCache] = {}
        for item in (result.get("series") or []):
            key = str(item.get("key") or "")
            if not key:
                continue
            cache[key] = SeriesCache(
                key, times,
                plot_transport.numeric_column(item.get("min")),
                plot_transport.numeric_column(item.get("max")),
                plot_transport.numeric_column(item.get("mean")),
                left_anchor=_parse_anchor(item.get("left")),
                right_anchor=_parse_anchor(item.get("right")),
                gaps=_parse_gaps(item.get("gaps")),
            )
        return cache

    def _cache_from_static(self) -> dict[str, SeriesCache]:
        cache: dict[str, SeriesCache] = {}
        data = self._static_data or {}
        t0, t1 = self._view[0], self._view[1]
        for item in (data.get("series") or []):
            key = _series_key(item)
            times = [float(value) for value in (item.get("t") or [])]
            if not times:
                continue
            mins_all = list(item.get("min") or [])
            maxs_all = list(item.get("max") or [])
            means_all = list(item.get("mean") or [])
            lo_idx = bisect.bisect_left(times, t0)
            hi_idx = bisect.bisect_right(times, t1)

            def _point_val(idx: int) -> float | None:
                if idx < 0 or idx >= len(times):
                    return None
                v = means_all[idx] if idx < len(means_all) else None
                if _finite(v):
                    return float(v)
                lo_v = mins_all[idx] if idx < len(mins_all) else None
                hi_v = maxs_all[idx] if idx < len(maxs_all) else None
                if _finite(lo_v) and _finite(hi_v):
                    return (float(lo_v) + float(hi_v)) * 0.5
                if _finite(lo_v):
                    return float(lo_v)
                if _finite(hi_v):
                    return float(hi_v)
                return None

            left_anchor = None
            for idx in range(lo_idx - 1, max(-1, lo_idx - 17), -1):
                val = _point_val(idx)
                if val is not None and math.isfinite(times[idx]):
                    left_anchor = (times[idx], val)
                    break
            right_anchor = None
            for idx in range(hi_idx, min(len(times), hi_idx + 16)):
                val = _point_val(idx)
                if val is not None and math.isfinite(times[idx]):
                    right_anchor = (times[idx], val)
                    break

            cache[key] = SeriesCache(
                key,
                times[lo_idx:hi_idx],
                mins_all[lo_idx:hi_idx],
                maxs_all[lo_idx:hi_idx],
                means_all[lo_idx:hi_idx],
                left_anchor=left_anchor,
                right_anchor=right_anchor,
            )
        return cache

    def _cancel_refinement(self) -> None:
        self._refine_timer.stop()
        self._pan_timer.stop()
        self._pending_coarse_fetch = False
        self._refiner.invalidate()
        self._coarse = False

    def refinement_pending(self) -> bool:
        return self._refine_timer.isActive() or self._refiner.busy

    def refinement_counts(self) -> dict[str, int]:
        return {name: getattr(self._refiner, name) for name in ("started", "applied", "discarded", "failed")}

    def _schedule_refine(self, delay_ms: int = 80) -> None:
        if self._session is None:
            return
        self._refiner.invalidate()
        self._coarse = True
        self._refine_timer.start(max(1, int(delay_ms)))

    def _refine_now(self) -> None:
        if self._session is not None:
            keys = self._waveform_query_keys()
            scope = keys if set(keys) != self._active_keys else None
            self._refiner.request(self._session, self._display_range(), self._actual_width(),
                                  keys, scope, self._time_format)

    def _on_refined_view(self, request, result, error) -> None:
        keys = tuple(self._waveform_query_keys())
        scope = keys if set(keys) != self._active_keys else None
        if (request.session is not self._session or request.bounds != self._display_range()
                or request.width != self._actual_width() or request.keys != keys
                or request.scope != scope or request.time_format != self._time_format):
            self._refiner.discarded += 1
            if self._coarse and not self._refine_timer.isActive():
                self._schedule_refine()
            return
        self._coarse = False
        if error is not None:
            self._last_error = error
            self._refiner.failed += 1
            return
        self._refiner.applied += 1
        self._apply_session_view(result, request.width, request.keys)

    def _schedule_coarse_fetch(self) -> None:
        self._refiner.invalidate()
        self._pending_coarse_fetch = True
        if not self._pan_timer.isActive():
            self._pan_timer.start()

    def _flush_pending_coarse_fetch(self) -> None:
        if not self._pending_coarse_fetch:
            return
        self._pending_coarse_fetch = False
        self._request_view(self._coarse_width(), force=True)

    # ----------------------------------------------------------- 视图操作 ----
    def _push_undo(self) -> None:
        snap = ([float(self._view[0]), float(self._view[1])], dict(self._y_override))
        if self._zoom_undo:
            last_v, last_y = self._zoom_undo[-1]
            if (abs(last_v[0] - snap[0][0]) < 1e-12
                    and abs(last_v[1] - snap[0][1]) < 1e-12
                    and last_y == snap[1]):
                return
        self._zoom_undo.append(snap)
        if len(self._zoom_undo) > 32:
            self._zoom_undo.pop(0)
        self._zoom_redo.clear()

    def undo_view(self) -> bool:
        if not self._zoom_undo:
            return False
        self._zoom_redo.append(([float(self._view[0]), float(self._view[1])], dict(self._y_override)))
        v, y_ov = self._zoom_undo.pop()
        self._view = [v[0], v[1]]
        self._y_override = dict(y_ov)
        self._prune_view()
        self._refine_timer.stop()
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()
        return True

    def redo_view(self) -> bool:
        if not self._zoom_redo:
            return False
        self._zoom_undo.append(([float(self._view[0]), float(self._view[1])], dict(self._y_override)))
        v, y_ov = self._zoom_redo.pop()
        self._view = [v[0], v[1]]
        self._y_override = dict(y_ov)
        self._prune_view()
        self._refine_timer.stop()
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()
        return True

    def set_single_cursor_mode(self, enabled: bool) -> None:
        """开启/关闭单游尺 C（纯拖拽，不响应空白点击跳位）。"""
        self._single_cursor_enabled = bool(enabled)
        if self._single_cursor_enabled:
            lo, hi = self._view[0], self._view[1]
            if self._cursor_c is None or not (lo <= self._cursor_c <= hi):
                self._cursor_c = lo + (hi - lo) * 0.5
        else:
            self._cursor_c = None
            if self._dragging_cursor == "C":
                self._dragging_cursor = None
            if self._hovered_cursor == "C":
                self._hovered_cursor = None
        self._publish_readout()
        self.update()

    def clear_single_cursor(self) -> None:
        self._cursor_c = None
        self._single_cursor_enabled = False
        if self._dragging_cursor == "C":
            self._dragging_cursor = None
        self._publish_readout()
        self.update()

    def set_ab_mode(self, enabled: bool) -> None:
        """开启/关闭 A/B 双游标（开启时自动放置于视口 25% 与 75%，纯拖拽调整）。"""
        self._ab_enabled = bool(enabled)
        if self._ab_enabled:
            lo, hi = self._view[0], self._view[1]
            span = max(1e-12, hi - lo)
            if self._cursor_a is None or not (lo <= self._cursor_a <= hi):
                self._cursor_a = lo + span * 0.25
            if self._cursor_b is None or not (lo <= self._cursor_b <= hi):
                self._cursor_b = lo + span * 0.75
        else:
            self._cursor_a = None
            self._cursor_b = None
            self._ab_next_is_a = True
            if self._dragging_cursor in ("A", "B"):
                self._dragging_cursor = None
            if self._hovered_cursor in ("A", "B"):
                self._hovered_cursor = None
        self._publish_readout()
        self.update()

    def clear_ab_cursors(self) -> None:
        self._cursor_a = None
        self._cursor_b = None
        self._ab_next_is_a = True
        if self._dragging_cursor in ("A", "B"):
            self._dragging_cursor = None
        self._publish_readout()
        self.update()

    def set_cursor_time(self, tag: str, value: float) -> None:
        """Place a shared A/B cursor at the time picked by a readout surface."""
        if (tag not in ("a", "b") or not _finite(value)
                or not self._view[0] - 1e-6 <= value <= self._view[1] + 1e-6):
            return
        self._ab_enabled = True
        if tag == "a":
            self._cursor_a = float(value)
        else:
            self._cursor_b = float(value)
        self._publish_readout()
        self.update()

    def readout_keys(self) -> list[str]:
        return [key for key in self._keys if self._visible.get(key) or key in self._readout_extras]

    def set_readout_extras(self, keys: list[str]) -> None:
        extras = tuple(dict.fromkeys(key for key in keys if key in self._keys))
        if extras != self._readout_extras:
            self._readout_extras = extras
            self._publish_readout()

    def set_external_readout_time(self, value: float) -> None:
        if _finite(value) and self._view[0] - 1e-6 <= value <= self._view[1] + 1e-6:
            self._external_hover = True
            self._hover_t = self._hover_pos = None
            self._readout_t = float(value)
            self._publish_readout()

    def reset_pointer_readout(self) -> None:
        self._external_hover = False
        self._readout_t = self._hover_t = self._hover_pos = None
        self._publish_readout()

    def set_highlight_key(self, key: str) -> None:
        cleaned = str(key or "")
        if cleaned != self._highlight_key:
            self._highlight_key = cleaned
            self.update()

    def reorder_keys(self, new_order: list[str]) -> None:
        valid = [k for k in new_order if k in self._keys]
        existing = set(valid)
        merged = valid + [k for k in self._keys if k not in existing]
        if merged != self._keys:
            self._keys = merged
            self._update_min_height()
            self._invalidate_layout()

    def _find_scroll_area(self) -> QScrollArea | None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent if parent.widget() is self else None
            parent = parent.parentWidget()
        return None

    def _clear_resize_refine_suppression(self) -> None:
        self._suppress_resize_refine = False
        self._last_canvas_width = int(self.width())
        scroll = self._find_scroll_area()
        self._last_container_width = int(scroll.width()) if scroll is not None else int(self.width())

    def _suppress_resize_refine_briefly(self, duration_ms: int = 50) -> None:
        self._suppress_resize_refine = True
        self._unsuppress_resize_timer.start(max(0, int(duration_ms)))

    def set_resize_deferred(self, deferred: bool) -> None:
        """在外部侧栏或抽屉动画期间暂缓 resizeEvent 触发精化取数，结束后统一精化一次。"""
        flag = bool(deferred)
        if flag == self._resize_deferred:
            return
        self._resize_deferred = flag
        if flag:
            self._deferred_resize_pending = False
            self._deferred_start_width = int(self.width())
        else:
            pending = self._deferred_resize_pending
            self._deferred_resize_pending = False
            cur_w = int(self.width())
            if (pending and cur_w > 0 and cur_w != self._deferred_start_width
                    and self._session is not None
                    and not self._suppress_resize_refine):
                self._schedule_refine(40)

    def _push_wheel_undo(self) -> None:
        """滚轮连续缩放按 400ms 合并为一条撤销记录，支持 Ctrl+Z 回退。"""
        now = time.monotonic()
        if now - self._last_wheel_undo_ts > 0.4:
            self._push_undo()
        self._last_wheel_undo_ts = now

    def _prune_view(self) -> None:
        full = max(1e-12, self._full[1] - self._full[0])
        # 允许超长日志（如 100h）仍能缩放到 0.1ms（不锁死在 full * 1e-6）
        min_span = min(1e-4, full * MIN_SPAN_RATIO)
        # 允许 X 轴自由缩小查看超出原始时间跨度的视野（最多 50× 全跨度），双击 / FIT X 可一键归位。
        max_span = full * 50.0
        span = self._view[1] - self._view[0]
        if span <= 0 or not math.isfinite(span):
            self._view = [self._full[0], self._full[1]]
            self._emit_viewport()
            return
        span = min(max(span, min_span), max_span)
        start = self._view[0]
        if span <= full:
            if start < self._full[0]:
                start = self._full[0]
            if start + span > self._full[1]:
                start = self._full[1] - span
            if start < self._full[0]:
                start = self._full[0]
        else:
            # 缩小时保持数据段 [_full[0], _full[1]] 始终落在视口内，防止曲线被推到画布外。
            if start > self._full[0]:
                start = self._full[0]
            if start + span < self._full[1]:
                start = self._full[1] - span
        self._view = [start, start + span]
        self._emit_viewport()

    def set_view_window(self, t0: float, t1: float, *, coarse: bool = True,
                        push_undo: bool = False) -> None:
        """显式设置当前时间视口（供 MinimapScrubber 拖拽缩放/平移调用）。"""
        try:
            a, b = float(t0), float(t1)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(a) and math.isfinite(b)):
            return
        if b < a:
            a, b = b, a
        if b <= a:
            return
        if push_undo:
            self._push_undo()
        self._view = [a, b]
        self._prune_view()
        if coarse:
            self._schedule_coarse_fetch()
            self._schedule_refine()
        else:
            self._pan_timer.stop()
            self._pending_coarse_fetch = False
            self._refine_timer.stop()
            self._coarse = False
            self._request_view(self._actual_width(), force=True)
            self._publish_readout()

    def set_y_override(self, key: str, lo: float | None, hi: float | None) -> None:
        """手动设置或清除单条曲线的 Y 轴覆盖范围（纯布局重绘，0 次 view() 调用）。"""
        if not key:
            return
        if lo is None or hi is None:
            if key in self._y_override:
                self._y_override.pop(key, None)
                self._invalidate_layout()
                self._publish_readout()
            return
        try:
            lo_f, hi_f = float(lo), float(hi)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(lo_f) and math.isfinite(hi_f)) or hi_f <= lo_f:
            return
        self._y_override[key] = (lo_f, hi_f)
        self._invalidate_layout()
        self._publish_readout()

    def set_y_override_keys(self, keys: list[str], lo: float | None, hi: float | None) -> None:
        """批量设置或恢复同一坐标轴组下全部信号的 Y 轴范围（支持撤销）。"""
        valid = [k for k in keys if k]
        if not valid:
            return
        if lo is None or hi is None:
            changed = any(k in self._y_override for k in valid)
            if not changed:
                return
            self._push_undo()
            for k in valid:
                self._y_override.pop(k, None)
            self._invalidate_layout()
            self._publish_readout()
            return
        try:
            lo_f, hi_f = float(lo), float(hi)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(lo_f) and math.isfinite(hi_f)) or hi_f <= lo_f:
            return
        self._push_undo()
        for k in valid:
            self._y_override[k] = (lo_f, hi_f)
        self._invalidate_layout()
        self._publish_readout()

    def y_override(self, key: str) -> tuple[float, float] | None:
        return self._override_range(key)

    def effective_y_range(self, key: str) -> tuple[float, float]:
        return _safe_range(*self._y_range(key))

    def zoom_at(self, factor: float, x: float | None = None, *, fetch: bool = True,
                coarse: bool = True) -> None:
        """以画布 x 坐标为中心缩放（滚轮 / 自检共用），默认粗粒度取数。"""
        rect = self._time_rect()
        if rect.width() <= 1:
            return
        px = rect.center().x() if x is None else float(x)
        fraction = (px - rect.left()) / rect.width()
        fraction = max(0.0, min(1.0, fraction))
        span = self._view[1] - self._view[0]
        anchor = self._view[0] + fraction * span
        new_span = span * float(factor)
        self._push_wheel_undo()
        self._view = [anchor - fraction * new_span, anchor + (1.0 - fraction) * new_span]
        self._prune_view()
        if fetch:
            self._request_view(self._coarse_width() if coarse else self._actual_width(),
                               force=True)
            if coarse:
                self._schedule_refine()
        else:
            self._cancel_refinement()
            self.update()

    def pan_pixels(self, delta_px: float, *, fetch: bool = True,
                   coarse: bool = True) -> None:
        """按像素平移（拖动 / 自检共用）。"""
        rect = self._time_rect()
        if rect.width() <= 1:
            return
        span = self._view[1] - self._view[0]
        shift = -float(delta_px) / rect.width() * span
        self._view = [self._view[0] + shift, self._view[1] + shift]
        self._prune_view()
        if fetch:
            self._request_view(self._coarse_width() if coarse else self._actual_width(),
                               force=True)
            if coarse:
                self._schedule_refine()
        else:
            self._cancel_refinement()
            self.update()

    def reset_view(self, *, fetch: bool = True) -> None:
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        if fetch:
            self._request_view(self._actual_width(), force=True)
        else:
            self._cancel_refinement()
            self.update()

    # ------------------------------------------------- FIT / Y 覆盖 ----
    def fit_x(self) -> None:
        """FIT X：窗口回到全量；**不清** Y 覆盖。"""
        self._push_undo()
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        self._refine_timer.stop()
        self._coarse = False
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()

    def fit_y(self) -> None:
        """FIT Y：用当前窗口 ``_cache`` 求并集写 Y 覆盖，**不取数**。"""
        self._push_undo()
        applied = False
        for keys in self._y_groups():
            span = self._cache_span(keys)
            if span is None:
                ranges = [self._series_range(key) for key in keys]
                span = (min(item[0] for item in ranges), max(item[1] for item in ranges))
            lo, hi = _safe_range(span[0], span[1])
            for key in keys:
                self._y_override[key] = (lo, hi)
            applied = True
        if applied:
            self._invalidate_layout()
            self._publish_readout()

    def fit_all(self) -> None:
        """FIT ALL：全量 X + 清掉所有 Y 覆盖（双击画布也走这里）。"""
        self._push_undo()
        self._y_override.clear()
        self._view = [self._full[0], self._full[1]]
        self._prune_view()
        self._refine_timer.stop()
        self._coarse = False
        self._request_view(self._actual_width(), force=True)
        self._publish_readout()

    def _y_groups(self) -> list[list[str]]:
        """按当前 Y 轴分组返回 key（lanes 每车道一组，unit_lanes 同单位一组，归一化轴不进组）。"""
        if self._mode == "lanes":
            return [[key] for key in self.visible_keys()]
        if self._mode == "unit_lanes":
            return [keys for _unit, keys in self._unit_groups()]
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            groups: dict[int, list[str]] = {}
            for key, index in mapping.items():
                if index < len(axes) and axes[index].get("normalized"):
                    continue
                groups.setdefault(index, []).append(key)
            return [groups[index] for index in sorted(groups)]
        keys = self.visible_keys()
        return [keys] if keys else []

    def _cache_span(self, keys: list[str]) -> tuple[float, float] | None:
        """当前窗口缓存里的 min/max 并集；常值信号用 pad 兜底，绝不显示 0..1。"""
        lo: float | None = None
        hi: float | None = None
        t0, t1 = self._view
        for key in keys:
            cache = self._cache.get(key)
            if cache is None:
                continue
            found_in_window = False
            for values in (cache.mins, cache.maxs):
                for value in values:
                    if not _finite(value):
                        continue
                    number = float(value)
                    lo = number if lo is None else min(lo, number)
                    hi = number if hi is None else max(hi, number)
                    found_in_window = True
            if not found_in_window:
                # 窗口落在相邻两帧之间时，按左右锚点在视口边界的值参与 FIT Y
                la, ra = cache.left_anchor, cache.right_anchor
                if la is not None and ra is not None and ra[0] > la[0]:
                    dt = ra[0] - la[0]
                    for tb in (t0, t1):
                        v = la[1] + (ra[1] - la[1]) * ((tb - la[0]) / dt)
                        if math.isfinite(v):
                            lo = v if lo is None else min(lo, v)
                            hi = v if hi is None else max(hi, v)
                elif la is not None and math.isfinite(la[1]):
                    lo = la[1] if lo is None else min(lo, la[1])
                    hi = la[1] if hi is None else max(hi, la[1])
                elif ra is not None and math.isfinite(ra[1]):
                    lo = ra[1] if lo is None else min(lo, ra[1])
                    hi = ra[1] if hi is None else max(hi, ra[1])
        if lo is None or hi is None:
            return None
        if not (math.isfinite(lo) and math.isfinite(hi)):
            return None
        if hi <= lo:
            pad = max(1e-9, abs(lo) * 0.05)
            return lo - pad, hi + pad
        return lo, hi

    def _override_range(self, key: str) -> tuple[float, float] | None:
        value = self._y_override.get(key)
        if not value:
            return None
        try:
            lo, hi = float(value[0]), float(value[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
            return None
        return lo, hi

    def _zoom_y_axis(self, keys: list[str], factor: float, fraction: float) -> None:
        """只改 Y 覆盖 + 重算布局：不调 ``_request_view``（不取数）。

        支持自由放大与缩小 Y 轴（不再被 ``full_span`` 封顶），以鼠标纵坐标为锚点缩放；
        双击 Y 轴或点击 Fit Y / Fit All 可一键恢复自适应范围。
        """
        keys = [key for key in keys if self._visible.get(key)]
        if not keys:
            return
        fraction = max(0.0, min(1.0, float(fraction)))
        full_lo = min(self._series_range(key)[0] for key in keys)
        full_hi = max(self._series_range(key)[1] for key in keys)
        full_span = full_hi - full_lo
        if not (math.isfinite(full_span) and full_span > 0):
            full_span = 1.0
        ranges = [self._override_range(key) or self._series_range(key) for key in keys]
        lo = min(item[0] for item in ranges)
        hi = max(item[1] for item in ranges)
        span = hi - lo
        if not (math.isfinite(span) and span > 0):
            return
        self._push_wheel_undo()
        anchor = lo + fraction * span
        min_span = max(full_span * MIN_SPAN_RATIO, 1e-9)
        max_span = max(full_span * 1000.0, 1e9)
        new_span = max(min_span, min(max_span, span * float(factor)))
        new_lo = anchor - fraction * new_span
        new_hi = new_lo + new_span
        if not (math.isfinite(new_lo) and math.isfinite(new_hi)) or new_hi <= new_lo:
            return
        for key in keys:
            self._y_override[key] = (new_lo, new_hi)
        self._invalidate_layout()
        self._publish_readout()

    def set_mode(self, mode: str) -> None:
        """B4：切模式 = 纯布局重算，**不取数**。"""
        if mode not in {value for _label, value in DISPLAY_MODES}:
            mode = "lanes"
        if mode == self._mode:
            return
        self._suppress_resize_refine_briefly(150)
        self._mode = mode
        # A：模式变了，旧 Y 覆盖的轴语义不再成立。
        self._y_override.clear()
        self._update_min_height()
        self._invalidate_layout()
        self._last_canvas_width = int(self.width())
        scroll = self._find_scroll_area()
        self._last_container_width = int(scroll.width()) if scroll is not None else int(self.width())
        self._publish_readout()

    def set_time_format(self, time_format: str) -> float:
        """E2：切换时间口径 → ``session.set_time_format`` + 重绘，**不取数**。

        返回本次 ``set_time_format`` 调用的毫秒数（供自检证明 ≤16ms）。
        """
        time_format = str(time_format or "relative_s")
        if time_format == self._time_format:
            return 0.0
        started = time.perf_counter()
        if self._session is not None:
            try:
                self._session.set_time_format(time_format)
            except Exception as exc:  # noqa: BLE001 - 保留旧口径继续显示
                self._last_error = f"{type(exc).__name__}: {exc}"
                return (time.perf_counter() - started) * 1000.0
        self._time_format = time_format
        if self._coarse:
            self._schedule_refine()
        else:
            self._refiner.invalidate()
        # A：口径变了，Y 覆盖的时间窗口语义随之失效。
        self._enum_query.invalidate()
        self._reset_point_readouts()
        self._y_override.clear()
        self._invalidate_layout()
        self._publish_readout()
        return (time.perf_counter() - started) * 1000.0

    def set_series_visible(self, key: str, visible: bool) -> None:
        if key not in self._visible:
            return
        if self._visible[key] == bool(visible):
            return
        self._suppress_resize_refine_briefly(50)
        self._visible[key] = bool(visible)
        if not visible and self._selected_key == key:
            vis = self.visible_keys()
            self._selected_key = vis[0] if vis else None
        self._update_min_height()
        self._invalidate_layout()
        self._publish_readout()

    def set_series_visible_bulk(self, updates: dict[str, bool]) -> bool:
        """批量更新多条曲线可见性：单次布局重算、单次离屏缓存清空、单次读数发布与单次重绘。"""
        changed = False
        for key, visible in (updates or {}).items():
            if key not in self._visible:
                continue
            val = bool(visible)
            if self._visible[key] != val:
                self._visible[key] = val
                changed = True
        if not changed:
            return False
        self._suppress_resize_refine_briefly(50)
        if self._selected_key is not None and not self._visible.get(self._selected_key, False):
            vis = self.visible_keys()
            self._selected_key = vis[0] if vis else None
        self._update_min_height()
        self._invalidate_layout()
        self._publish_readout()
        return True

    def set_all_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if not self.set_series_visible_bulk({key: flag for key in self._keys}):
            if not flag:
                self._selected_key = None

    def palette_id(self) -> str:
        return self._palette_id

    def set_palette(self, palette_id: str, *, recolor_all: bool = False) -> str:
        """切换当前色板；``recolor_all=True`` 时按新色板与线型组合重绘所有曲线。"""
        spec = color_palettes.get_palette(palette_id)
        self._palette_id = spec.id
        if recolor_all and self._keys:
            mode = theme_tokens.get_mode()
            for idx, key in enumerate(self._keys):
                col, pen = color_palettes.color_and_pen_for_index(self._palette_id, idx, mode)
                st = self._styles.get(key)
                if st is None:
                    self._styles[key] = SeriesStyle(col, pen_style=pen, custom_color=False)
                else:
                    st.color = col
                    st.pen_style = pen
                    st.custom_color = False
            self._geometry.clear()
            self._backing_pixmap = None
            self._layout_version += 1
            self._publish_readout()
            self.update()
        return self._palette_id

    def remap_palette_for_theme(self) -> None:
        """深浅主题切换时，自动适配非用户自定义颜色；用户手动指定的自定义颜色保持不变。"""
        mode = theme_tokens.get_mode()
        changed = False
        for idx, key in enumerate(self._keys):
            st = self._styles.get(key)
            if st is None or st.custom_color:
                continue
            # 若属于默认色板或非自定义槽位，按当前色板与主题重新校准亮度
            if self._palette_id == color_palettes.DEFAULT_PALETTE_ID:
                new_col = _remap_theme_color(st.color)
            else:
                new_col, _pen = color_palettes.color_and_pen_for_index(self._palette_id, idx, mode)
            if new_col != st.color:
                st.color = new_col
                changed = True
        if changed:
            self._geometry.clear()
            self._backing_pixmap = None
            self._layout_version += 1

    def set_series_color(self, key: str, color: str, *, custom: bool = True) -> None:
        if key in self._styles and QColor(color).isValid():
            self._styles[key].color = color
            self._styles[key].custom_color = bool(custom)
            self._geometry.pop(key, None)
            self._backing_pixmap = None
            self._layout_version += 1
            self._publish_readout()
            self.update()

    def set_series_pen_style(self, key: str, pen_style: str) -> None:
        if key in self._styles and pen_style in color_palettes.PEN_STYLE_LABELS:
            if self._styles[key].pen_style != pen_style:
                self._styles[key].pen_style = pen_style
                self._backing_pixmap = None
                self.update()

    def set_series_line_style(self, key: str, line_style: str) -> None:
        if key in self._styles and line_style in LINE_STYLE_LABELS:
            self._styles[key].line_style = line_style
            self._reset_point_readouts()
            self._publish_readout()
            self._geometry.pop(key, None)
            self._backing_pixmap = None
            self._layout_version += 1
            self.update()

    def set_series_line_width(self, key: str, width: float) -> None:
        if key not in self._styles:
            return
        try:
            w = float(width)
        except (TypeError, ValueError):
            return
        if not math.isfinite(w):
            return
        w = max(0.5, min(6.0, w))
        if abs(self._styles[key].line_width - w) > 1e-4:
            self._styles[key].line_width = w
            self._backing_pixmap = None
            self.update()

    def set_series_show_mean(self, key: str, enabled: bool | None) -> None:
        if key not in self._styles:
            return
        val = None if enabled is None else bool(enabled)
        if self._styles[key].show_mean != val:
            self._styles[key].show_mean = val
            self._backing_pixmap = None
            self.update()

    def set_stats(self, stats: list[dict] | None) -> None:
        for item in (stats or []):
            key = str(item.get("key") or "")
            if key:
                self._stats[key] = dict(item)
        self._invalidate_layout()

    def set_active_keys(self, keys: list[str]) -> None:
        self._active_keys = {str(key) for key in keys}

    # ------------------------------------------------- 按信号异常值剔除 ----
    def outlier_filter(self, key: str) -> dict | None:
        flt = self._outlier_filters.get(str(key))
        return dict(flt) if flt else None

    def outlier_filters(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._outlier_filters.items()}

    def set_signal_outlier_filter(self, key: str, spec: dict | None) -> dict:
        """为指定信号设置或关闭异常值剔除（优先走 Rust 内核全量重算，静态模式本地回退）。"""
        key = str(key or "")
        if not key:
            return {"ok": False, "error": "empty key"}
        mode = str((spec or {}).get("mode") or "off").strip().lower()
        payload: dict | None = None
        if mode in ("range", "spike", "mad"):
            payload = {"mode": mode}
            if mode == "range":
                if (spec or {}).get("min") is not None:
                    payload["min"] = float(spec["min"])
                if (spec or {}).get("max") is not None:
                    payload["max"] = float(spec["max"])
                if "min" not in payload and "max" not in payload:
                    mode = "off"
                    payload = None
            else:
                thr = (spec or {}).get("threshold")
                if thr is None or not _finite(thr) or float(thr) <= 0.0:
                    return {"ok": False, "error": "阈值必须为正数"}
                payload["threshold"] = float(thr)
        else:
            mode = "off"

        if self._session is not None and hasattr(self._session, "set_signal_filter"):
            try:
                res = dict(self._session.set_signal_filter(key, payload))
            except Exception as exc:  # noqa: BLE001 - 非法配置返回给 UI，不崩主线程
                return {"ok": False, "error": str(exc)}
            st = res.get("stats")
            if isinstance(st, dict) and st.get("key"):
                self._stats[key] = dict(st)
            self._tab_cache_store.pop(key, None)
            if payload is None or res.get("mode") == "off":
                self._outlier_filters.pop(key, None)
            else:
                saved = dict(payload)
                saved["removed"] = int(res.get("removed") or 0)
                saved["kept"] = int(res.get("kept") or 0)
                saved["lo"] = res.get("lo")
                saved["hi"] = res.get("hi")
                self._outlier_filters[key] = saved
            if plot_enum.has_enum(self._signal_meta.get(key)):
                self._enum_query.invalidate()
            self._invalidate_layout()
            self._request_view(self._actual_width(), force=True)
            return res

        if self._static_data_raw is not None:
            res = self._apply_static_outlier_filter(key, payload)
            self._invalidate_layout()
            self._request_view(self._actual_width(), force=True)
            return res

        if payload is None:
            self._outlier_filters.pop(key, None)
        else:
            self._outlier_filters[key] = dict(payload)
        return {"ok": True, "key": key, "mode": mode, "removed": 0, "kept": 0}

    def _apply_static_outlier_filter(self, key: str, payload: dict | None) -> dict:
        """静态数据通道（不建缓存继续 / 单元测试）的本地异常值过滤回退。"""
        raw_series = list((self._static_data_raw or {}).get("series") or [])
        cur_series = list((self._static_data or {}).get("series") or [])
        if len(cur_series) != len(raw_series):
            cur_series = [dict(s) for s in raw_series]
        target_idx = -1
        for idx, item in enumerate(raw_series):
            if _series_key(item) == key:
                target_idx = idx
                break
        if target_idx < 0:
            return {"ok": False, "error": f"未找到信号 {key}"}
        raw_item = raw_series[target_idx]
        ts = list(raw_item.get("t") or [])
        mins = list(raw_item.get("min") or [])
        maxs = list(raw_item.get("max") or [])
        means = list(raw_item.get("mean") or [])
        n = len(ts)

        def _val_at(i: int) -> float | None:
            for arr in (means, maxs, mins):
                if i < len(arr) and _finite(arr[i]):
                    return float(arr[i])
            return None

        vals = [_val_at(i) for i in range(n)]
        lo_bound: float | None = None
        hi_bound: float | None = None
        keep_mask = [True] * n
        removed = 0

        if payload is not None:
            mode = str(payload.get("mode") or "off")
            if mode == "range":
                lo_bound = payload.get("min")
                hi_bound = payload.get("max")
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    if (lo_bound is not None and v < lo_bound) or (hi_bound is not None and v > hi_bound):
                        keep_mask[i] = False
                        removed += 1
            elif mode == "mad":
                k = float(payload.get("threshold") or 3.5)
                finite_vals = sorted(v for v in vals if v is not None)
                if len(finite_vals) >= 3:
                    mid = len(finite_vals) // 2
                    med = finite_vals[mid] if len(finite_vals) % 2 == 1 else 0.5 * (finite_vals[mid - 1] + finite_vals[mid])
                    devs = sorted(abs(x - med) for x in finite_vals)
                    mad = devs[mid] if len(devs) % 2 == 1 else 0.5 * (devs[mid - 1] + devs[mid])
                    sigma = 1.4826 * mad
                    if sigma <= 1e-12:
                        q25 = finite_vals[len(finite_vals) // 4]
                        q75 = finite_vals[(3 * len(finite_vals)) // 4]
                        sigma = abs(q75 - q25) / 1.3489795 if abs(q75 - q25) > 1e-12 else max(abs(med) * 1e-6, 1e-9)
                    lo_bound = med - k * sigma
                    hi_bound = med + k * sigma
                    for i, v in enumerate(vals):
                        if v is not None and (v < lo_bound or v > hi_bound):
                            keep_mask[i] = False
                            removed += 1
            elif mode == "spike":
                thr = float(payload.get("threshold") or 0.0)
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    win = [vals[j] for j in range(max(0, i - 2), min(n, i + 3)) if vals[j] is not None]
                    if len(win) >= 3:
                        win.sort()
                        m = len(win) // 2
                        med = win[m] if len(win) % 2 == 1 else 0.5 * (win[m - 1] + win[m])
                        if abs(v - med) > thr:
                            keep_mask[i] = False
                            removed += 1

        new_item = dict(raw_item)
        new_item["t"] = [ts[i] for i in range(n) if keep_mask[i]]
        new_item["min"] = [mins[i] for i in range(n) if i < len(mins) and keep_mask[i]]
        new_item["max"] = [maxs[i] for i in range(n) if i < len(maxs) and keep_mask[i]]
        new_item["mean"] = [means[i] for i in range(n) if i < len(means) and keep_mask[i]]
        kept_vals = [vals[i] for i in range(n) if keep_mask[i] and vals[i] is not None]
        st = {
            "key": key,
            "count": len(kept_vals),
            "vmin": min(kept_vals) if kept_vals else 0.0,
            "vmax": max(kept_vals) if kept_vals else 0.0,
            "mean": (sum(kept_vals) / len(kept_vals)) if kept_vals else 0.0,
            "first": kept_vals[0] if kept_vals else 0.0,
            "last": kept_vals[-1] if kept_vals else 0.0,
            "pending": False,
            "filtered_count": removed,
        }
        new_item["count"] = st["count"]
        new_item["vmin"] = st["vmin"]
        new_item["vmax"] = st["vmax"]
        new_item["mean_all"] = st["mean"]
        cur_series[target_idx] = new_item
        self._static_data = {**(self._static_data or {}), "series": cur_series}
        self._stats[key] = st
        if payload is None:
            self._outlier_filters.pop(key, None)
        else:
            saved = dict(payload)
            saved["removed"] = removed
            saved["kept"] = len(kept_vals)
            saved["lo"] = lo_bound
            saved["hi"] = hi_bound
            self._outlier_filters[key] = saved
        return {
            "ok": True,
            "key": key,
            "mode": str(payload["mode"]) if payload else "off",
            "removed": removed,
            "kept": len(kept_vals),
            "lo": lo_bound,
            "hi": hi_bound,
            "stats": st,
        }

    def refresh_view(self) -> None:
        self._request_view(self._actual_width(), force=True)

    def _invalidate_layout(self) -> None:
        self._layout_version += 1
        self._geometry.clear()
        self._multi_axes_cache = None
        self._lane_rects_cache = None
        self._lane_group_rects_cache = None
        self._unit_lane_rects_cache = None
        self._backing_pixmap = None
        self._backing_key = None
        self.viewport_scrolled()

    # ------------------------------------------------- 平行参考线 & Common Axis ----
    def reference_lines(self) -> list[ReferenceLine]:
        return list(self._ref_lines)

    def set_reference_lines(self, lines: list[ReferenceLine]) -> None:
        self._ref_lines = list(lines or [])
        self._ref_lines_version += 1
        self._backing_pixmap = None
        self.update()

    def add_reference_line(self, line: ReferenceLine) -> None:
        self._ref_lines.append(line)
        self._ref_lines_version += 1
        self._backing_pixmap = None
        self.update()

    def update_reference_line(self, line: ReferenceLine) -> bool:
        for idx, old in enumerate(self._ref_lines):
            if old.id == line.id:
                self._ref_lines[idx] = line
                self._ref_lines_version += 1
                self._backing_pixmap = None
                self.update()
                return True
        return False

    def remove_reference_line(self, line_id: str) -> bool:
        before = len(self._ref_lines)
        self._ref_lines = [ln for ln in self._ref_lines if ln.id != line_id]
        if len(self._ref_lines) != before:
            self._ref_lines_version += 1
            self._backing_pixmap = None
            self.update()
            return True
        return False

    def set_reference_line_visible(self, line_id: str, visible: bool) -> None:
        for ln in self._ref_lines:
            if ln.id == line_id:
                ln.visible = bool(visible)
                self._ref_lines_version += 1
                self._backing_pixmap = None
                self.update()
                return

    def axis_groups(self) -> dict[str, list[str]]:
        return {g: list(ks) for g, ks in self._axis_groups.items() if ks}

    def set_axis_groups(self, groups: dict[str, list[str]] | None) -> None:
        cleaned: dict[str, list[str]] = {}
        seen: set[str] = set()
        for gname, ks in (groups or {}).items():
            name = str(gname or "").strip()
            if not name or not isinstance(ks, (list, tuple)):
                continue
            members: list[str] = []
            for k in ks:
                ks_str = str(k or "").strip()
                if ks_str and ks_str not in seen:
                    seen.add(ks_str)
                    members.append(ks_str)
            if len(members) >= 2:
                cleaned[name] = members
        self._axis_groups = cleaned
        self._update_min_height()
        self._invalidate_layout()

    def create_axis_group(self, name: str, keys: list[str]) -> str | None:
        gname = str(name or "").strip()
        uniq = list(dict.fromkeys(str(k) for k in (keys or []) if k))
        if not gname or len(uniq) < 2:
            return None
        remove_set = set(uniq)
        for old_g in list(self._axis_groups):
            rem = [k for k in self._axis_groups[old_g] if k not in remove_set]
            if len(rem) >= 2:
                self._axis_groups[old_g] = rem
            else:
                self._axis_groups.pop(old_g, None)
        self._axis_groups[gname] = uniq
        self._update_min_height()
        self._invalidate_layout()
        return gname

    def remove_from_axis_groups(self, keys: list[str]) -> bool:
        remove_set = {str(k) for k in (keys or []) if k}
        if not remove_set:
            return False
        changed = False
        for gname in list(self._axis_groups):
            before = self._axis_groups[gname]
            after = [k for k in before if k not in remove_set]
            if len(after) != len(before):
                changed = True
                if len(after) >= 2:
                    self._axis_groups[gname] = after
                else:
                    self._axis_groups.pop(gname, None)
        if changed:
            self._update_min_height()
            self._invalidate_layout()
        return changed

    def rename_axis_group(self, old_name: str, new_name: str) -> bool:
        old = str(old_name or "").strip()
        new = str(new_name or "").strip()
        if not old or not new or old not in self._axis_groups or old == new:
            return False
        ordered: dict[str, list[str]] = {}
        for k, v in self._axis_groups.items():
            ordered[new if k == old else k] = v
        self._axis_groups = ordered
        self._invalidate_layout()
        return True

    def group_for_key(self, key: str) -> str | None:
        for gname, members in self._axis_groups.items():
            if key in members:
                return gname
        return None

    def group_map_for_legend(self) -> dict[str, tuple[str, str]]:
        """返回 ``{signal_key: (group_name, accent_hex)}``，供图例行左侧色条与组名标识使用。"""
        pal = theme_tokens.current().series_palette
        out: dict[str, tuple[str, str]] = {}
        for idx, (gname, members) in enumerate(self._axis_groups.items()):
            col = pal[(idx * 2) % len(pal)] if pal else theme_tokens.current().accent
            for k in members:
                out[k] = (gname, col)
        return out

    # ----------------------------------------------------------- 信息文本 ----
    def window_label(self) -> str:
        fmt = self._time_format
        if fmt == "relative_ms":
            return f"窗口 {self._view[0] * 1000.0:.1f}–{self._view[1] * 1000.0:.1f} ms"
        if fmt == "absolute" and self._t_min_str:
            return (f"窗口 {format_axis_time(self._view[0], fmt, self._t_min_str)}–"
                    f"{format_axis_time(self._view[1], fmt, self._t_min_str)}")
        if fmt == "unix_s":
            lo = self._view[0] + self._raw_min
            hi = self._view[1] + self._raw_min
            return f"窗口 {lo:.3f}–{hi:.3f} s"
        return f"窗口 {self._view[0]:.2f}–{self._view[1]:.2f} s"

    def full_label(self) -> str:
        span = self._full[1] - self._full[0]
        if self._time_format == "relative_ms":
            return f"全量 {span * 1000.0:.1f} ms"
        return f"全量 {span:.1f} s"

    def visible_point_count(self) -> int:
        total = 0
        for key in self.visible_keys():
            cache = self._cache.get(key)
            if cache is None:
                continue
            total += sum(1 for value in cache.mins if _finite(value))
        return total

    def cache_for(self, key: str) -> SeriesCache | None:
        return self._cache.get(key)

    def normalized_keys(self) -> set[str]:
        if self._mode != "multi_axis":
            return set()
        axes, mapping = self._multi_axes()
        return {key for key, index in mapping.items()
                if index < len(axes) and axes[index].get("normalized")}

    def effective_unit(self, key: str) -> str:
        """返回信号的有效显示单位（优先使用用户自定义单位覆盖，否则回落 DBC 单位）。"""
        if key in self._unit_overrides:
            return self._unit_overrides[key]
        return str((self._signal_meta.get(key) or {}).get("unit") or "").strip()

    def original_unit(self, key: str) -> str:
        """返回信号在 DBC 中的原始单位。"""
        return str((self._signal_meta.get(key) or {}).get("unit") or "").strip()

    def effective_decimals(self, key: str) -> int | None:
        """返回信号的小数位数覆盖（None 表示自适应）。"""
        val = self._decimals_overrides.get(key)
        return int(val) if isinstance(val, int) and 0 <= val <= 6 else None

    def unit_overrides(self) -> dict[str, str]:
        return dict(self._unit_overrides)

    def decimals_overrides(self) -> dict[str, int]:
        return dict(self._decimals_overrides)

    def set_unit_overrides(self, overrides: dict[str, str] | None) -> None:
        self._unit_overrides = {
            str(k): str(v).strip()
            for k, v in (overrides or {}).items()
            if isinstance(k, str) and k and v is not None
        }
        self._invalidate_layout()
        self._update_min_height()
        self._publish_readout()
        self.update()

    def set_decimals_overrides(self, overrides: dict[str, int] | None) -> None:
        cleaned: dict[str, int] = {}
        for k, v in (overrides or {}).items():
            if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool):
                iv = int(v)
                if 0 <= iv <= 6:
                    cleaned[k] = iv
        self._decimals_overrides = cleaned
        self._publish_readout()
        self.update()

    def set_signal_display_override(
        self,
        key: str,
        *,
        unit_override: object = ...,
        decimals_override: object = ...,
    ) -> None:
        """按信号覆盖显示单位与小数位数（传 ``None`` 恢复 DBC 原始/自动，传 ``...`` 不改动）。"""
        if not key:
            return
        if unit_override is not ...:
            if unit_override is None:
                self._unit_overrides.pop(key, None)
            else:
                self._unit_overrides[key] = str(unit_override).strip()
        if decimals_override is not ...:
            if decimals_override is None:
                self._decimals_overrides.pop(key, None)
            else:
                try:
                    iv = max(0, min(6, int(decimals_override)))
                    self._decimals_overrides[key] = iv
                except (TypeError, ValueError):
                    self._decimals_overrides.pop(key, None)
        self._invalidate_layout()
        self._update_min_height()
        self._publish_readout()
        self.update()

    def mixed_units(self) -> bool:
        units = set()
        for key in self.visible_keys():
            unit = self.effective_unit(key)
            if unit:
                units.add(unit)
        return len(units) > 1

    # ----------------------------------------------------------- 布局 ----
    def _is_stacked_mode(self) -> bool:
        return self._mode in ("lanes", "unit_lanes")

    def _unit_groups(self) -> list[tuple[str, list[str]]]:
        """同单位合并分组（融合 Common Axis 方案 A：已手动编组信号优先按组共轴，其余按有效单位归并）。"""
        groups: dict[str, list[str]] = {}
        order: list[str] = []
        for key in self.visible_keys():
            gname = self.group_for_key(key)
            if gname:
                bucket = f"共轴·{gname}"
            else:
                bucket = self.effective_unit(key) or "无量纲"
            if bucket not in groups:
                groups[bucket] = []
                order.append(bucket)
            groups[bucket].append(key)
        return [(u, groups[u]) for u in order]

    def _lane_groups(self) -> list[tuple[str, list[str], bool]]:
        """车道模式分组（融合 Common Axis 方案 A：已编组信号合并到同一子图共轴，未编组信号各自独立车道）。"""
        vis = self.visible_keys()
        if not vis:
            return []
        if not self._axis_groups:
            return [(k, [k], False) for k in vis]
        vis_set = set(vis)
        emitted_groups: set[str] = set()
        result: list[tuple[str, list[str], bool]] = []
        for key in vis:
            gname = self.group_for_key(key)
            if gname:
                if gname in emitted_groups:
                    continue
                emitted_groups.add(gname)
                members = [k for k in vis if self.group_for_key(k) == gname and k in vis_set]
                if len(members) >= 2:
                    result.append((f"共轴·{gname}", members, True))
                elif members:
                    result.append((members[0], members, False))
            else:
                result.append((key, [key], False))
        return result

    def _lane_group_rects(self) -> list[tuple[str, list[str], QRectF, bool]]:
        cached = self._lane_group_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        groups = self._lane_groups()
        if not groups:
            self._lane_group_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        lane_ids = [label for label, _keys, _is_grp in groups]
        heights = self._lane_heights.heights_for(lane_ids, bottom - top)
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects: list[tuple[str, list[str], QRectF, bool]] = []
        cur_y = float(top)
        for (label, keys, is_grp), h in zip(groups, heights):
            gap = min(3.0, max(1.0, h * 0.08))
            rects.append((label, keys, QRectF(left, cur_y, width, max(8.0, h - gap)), is_grp))
            cur_y += h
        self._lane_group_rects_cache = (self._layout_version, rects)
        return rects

    def _unit_lane_rects(self) -> list[tuple[str, list[str], QRectF]]:
        cached = self._unit_lane_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        groups = self._unit_groups()
        if not groups:
            self._unit_lane_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        lane_ids = [unit for unit, _keys in groups]
        heights = self._unit_lane_heights.heights_for(lane_ids, bottom - top)
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects: list[tuple[str, list[str], QRectF]] = []
        cur_y = float(top)
        for (unit, keys), h in zip(groups, heights):
            gap = min(4.0, max(1.0, h * 0.06))
            rects.append((unit, keys, QRectF(left, cur_y, width, max(10.0, h - gap))))
            cur_y += h
        self._unit_lane_rects_cache = (self._layout_version, rects)
        return rects

    def has_custom_lane_heights(self) -> bool:
        if self._mode == "lanes":
            lane_ids = [lbl for lbl, _ks, _g in self._lane_groups()]
            return self._lane_heights.has_custom(lane_ids)
        if self._mode == "unit_lanes":
            lane_ids = [u for u, _ks in self._unit_groups()]
            return self._unit_lane_heights.has_custom(lane_ids)
        return False

    def reset_lane_heights(self) -> None:
        c1 = self._lane_heights.reset_equal()
        c2 = self._unit_lane_heights.reset_equal()
        if c1 or c2:
            self._invalidate_layout()
            self.lane_heights_changed.emit()

    def _hit_lane_separator(self, position: QPointF) -> tuple[str, int, list[str], list[float]] | None:
        if self._mode == "lanes":
            entries = self._lane_group_rects()
            if len(entries) < 2:
                return None
            rects = [r for _l, _ks, r, _g in entries]
            idx = plot_lane_heights.hit_separator(rects, position.y())
            if idx is None:
                return None
            lane_ids = [l for l, _ks, _r, _g in entries]
            top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
            return "lanes", idx, lane_ids, self._lane_heights.heights_for(lane_ids, bottom - top)
        if self._mode == "unit_lanes":
            entries = self._unit_lane_rects()
            if len(entries) < 2:
                return None
            rects = [r for _u, _ks, r in entries]
            idx = plot_lane_heights.hit_separator(rects, position.y())
            if idx is None:
                return None
            lane_ids = [u for u, _ks, _r in entries]
            top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
            return "unit_lanes", idx, lane_ids, self._unit_lane_heights.heights_for(lane_ids, bottom - top)
        return None

    def _time_rect(self) -> QRectF:
        if self._is_stacked_mode():
            return QRectF(LANE_LEFT, PLOT_TOP, max(10.0, self.width() - LANE_LEFT - 16.0),
                          max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        return self._overlay_rect()

    def _overlay_rect(self) -> QRectF:
        axes, _mapping = self._multi_axes() if self._mode == "multi_axis" else ([], {})
        axis_count = max(1, len(axes)) if self._mode == "multi_axis" else 1
        left = 10.0 + AXIS_WIDTH * axis_count
        return QRectF(left, PLOT_TOP, max(10.0, self.width() - left - 16.0),
                      max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))

    def _lane_rects(self) -> list[tuple[str, QRectF]]:
        cached = self._lane_rects_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1]
        keys = self.visible_keys()
        if not keys:
            self._lane_rects_cache = (self._layout_version, [])
            return []
        top, bottom = PLOT_TOP, max(PLOT_TOP + 10.0, self.height() - PLOT_BOTTOM)
        height = (bottom - top) / len(keys)
        gap = min(3.0, max(1.0, height * 0.08))
        left = LANE_LEFT
        width = max(10.0, self.width() - left - 16.0)
        rects = [(key, QRectF(left, top + index * height, width,
                              max(8.0, height - gap)))
                 for index, key in enumerate(keys)]
        self._lane_rects_cache = (self._layout_version, rects)
        return rects

    def _rect_for_key(self, key: str) -> QRectF | None:
        if self._mode == "lanes":
            for _label, keys, rect, _is_grp in self._lane_group_rects():
                if key in keys:
                    return rect
            return None
        if self._mode == "unit_lanes":
            for _unit, keys, rect in self._unit_lane_rects():
                if key in keys:
                    return rect
            return None
        return self._overlay_rect()

    def _time_axis_band(self) -> QRectF:
        """X 轴带：车道/同单位模式时间轴吸顶于 ``_last_sticky_top``，叠加模式在底部（约 26px）。"""
        rect = self._time_rect()
        if self._is_stacked_mode():
            top = max(0.0, self._last_sticky_top)
            return QRectF(rect.left(), top, rect.width(), max(24.0, float(PLOT_TOP)))
        return QRectF(rect.left(), rect.bottom(), rect.width(), 26.0)

    def _y_axis_bands(self) -> list[tuple[str, list[str], QRectF]]:
        """当前画出的每根 Y 轴：(axis id, 该轴对应的 key, 命中矩形)。

        归一化轴（0–100%）不入列：它的语义不允许被 Y 覆盖 / 滚轮改写。
        """
        rect = self._time_rect()
        bands: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "lanes":
            for label, keys, lane, _is_grp in self._lane_group_rects():
                bands.append((label, list(keys),
                              QRectF(0.0, lane.top(), LANE_LEFT, lane.height())))
            return bands
        if self._mode == "unit_lanes":
            for unit, keys, lane in self._unit_lane_rects():
                bands.append((f"unit:{unit}", list(keys),
                              QRectF(0.0, lane.top(), LANE_LEFT, lane.height())))
            return bands
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            groups: dict[int, list[str]] = {}
            for key, index in mapping.items():
                groups.setdefault(index, []).append(key)
            for index, axis in enumerate(axes):
                if axis.get("normalized"):
                    continue
                left = rect.left() - (index + 1) * AXIS_WIDTH
                bands.append((f"axis:{index}", groups.get(index, []),
                              QRectF(left, rect.top(), AXIS_WIDTH, rect.height())))
            return bands
        keys = self.visible_keys()
        if keys:
            bands.append(("axis:single", keys,
                          QRectF(rect.left() - AXIS_WIDTH, rect.top(), AXIS_WIDTH,
                                 rect.height())))
        return bands

    def _series_range(self, key: str) -> tuple[float, float]:
        item = self._stats.get(key) or {}
        lo, hi = None, None
        # 忽略 pending=True 或 count==0 的占位统计，避免把 0..0 误当真实范围
        if not item.get("pending") and int(item.get("count") or 0) > 0:
            lo, hi = item.get("vmin"), item.get("vmax")
        if not (_finite(lo) and _finite(hi)):
            cache = self._cache.get(key)
            if cache is not None:
                lo = hi = None
                for column in (cache.mins, cache.maxs):
                    for value in column:
                        if _finite(value):
                            number = float(value)
                            lo = number if lo is None else min(lo, number)
                            hi = number if hi is None else max(hi, number)
                if lo is None:
                    for anchor in (cache.left_anchor, cache.right_anchor):
                        if anchor is not None and math.isfinite(anchor[1]):
                            lo = anchor[1] if lo is None else min(lo, anchor[1])
                            hi = anchor[1] if hi is None else max(hi, anchor[1])
        if not (_finite(lo) and _finite(hi)):
            return 0.0, 1.0
        lo_f, hi_f = float(lo), float(hi)
        if hi_f < lo_f:
            lo_f, hi_f = hi_f, lo_f
        if hi_f > lo_f:
            pad = (hi_f - lo_f) * 0.05
            return _safe_range(lo_f - pad, hi_f + pad)
        return _safe_range(lo_f, hi_f)

    def _multi_axes(self) -> tuple[list[dict], dict[str, int]]:
        cached = self._multi_axes_cache
        if cached is not None and cached[0] == self._layout_version:
            return cached[1], cached[2]
        groups: dict[str, list[str]] = {}
        order: list[str] = []
        for key in self.visible_keys():
            gname = self.group_for_key(key)
            unit = f"共轴·{gname}" if gname else (self.effective_unit(key) or "无量纲")
            if unit not in groups:
                groups[unit] = []
                order.append(unit)
            groups[unit].append(key)
        axes: list[dict] = []
        mapping: dict[str, int] = {}
        for unit in order[:4]:
            indexes = groups[unit]
            overrides = [self._override_range(key) for key in indexes]
            overrides = [item for item in overrides if item is not None]
            if overrides:
                # A / D：Y 覆盖优先生效（求并集，多 key 同轴时不会互相吃掉）。
                lo = min(item[0] for item in overrides)
                hi = max(item[1] for item in overrides)
            else:
                ranges = [self._series_range(key) for key in indexes]
                lo = min(value[0] for value in ranges)
                hi = max(value[1] for value in ranges)
            lo, hi = _safe_range(lo, hi)
            axes.append({"unit": unit, "vmin": lo, "vmax": hi,
                         "normalized": False,
                         "color": self._styles.get(indexes[0], SeriesStyle(series_color(0))).color})
            for key in indexes:
                mapping[key] = len(axes) - 1
        normalized = [key for unit in order[4:] for key in groups[unit]]
        if normalized:
            axes.append({"unit": "归一化 %", "vmin": 0.0, "vmax": 100.0,
                         "normalized": True,
                         "color": self._styles.get(normalized[0], SeriesStyle(series_color(0))).color})
            for key in normalized:
                mapping[key] = len(axes) - 1
        self._multi_axes_cache = (self._layout_version, axes, mapping)
        return axes, mapping

    def _y_range(self, key: str) -> tuple[float, float]:
        if self._mode == "lanes":
            gname = self.group_for_key(key)
            if gname:
                group_keys = [k for k in self.visible_keys() if self.group_for_key(k) == gname]
                if len(group_keys) >= 2:
                    overrides = [self._override_range(k) for k in group_keys]
                    overrides = [item for item in overrides if item is not None]
                    if overrides:
                        return _safe_range(min(i[0] for i in overrides), max(i[1] for i in overrides))
                    ranges = [self._series_range(k) for k in group_keys]
                    return _safe_range(min(r[0] for r in ranges), max(r[1] for r in ranges))
            return self._override_range(key) or self._series_range(key)
        if self._mode == "unit_lanes":
            group_keys = [key]
            for _unit, keys in self._unit_groups():
                if key in keys:
                    group_keys = keys
                    break
            overrides = [self._override_range(k) for k in group_keys]
            overrides = [item for item in overrides if item is not None]
            if overrides:
                return _safe_range(min(i[0] for i in overrides), max(i[1] for i in overrides))
            ranges = [self._series_range(k) for k in group_keys]
            return _safe_range(min(r[0] for r in ranges), max(r[1] for r in ranges))
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
            index = mapping.get(key, 0)
            if index < len(axes):
                axis = axes[index]
                if axis.get("normalized"):
                    return self._series_range(key)
                return float(axis["vmin"]), float(axis["vmax"])
            return self._override_range(key) or self._series_range(key)
        keys = self.visible_keys() or [key]
        ranges = [self._override_range(item) or self._series_range(item)
                  for item in keys]
        return min(value[0] for value in ranges), max(value[1] for value in ranges)

    def _update_min_height(self) -> None:
        if self._mode == "lanes":
            count = max(1, len(self._lane_groups()))
            desired = int(PLOT_TOP + PLOT_BOTTOM + count * LANE_MIN_HEIGHT)
            self.setMinimumHeight(max(220, desired))
        elif self._mode == "unit_lanes":
            count = max(1, len(self._unit_groups()))
            desired = int(PLOT_TOP + PLOT_BOTTOM + count * max(LANE_MIN_HEIGHT, 96.0))
            self.setMinimumHeight(max(220, desired))
        else:
            self.setMinimumHeight(220)

    # ----------------------------------------------------------- 几何 ----
    @staticmethod
    def _lane_plot_bounds(rect: QRectF) -> tuple[float, float]:
        """车道内曲线 Y 轴有效绘制区：顶部预留 28px 给浮动名称胶囊，底部预留 10px 呼吸留白。"""
        h = rect.height()
        if h >= LANE_PAD_TOP + LANE_PAD_BOTTOM + 8.0:
            return rect.top() + LANE_PAD_TOP, rect.bottom() - LANE_PAD_BOTTOM
        pad_top = min(LANE_PAD_TOP, max(2.0, h * 0.36))
        pad_bot = min(LANE_PAD_BOTTOM, max(2.0, h * 0.14))
        top = rect.top() + pad_top
        bottom = rect.bottom() - pad_bot
        if bottom <= top + 2.0:
            return rect.top() + 1.0, rect.bottom() - 1.0
        return top, bottom

    @staticmethod
    def _clip_segment_rect(
        x1: float, y1: float, x2: float, y2: float,
        xmin: float, ymin: float, xmax: float, ymax: float,
    ) -> tuple[float, float, float, float] | None:
        """Liang-Barsky 精确线段裁剪，避免深度缩放后百万级越界坐标触发 Qt 绘制丢线。"""
        if (xmin <= x1 <= xmax and xmin <= x2 <= xmax
                and ymin <= y1 <= ymax and ymin <= y2 <= ymax):
            return x1, y1, x2, y2
        dx = x2 - x1
        dy = y2 - y1
        t0, t1 = 0.0, 1.0
        for p, q in (
            (-dx, x1 - xmin),
            (dx, xmax - x1),
            (-dy, y1 - ymin),
            (dy, ymax - y1),
        ):
            if abs(p) < 1e-18:
                if q < 0.0:
                    return None
            else:
                r = q / p
                if p < 0.0:
                    if r > t1:
                        return None
                    if r > t0:
                        t0 = r
                else:
                    if r < t0:
                        return None
                    if r < t1:
                        t1 = r
        return (x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy)

    @classmethod
    @staticmethod
    def _spans_gap(ta: float, tb: float, gaps: tuple[tuple[float, float], ...]) -> bool:
        """相邻采样时间 [ta, tb] 是否跨过某个断档区间（避免跨缺口拉直线）。"""
        if not gaps or tb <= ta:
            return False
        for ga, gb in gaps:
            if tb > ga and ta < gb:
                return True
        return False

    def _add_clipped_segment(
        cls,
        path: QPainterPath,
        x1: float, y1: float, x2: float, y2: float,
        clip_bounds: tuple[float, float, float, float],
        last_pt: tuple[float, float] | None,
    ) -> tuple[float, float] | None:
        seg = cls._clip_segment_rect(x1, y1, x2, y2, *clip_bounds)
        if seg is None:
            return None
        cx1, cy1, cx2, cy2 = seg
        if (last_pt is None
                or abs(last_pt[0] - cx1) > 1e-3
                or abs(last_pt[1] - cy1) > 1e-3):
            path.moveTo(cx1, cy1)
        path.lineTo(cx2, cy2)
        return (cx2, cy2)

    def _ensure_geometry(self, key: str) -> dict | None:
        cache = self._cache.get(key)
        rect = self._rect_for_key(key)
        if cache is None or rect is None or rect.width() <= 2 or rect.height() <= 2:
            return None
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        active_style = style.line_style
        entry = self._geometry.get(key)
        if (entry is not None and entry.get("data") == self._data_version
                and entry.get("layout") == self._layout_version
                and entry.get("view") == tuple(self._view)
                and entry.get("style") == active_style):
            return entry
        lo, hi = _safe_range(*self._y_range(key))
        if self._is_stacked_mode():
            top_y, bottom = self._lane_plot_bounds(rect)
            scale = (bottom - top_y) / (hi - lo)
        else:
            bottom = rect.bottom()
            scale = rect.height() / (hi - lo)
        x0 = rect.left()
        width = rect.width()
        x1 = x0 + width
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        clip_bounds = (x0 - 4.0, rect.top() - 128.0, x1 + 4.0, rect.bottom() + 128.0)

        def _tx(t_val: float) -> float:
            return x0 + (t_val - t0) / span * width

        def _vy(v_val: float) -> float:
            return bottom - (v_val - lo) * scale

        def _interp_x(ta: float, va: float, tb: float, vb: float,
                      t_clip: float) -> float:
            dt = tb - ta
            if abs(dt) < 1e-18:
                return va
            return va + (vb - va) * ((t_clip - ta) / dt)

        # 仅按当前线型按需构建几何（省去无用 QPainterPath 开销）
        path = QPainterPath()
        mean = QPainterPath()
        scatter = QPolygonF()
        in_window_pts = plot_resolution.envelope_points(
            cache.times, cache.mins, cache.maxs, cache.means, t0, t1,
            plot_resolution.pixel_budget(width, self.devicePixelRatioF()),
        )

        left_anchor = cache.left_anchor
        right_anchor = cache.right_anchor
        gaps = tuple(getattr(cache, "gaps", ()) or ())
        if active_style == "scatter":
            for t, fmin, fmax, _fmean in in_window_pts:
                if t0 <= t <= t1:
                    px = _tx(t)
                    for value in (fmin,) if fmin == fmax else (fmin, fmax):
                        py = _vy(value)
                        if clip_bounds[1] <= py <= clip_bounds[3]:
                            scatter.append(QPointF(px, py))
            single_pt = None
        elif active_style == "step":
            path_last: tuple[float, float] | None = None
            mean_last: tuple[float, float] | None = None
            prev_t: float | None = None
            prev_ymean: float | None = None
            if left_anchor is not None and math.isfinite(left_anchor[1]):
                ly = _vy(left_anchor[1])
                prev_t = t0
                prev_ymean = ly
                if not in_window_pts and right_anchor is not None:
                    # 窗口完全落在相邻两帧之间：ZOH 水平保持穿出整个视口
                    path_last = self._add_clipped_segment(
                        path, x0, ly, x1, ly, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, x0, ly, x1, ly, clip_bounds, mean_last)
            for t, fmin, fmax, fmean in in_window_pts:
                if (prev_t is not None and self._spans_gap(prev_t, t, gaps)):
                    # 断档：阶梯保持线在此断开，绝不横跨缺口
                    prev_t = None
                    prev_ymean = None
                    path_last = None
                    mean_last = None
                px = _tx(t)
                ymin, ymax, ymean = _vy(fmin), _vy(fmax), _vy(fmean)
                if prev_t is not None and prev_ymean is not None:
                    px_prev = _tx(prev_t)
                    path_last = self._add_clipped_segment(
                        path, px_prev, prev_ymean, px, prev_ymean, clip_bounds, path_last)
                    path_last = self._add_clipped_segment(
                        path, px, prev_ymean, px, ymin, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, px_prev, prev_ymean, px, prev_ymean, clip_bounds, mean_last)
                    mean_last = self._add_clipped_segment(
                        mean, px, prev_ymean, px, ymean, clip_bounds, mean_last)
                if abs(ymax - ymin) > 0.25:
                    path_last = self._add_clipped_segment(
                        path, px, ymax, px, ymin, clip_bounds, path_last)
                prev_t = t
                prev_ymean = ymean
            if in_window_pts and right_anchor is not None and prev_t is not None and prev_ymean is not None:
                px_prev = _tx(prev_t)
                if px_prev < x1:
                    path_last = self._add_clipped_segment(
                        path, px_prev, prev_ymean, x1, prev_ymean, clip_bounds, path_last)
                    mean_last = self._add_clipped_segment(
                        mean, px_prev, prev_ymean, x1, prev_ymean, clip_bounds, mean_last)
            if path.isEmpty() and len(in_window_pts) == 1:
                t_only, _fmin, _fmax, fmean = in_window_pts[0]
                single_pt = QPointF(_tx(t_only), _vy(fmean))
            else:
                single_pt = None
        else:
            # 折线模式：先拼接左右窗外锚点，再按 [t0, t1] 精确线性插值裁剪，杜绝越界丢线与两帧间消失
            logical: list[tuple[float, float, float, float, bool]] = []
            if left_anchor is not None:
                lt, lv = left_anchor
                if not in_window_pts or lt < in_window_pts[0][0]:
                    logical.append((lt, lv, lv, lv, True))
            for t, fmin, fmax, fmean in in_window_pts:
                logical.append((t, fmin, fmax, fmean, False))
            if right_anchor is not None:
                rt, rv = right_anchor
                if not in_window_pts or rt > in_window_pts[-1][0]:
                    logical.append((rt, rv, rv, rv, True))

            path_last = None
            mean_last = None
            prev_seg: tuple[float, float, float, float] | None = None
            for t, fmin, fmax, fmean, is_anchor in logical:
                if prev_seg is not None:
                    pt, _pmin, pmax, pmean = prev_seg
                    if self._spans_gap(pt, t, gaps):
                        # 断档：该段不连线，下一段从新的 moveTo 开始
                        path_last = None
                        mean_last = None
                    # 若整段在 [t0, t1] 之外则跳过；跨越 t0/t1 时精确插值到边界
                    elif t >= t0 and pt <= t1:
                        ta, va = pt, pmax
                        tb, vb = t, fmin
                        ma, mb = pmean, fmean
                        if ta < t0 and tb > ta:
                            va = _interp_x(ta, va, tb, vb, t0)
                            ma = _interp_x(ta, ma, tb, mb, t0)
                            ta = t0
                        if tb > t1 and tb > ta:
                            vb = _interp_x(ta, va, tb, vb, t1)
                            mb = _interp_x(ta, ma, tb, mb, t1)
                            tb = t1
                        path_last = self._add_clipped_segment(
                            path, _tx(ta), _vy(va), _tx(tb), _vy(vb), clip_bounds, path_last)
                        mean_last = self._add_clipped_segment(
                            mean, _tx(ta), _vy(ma), _tx(tb), _vy(mb), clip_bounds, mean_last)
                if not is_anchor and t0 <= t <= t1:
                    px = _tx(t)
                    ymin, ymax = _vy(fmin), _vy(fmax)
                    if abs(ymax - ymin) > 0.25:
                        path_last = self._add_clipped_segment(
                            path, px, ymin, px, ymax, clip_bounds, path_last)
                prev_seg = (t, fmin, fmax, fmean)
            if path.isEmpty() and len(in_window_pts) == 1:
                t_only, _fmin, _fmax, fmean = in_window_pts[0]
                single_pt = QPointF(_tx(t_only), _vy(fmean))
            else:
                single_pt = None

        entry = {
            "data": self._data_version,
            "layout": self._layout_version,
            "view": tuple(self._view),
            "style": active_style,
            "path": path,
            "mean": mean,
            "scatter": scatter,
            "single_pt": single_pt,
        }
        self._geometry[key] = entry
        return entry

    # ----------------------------------------------------------- 绘制 ----
    def backing_counts(self) -> tuple[int, int]:
        """Static layer builds and hits, for diagnostics and performance tests."""
        return self._backing_builds, self._backing_hits

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pal = theme_tokens.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if not self._keys or not self.any_visible():
            painter.fillRect(self.rect(), QColor(pal.plot_bg))
            self._draw_center_message(painter, self._empty_message)
            painter.end()
            return
        stacked = self._is_stacked_mode()
        viewport = (plot_viewport.viewport_rect(self, self._find_scroll_area())
                    if stacked and not self._full_render else QRectF(self.rect()))
        viewport = QRectF(viewport.toAlignedRect())
        dpr = max(1.0, float(self.devicePixelRatioF()))
        if not self._full_render and plot_render_buffer.can_buffer(viewport, dpr):
            key = (viewport.getRect(), self.width(), self.height(), dpr, self._mode, tuple(self._view),
                   self._data_version, self._layout_version, self._ref_lines_version,
                   pal.mode, self.font().key(), self._show_mean, self._highlight_key, self._selected_key)
            if self._backing_pixmap is None or self._backing_key != key:
                self._backing_pixmap = plot_render_buffer.render_buffer(
                    viewport, dpr, QColor(pal.plot_bg), self._static_layer(viewport),
                )
                self._backing_key = key
                self._backing_builds += 1
            else:
                self._backing_hits += 1
            if not self._backing_pixmap.isNull():
                painter.drawPixmap(viewport.topLeft(), self._backing_pixmap)
            else:
                self._backing_pixmap = None
                painter.fillRect(viewport, QColor(pal.plot_bg))
                self._static_layer(viewport)(painter)
        else:
            painter.fillRect(viewport, QColor(pal.plot_bg))
            self._static_layer(viewport.intersected(QRectF(event.rect())))(painter)

        self._lane_action_rects = []
        if stacked:
            if self._mode == "lanes":
                self._paint_dynamic_lane_headers(painter, viewport)
            self._paint_sticky_axis(painter)

        time_rect = self._time_rect()
        if (self._single_cursor_enabled or self._cursor_c is not None
                or self._ab_enabled or self._cursor_a is not None or self._cursor_b is not None):
            self._draw_cursors(painter, time_rect)
        if self._hover_t is not None and self._hover_pos is not None and self._dragging_cursor is None:
            self._draw_crosshair(painter, time_rect)
            self._draw_hover_hud(painter, time_rect)
        if self._select_anchor is not None and self._select_pos is not None:
            self._draw_selection(painter)
        painter.end()

    def _static_layer(self, clip: QRectF):
        if self._mode == "lanes":
            return lambda painter: self._paint_lanes(painter, clip)
        if self._mode == "unit_lanes":
            return lambda painter: self._paint_unit_lanes(painter, clip)
        return self._paint_overlay

    def _paint_overlay(self, painter: QPainter) -> None:
        pal = theme_tokens.current()
        rect = self._overlay_rect()
        self._plot_rect = rect
        if rect.width() <= 12 or rect.height() <= 12:
            return
        if self._mode == "multi_axis":
            axes, mapping = self._multi_axes()
        else:
            axes, mapping = [], {}
        if self._mode == "single_axis":
            lo, hi = self._y_range(self.visible_keys()[0]) if self.visible_keys() else (0.0, 1.0)
            fallback_color = pal.series_palette[0]
            axes = [{"unit": "混合量纲" if self.mixed_units() else
                     ((self.effective_unit(self.visible_keys()[0]) or "数值")
                      if self.visible_keys() else "数值"),
                     "vmin": lo, "vmax": hi, "normalized": False,
                     "color": self._styles.get(self.visible_keys()[0],
                                               SeriesStyle(fallback_color)).color
                     if self.visible_keys() else fallback_color}]
        painter.fillRect(rect, QColor(pal.plot_lane_even))
        self._draw_grid(painter, rect)
        self._draw_time_grid(painter, rect)
        axis_keys: list[list[str]] = []
        if self._mode == "multi_axis":
            axis_keys = [[] for _ in axes]
            for key, axis_index in mapping.items():
                if 0 <= axis_index < len(axis_keys):
                    axis_keys[axis_index].append(key)
        elif self._mode == "single_axis":
            axis_keys = [list(self.visible_keys())]
        self._draw_axes(painter, rect, axes, axis_keys=axis_keys)
        self._draw_time_axis(painter, rect, at_top=False)
        painter.save()
        painter.setClipRect(rect)
        for key in self.visible_keys():
            self._draw_series(painter, key)
        self._draw_ref_lines_in_rect(painter, self.visible_keys(), rect, stacked=False)
        painter.restore()
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawRect(rect)

    def _paint_lanes(self, painter: QPainter, clip: QRectF) -> None:
        pal = theme_tokens.current()
        lanes = self._lane_group_rects()
        if not lanes:
            return
        self._plot_rect = QRectF(LANE_LEFT, PLOT_TOP,
                                 max(10.0, self.width() - LANE_LEFT - 16.0),
                                 max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        for index, (label, keys, rect, is_group) in enumerate(lanes):
            if rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            selected = bool(self._selected_key is not None and self._selected_key in keys)
            bg = pal.plot_lane_even if index % 2 == 0 else pal.plot_lane_odd
            full_band = QRectF(0.0, rect.top(), float(self.width()), rect.height())
            painter.fillRect(full_band, QColor(bg))
            if selected:
                tint = QColor(pal.accent)
                tint.setAlpha(9 if is_light else 13)
                painter.fillRect(full_band, tint)
            if is_group:
                self._draw_grid(painter, rect)
            self._draw_time_grid(painter, rect)
            painter.setPen(QPen(QColor(pal.plot_border), 1.0))
            painter.drawLine(QPointF(rect.left(), rect.top() + LANE_HEADER_H),
                             QPointF(rect.left(), rect.bottom()))
            painter.drawLine(QPointF(0.0, rect.bottom()),
                             QPointF(float(self.width()), rect.bottom()))
            if is_group:
                self._draw_unit_lane_axis(painter, label, keys, rect)
            else:
                self._draw_lane_axis(painter, keys[0], rect)
            plot_clip = QRectF(rect.left(), rect.top() + LANE_HEADER_H,
                               rect.width(), max(1.0, rect.height() - LANE_HEADER_H))
            painter.save()
            painter.setClipRect(plot_clip)
            for k in keys:
                self._draw_series(painter, k)
            self._draw_ref_lines_in_rect(painter, keys, rect, stacked=True)
            painter.restore()
            if is_group:
                self._draw_unit_lane_header_bg(painter, rect, selected=selected)
                self._draw_unit_lane_pills(painter, label, keys, rect)

    def _paint_dynamic_lane_headers(self, painter: QPainter, clip: QRectF) -> None:
        for _label, keys, rect, is_group in self._lane_group_rects():
            if is_group or rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            self._draw_lane_pill(painter, keys[0], rect, selected=self._selected_key in keys)

    def _paint_sticky_axis(self, painter: QPainter) -> None:
        """Draw the pinned time axis after dynamic lane headers."""
        pal = theme_tokens.current()
        scroll = self._find_scroll_area()
        if self._full_render:
            sticky_top = 0.0
        elif scroll is not None:
            sticky_top = float(scroll.verticalScrollBar().value())
        else:
            parent = self.parentWidget()
            sticky_top = float(-self.y()) if (parent is not None and self.y() < 0) else 0.0
        sticky_top = max(0.0, sticky_top)
        self._last_sticky_top = sticky_top
        header_rect = QRectF(0.0, sticky_top, self.width(), PLOT_TOP)
        painter.fillRect(header_rect, QColor(pal.plot_bg))
        painter.setPen(QPen(QColor(pal.plot_border)))
        painter.drawLine(QPointF(0.0, sticky_top + PLOT_TOP - 1.0),
                         QPointF(self.width(), sticky_top + PLOT_TOP - 1.0))
        plot = self._time_rect()
        axis_ref = QRectF(plot.left(), sticky_top + PLOT_TOP, plot.width(), plot.height())
        self._draw_time_axis(painter, axis_ref, at_top=True)

    def _paint_unit_lanes(self, painter: QPainter, clip: QRectF) -> None:
        """同单位合并模式：相同单位曲线融合在同一子图共享 Y 轴，不同单位纵向分道。"""
        pal = theme_tokens.current()
        groups = self._unit_lane_rects()
        if not groups:
            return
        self._plot_rect = QRectF(LANE_LEFT, PLOT_TOP,
                                 max(10.0, self.width() - LANE_LEFT - 16.0),
                                 max(10.0, self.height() - PLOT_TOP - PLOT_BOTTOM))
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        for index, (unit, keys, rect) in enumerate(groups):
            if rect.bottom() < clip.top() - 2 or rect.top() > clip.bottom() + 2:
                continue
            selected = bool(self._selected_key and self._selected_key in keys)
            bg = pal.plot_lane_even if index % 2 == 0 else pal.plot_lane_odd
            full_band = QRectF(0.0, rect.top(), float(self.width()), rect.height())
            painter.fillRect(full_band, QColor(bg))
            if selected:
                tint = QColor(pal.accent)
                tint.setAlpha(9 if is_light else 13)
                painter.fillRect(full_band, tint)
            self._draw_grid(painter, rect)
            self._draw_time_grid(painter, rect)
            painter.setPen(QPen(QColor(pal.plot_border), 1.0))
            painter.drawLine(QPointF(rect.left(), rect.top() + LANE_HEADER_H),
                             QPointF(rect.left(), rect.bottom()))
            painter.drawLine(QPointF(0.0, rect.bottom()),
                             QPointF(float(self.width()), rect.bottom()))
            self._draw_unit_lane_axis(painter, unit, keys, rect)
            plot_clip = QRectF(rect.left(), rect.top() + LANE_HEADER_H,
                               rect.width(), max(1.0, rect.height() - LANE_HEADER_H))
            painter.save()
            painter.setClipRect(plot_clip)
            for key in keys:
                self._draw_series(painter, key)
            self._draw_ref_lines_in_rect(painter, keys, rect, stacked=True)
            painter.restore()
            self._draw_unit_lane_header_bg(painter, rect, selected=selected)
            self._draw_unit_lane_pills(painter, unit, keys, rect)

    def _draw_ref_lines_in_rect(self, painter: QPainter, keys: list[str], rect: QRectF, *,
                                stacked: bool) -> None:
        """在指定绘图矩形中绘制命中该窗口/信号的水平平行参考线与右端胶囊标注（随 PNG 截图一起出图）。"""
        if not self._ref_lines or not keys:
            return
        key_set = set(keys)
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        top_y, bot_y = self._lane_plot_bounds(rect) if stacked else (rect.top(), rect.bottom())
        span_y = max(1.0, bot_y - top_y)
        tag_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        tag_fm = QFontMetrics(tag_font)
        used_label_ys: list[float] = []

        for line in self._ref_lines:
            if not line.visible or line.axis != "y":
                continue
            target = line.target_key
            if target and target not in key_set:
                continue
            ref_key = target if (target and target in key_set) else keys[0]
            lo, hi = _safe_range(*self._y_range(ref_key))
            if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
                continue
            if line.value < lo or line.value > hi:
                continue
            y_px = bot_y - (line.value - lo) / (hi - lo) * span_y
            if y_px < rect.top() + 1.0 or y_px > rect.bottom() - 1.0:
                continue

            col = QColor(line.color) if QColor(line.color).isValid() else QColor(pal.error)
            pen = QPen(col, max(0.8, float(line.width)))
            pen.setStyle(_qt_pen_style(line.pen_style))
            painter.save()
            painter.setPen(pen)
            painter.drawLine(QPointF(rect.left(), y_px), QPointF(rect.right(), y_px))

            unit = self.effective_unit(ref_key) if ref_key else ""
            val_str = f"{_fmt_num(line.value, 6)}{(' ' + unit) if unit else ''}"
            text = f"{line.label} · {val_str}" if line.label else val_str
            tw = tag_fm.horizontalAdvance(text) + 12.0
            th = 17.0
            label_y = y_px - th - 2.0
            if label_y < rect.top() + 2.0:
                label_y = y_px + 2.0
            for prev_y in used_label_ys:
                if abs(label_y - prev_y) < th + 1.0:
                    label_y = prev_y + th + 2.0
            label_y = max(rect.top() + 2.0, min(rect.bottom() - th - 2.0, label_y))
            used_label_ys.append(label_y)
            pill_rect = QRectF(rect.right() - tw - 6.0, label_y, tw, th)
            bg = QColor(255, 255, 255, 232) if is_light else QColor(22, 26, 33, 224)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(col, 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(pill_rect, 4.0, 4.0)
            painter.setFont(tag_font)
            painter.setPen(col)
            painter.drawText(pill_rect, int(Qt.AlignmentFlag.AlignCenter), text)
            painter.restore()

    def hit_y_at(self, position: QPointF | None) -> tuple[str | None, float | None]:
        """根据画布坐标反算所在曲线 key 与对应 Y 数值（供右键「在此添加平行参考线」预填）。"""
        if position is None or not self.visible_keys():
            return None, None
        y = float(position.y())
        if self._mode == "lanes":
            for _lbl, keys, rect, _is_grp in self._lane_group_rects():
                if rect.top() <= y <= rect.bottom() and keys:
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    frac = max(0.0, min(1.0, (bot_y - y) / max(1.0, bot_y - top_y)))
                    target = self._selected_key if self._selected_key in keys else keys[0]
                    return target, lo + frac * (hi - lo)
            return None, None
        if self._mode == "unit_lanes":
            for _unit, keys, rect in self._unit_lane_rects():
                if rect.top() <= y <= rect.bottom() and keys:
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    frac = max(0.0, min(1.0, (bot_y - y) / max(1.0, bot_y - top_y)))
                    target = self._selected_key if self._selected_key in keys else keys[0]
                    return target, lo + frac * (hi - lo)
            return None, None
        rect = self._overlay_rect()
        if rect.height() > 1 and rect.top() <= y <= rect.bottom():
            vis = self.visible_keys()
            target = self._selected_key if self._selected_key in vis else vis[0]
            lo, hi = _safe_range(*self._y_range(target))
            frac = max(0.0, min(1.0, (rect.bottom() - y) / max(1.0, rect.height())))
            return target, lo + frac * (hi - lo)
        return None, None

    def _draw_unit_lane_axis(self, painter: QPainter, unit: str, keys: list[str], rect: QRectF) -> None:
        if not keys:
            return
        pal = theme_tokens.current()
        lo, hi = _safe_range(*self._y_range(keys[0]))
        top_y, bottom_y = self._lane_plot_bounds(rect)
        span_y = max(1.0, bottom_y - top_y)

        tick_font = _scaled_font(self.font(), -2.0)
        painter.setFont(tick_font)
        tick_pen = QPen(QColor(pal.plot_border), 1.0)
        text_color = QColor(pal.plot_axis_text)
        enum_meta = self._single_enum_meta(keys)
        ticks, decimals = self._axis_tick_choices(
            enum_meta, lo, hi, 4 if rect.height() >= 110 else 3
        )
        last_y = -1e9
        label_w = max(24.0, LANE_LEFT - 10.0)
        for value in sorted(ticks, reverse=True):
            y = bottom_y - (value - lo) / (hi - lo) * span_y
            clamped_y = max(rect.top() + LANE_HEADER_H + 8.0, min(rect.bottom() - 9.0, y))
            if clamped_y - last_y < 16.0:
                continue
            last_y = clamped_y
            painter.setPen(tick_pen)
            painter.drawLine(QPointF(rect.left() - 3.0, clamped_y),
                             QPointF(rect.left(), clamped_y))
            painter.setPen(text_color)
            painter.drawText(QRectF(2.0, clamped_y - 8.0, label_w, 16.0),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             self._axis_tick_label(enum_meta, value, decimals,
                                                   label_w - 4.0, tick_font))

    def _unit_lane_pill_layout(
        self, unit: str, keys: list[str], rect: QRectF
    ) -> tuple[QRectF, list[tuple[QRectF, str, str, str]], tuple[QRectF, str] | None]:
        """计算同单位/共轴多信号子图左上角胶囊的精确布局（绘制与鼠标点击命中检测共用）。"""
        unit_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        name_font = _scaled_font(self.font(), -1.8, weight=QFont.Weight.Medium)
        unit_fm = QFontMetrics(unit_font)
        name_fm = QFontMetrics(name_font)

        pill_h = 20.0
        cur_x = rect.left() + 8.0
        pill_y = rect.top() + 6.0
        max_x = rect.right() - 10.0

        unit_w = min(90.0, unit_fm.horizontalAdvance(unit) + 14.0)
        u_rect = QRectF(cur_x, pill_y, unit_w, pill_h)
        cur_x += unit_w + 6.0

        items: list[tuple[QRectF, str, str, str]] = []
        more_info: tuple[QRectF, str] | None = None
        for idx, key in enumerate(keys):
            remaining_w = max_x - cur_x
            if remaining_w < 54.0:
                rest = len(keys) - len(items)
                if rest > 0 and remaining_w >= 32.0:
                    more_txt = f"+{rest}"
                    mw = name_fm.horizontalAdvance(more_txt) + 10.0
                    more_info = (QRectF(cur_x, pill_y, min(remaining_w, mw), pill_h), more_txt)
                break
            meta = self._signal_meta.get(key, {})
            style = self._styles.get(key) or SeriesStyle(series_color(idx))
            name = str(meta.get("signal") or key)
            max_item_w = min(remaining_w, 160.0)
            elided = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, int(max_item_w - 24))
            item_w = min(max_item_w, name_fm.horizontalAdvance(elided) + 24.0)
            pr = QRectF(cur_x, pill_y, item_w, pill_h)
            items.append((pr, key, elided, style.color))
            cur_x += item_w + 5.0
        return u_rect, items, more_info

    def _hit_unit_pill_swatch(self, position: QPointF) -> str | None:
        """命中同单位 / 共轴组胶囊左侧色块，单击直接触发取色器。"""
        y = float(position.y())
        groups: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "unit_lanes":
            groups = self._unit_lane_rects()
        elif self._mode == "lanes":
            groups = [
                (lbl, keys, rect)
                for lbl, keys, rect, is_grp in self._lane_group_rects()
                if is_grp and len(keys) >= 2
            ]
        for unit, keys, rect in groups:
            if rect.width() < 64.0 or rect.height() < 26.0 or not keys:
                continue
            if not (rect.top() <= y <= rect.top() + 30.0):
                continue
            _u_rect, items, _more = self._unit_lane_pill_layout(unit, keys, rect)
            for pr, key, _elided, _col in items:
                swatch = QRectF(pr.left(), pr.top(), min(18.0, pr.width()), pr.height())
                if swatch.adjusted(-2.0, -2.0, 2.0, 2.0).contains(position):
                    return key
        return None

    def _hit_unit_pill_key(self, position: QPointF) -> str | None:
        """精确命中同单位 / 共轴组子图左上角的信号图例胶囊，避免被其它曲线的纵坐标距离抢占。"""
        y = float(position.y())
        groups: list[tuple[str, list[str], QRectF]] = []
        if self._mode == "unit_lanes":
            groups = self._unit_lane_rects()
        elif self._mode == "lanes":
            groups = [
                (lbl, keys, rect)
                for lbl, keys, rect, is_grp in self._lane_group_rects()
                if is_grp and len(keys) >= 2
            ]
        for unit, keys, rect in groups:
            if rect.width() < 64.0 or rect.height() < 26.0 or not keys:
                continue
            if not (rect.top() <= y <= rect.top() + 30.0):
                continue
            _u_rect, items, _more = self._unit_lane_pill_layout(unit, keys, rect)
            for pr, key, _elided, _col in items:
                if pr.adjusted(-2.0, -2.0, 2.0, 2.0).contains(position):
                    return key
        return None

    def _draw_unit_lane_pills(self, painter: QPainter, unit: str, keys: list[str], rect: QRectF) -> None:
        """同单位子图左上角浮动标签：显示单位徽章 + 同组多条信号的正方形色块与简称。"""
        if rect.width() < 64.0 or rect.height() < 26.0 or not keys:
            return
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        fill = QColor(255, 255, 255, 232) if is_light else QColor(25, 29, 36, 224)
        sel_fill = QColor(pal.accent_soft_bg)
        unit_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        name_font = _scaled_font(self.font(), -1.8, weight=QFont.Weight.Medium)
        unit_fm = QFontMetrics(unit_font)

        u_rect, items, more_info = self._unit_lane_pill_layout(unit, keys, rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 单位胶囊
        painter.setPen(QPen(QColor(pal.accent_soft_border), 1.0))
        painter.setBrush(QColor(pal.accent_soft_bg))
        painter.drawRoundedRect(u_rect, 5.0, 5.0)
        painter.setFont(unit_font)
        painter.setPen(QColor(pal.accent_soft_text))
        painter.drawText(u_rect, int(Qt.AlignmentFlag.AlignCenter),
                         unit_fm.elidedText(unit, Qt.TextElideMode.ElideRight, int(u_rect.width() - 8)))

        # 信号胶囊列表
        for pr, key, elided, col_hex in items:
            is_sel = (self._selected_key == key)
            painter.setPen(QPen(QColor(pal.accent if is_sel else pal.border), 1.5 if is_sel else 1.0))
            painter.setBrush(sel_fill if is_sel else fill)
            painter.drawRoundedRect(pr, 5.0, 5.0)
            # 正方形小色块
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(col_hex))
            painter.drawRoundedRect(QRectF(pr.left() + 6.0, pr.top() + 5.5, 9.0, 9.0), 2.0, 2.0)
            painter.setFont(name_font)
            painter.setPen(QColor(pal.accent_soft_text if is_sel else pal.text_primary))
            painter.drawText(QRectF(pr.left() + 19.0, pr.top(), pr.width() - 22.0, pr.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             elided)

        if more_info is not None:
            mr, more_txt = more_info
            painter.setPen(QPen(QColor(pal.border), 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(mr, 5.0, 5.0)
            painter.setFont(name_font)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(mr, int(Qt.AlignmentFlag.AlignCenter), more_txt)
        painter.restore()

    def _draw_unit_lane_header_bg(self, painter: QPainter, rect: QRectF, *, selected: bool = False) -> None:
        """为同单位/共轴子图绘制全宽 28px 泳道内嵌仪表顶条底板。"""
        pal = theme_tokens.current()
        w = float(self.width())
        hdr = QRectF(0.0, rect.top(), w, LANE_HEADER_H)
        painter.save()
        painter.fillRect(hdr, QColor(pal.surface_header))
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.drawLine(QPointF(0.0, hdr.bottom()), QPointF(w, hdr.bottom()))
        if selected:
            painter.fillRect(QRectF(0.0, hdr.top(), 4.0, hdr.height()), QColor(pal.accent))
        painter.restore()

    def _draw_lane_pill(self, painter: QPainter, key: str, rect: QRectF, *,
                        selected: bool = False) -> None:
        """v1.0 全宽 28px 泳道内嵌仪表顶条：色条 + 名称/来源/单位 + 实时读数/统计 + [S][👁][···]。"""
        if rect.height() < LANE_HEADER_H + 4.0:
            return
        pal = theme_tokens.current()
        is_light = pal.mode == theme_tokens.LIGHT_MODE
        meta = self._signal_meta.get(key, {})
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        name = str(meta.get("signal") or key)
        is_calc = key.startswith("calc/")
        ch = meta.get("channel")
        msg = str(meta.get("message") or "")
        src_text = i18n.tr("计算信号") if is_calc else (f"Ch{ch} · {msg}" if ch and msg else msg)
        unit = self.effective_unit(key)
        flt = self._outlier_filters.get(key)
        flt_tag = ""
        if flt:
            rm = int(flt.get("removed") or 0)
            flt_tag = i18n.tr(f"滤-{rm}") if rm > 0 else i18n.tr("已过滤")

        w = float(self.width())
        hdr = QRectF(0.0, rect.top(), w, LANE_HEADER_H)

        name_font = _scaled_font(self.font(), -1.2, weight=QFont.Weight.DemiBold)
        sub_font = _scaled_font(self.font(), -2.0)
        mono_font = _scaled_font(self.font(), -1.8)
        mono_font.setFamily(theme_loader.mono_font_family())
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        name_fm = QFontMetrics(name_font)
        sub_fm = QFontMetrics(sub_font)
        mono_fm = QFontMetrics(mono_font)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 顶条全宽底板与底部分隔线
        painter.fillRect(hdr, QColor(pal.surface_header))
        if selected:
            sel_tint = QColor(pal.accent)
            sel_tint.setAlpha(14 if is_light else 22)
            painter.fillRect(hdr, sel_tint)
        painter.setPen(QPen(QColor(pal.plot_border), 1.0))
        painter.drawLine(QPointF(0.0, hdr.bottom()), QPointF(w, hdr.bottom()))

        # 左侧 4px 全高色条（可点击改色）
        color_rect = QRectF(0.0, hdr.top(), 14.0, hdr.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.color))
        painter.drawRect(QRectF(0.0, hdr.top(), 4.5, hdr.height()))
        self._lane_action_rects.append(("color", key, color_rect))

        # 右端微按钮区：[S] [👁] [···]（高分辨率截图模式自动剔除按钮）
        btn_y = hdr.top() + (LANE_HEADER_H - 20.0) * 0.5
        solo_rect = QRectF(w - 82.0, btn_y, 22.0, 20.0)
        if not self._screenshot_mode:
            more_rect = QRectF(w - 30.0, btn_y, 22.0, 20.0)
            eye_rect = QRectF(w - 56.0, btn_y, 22.0, 20.0)
            self._lane_action_rects.append(("style", key, more_rect))
            self._lane_action_rects.append(("hide", key, eye_rect))
            self._lane_action_rects.append(("solo", key, solo_rect))

            # 绘制 [S] 独奏
            is_solo = (len(self.visible_keys()) == 1 and len(self._keys) > 1 and self._visible.get(key, True))
            painter.setPen(QPen(QColor(pal.accent if is_solo else pal.border_hover), 1.0))
            painter.setBrush(QColor(pal.accent_soft_bg if is_solo else pal.control))
            painter.drawRoundedRect(solo_rect, 4.0, 4.0)
            s_font = _scaled_font(self.font(), -2.2, weight=QFont.Weight.Bold)
            painter.setFont(s_font)
            painter.setPen(QColor(pal.accent_soft_text if is_solo else pal.text_secondary))
            painter.drawText(solo_rect, int(Qt.AlignmentFlag.AlignCenter), "S")

            # 绘制 [👁] 隐藏按钮
            eye_pm = ui_icons.pixmap("eye", size=13, color=pal.icon_normal)
            painter.drawPixmap(
                QPointF(eye_rect.center().x() - 6.5, eye_rect.center().y() - 6.5),
                eye_pm,
            )

            # 绘制 [···] 曲线调参按钮
            more_pm = ui_icons.pixmap("more", size=13, color=pal.icon_normal)
            painter.drawPixmap(
                QPointF(more_rect.center().x() - 6.5, more_rect.center().y() - 6.5),
                more_pm,
            )

        # 实时读数 / 统计区（紧靠微按钮左侧，等宽数字；截图模式下贴右缘）
        right_edge = (w - 12.0) if self._screenshot_mode else (solo_rect.left() - 10.0)
        lo, hi = self._y_range(key)
        dec = self.effective_decimals(key)
        readout_segments = plot_enum.lane_values(
            lambda t: self._reading(key, t),
            self._cursor_a if self._ab_enabled else None,
            self._cursor_b if self._ab_enabled else None,
            self._cursor_c if self._single_cursor_enabled else None, self._hover_t,
            lo=lo, hi=hi, decimals=dec, unit=unit if self._is_enum(key) else "",
            primary=pal.text_primary, success=pal.success, warning=pal.warning,
        )

        # 轻量统计 min · avg · max（空间充足时显示在读数左侧）
        st = self._stats.get(key) or {}
        stats_str = ""
        if not st.get("pending") and int(st.get("count") or 0) > 0:
            s_min, s_max = st.get("vmin"), st.get("vmax")
            s_mean = st.get("vmean")
            if _finite(s_min) and _finite(s_max):
                if _finite(s_mean):
                    stats_str = (
                        f"min {_fmt_readout(float(s_min), lo, hi, decimals=dec)}"
                        f" · avg {_fmt_readout(float(s_mean), lo, hi, decimals=dec)}"
                        f" · max {_fmt_readout(float(s_max), lo, hi, decimals=dec)}"
                    )
                else:
                    stats_str = (
                        f"min {_fmt_readout(float(s_min), lo, hi, decimals=dec)}"
                        f" · max {_fmt_readout(float(s_max), lo, hi, decimals=dec)}"
                    )

        painter.setFont(mono_font)
        cur_rx = right_edge
        if readout_segments and w > 480.0:
            for seg_txt, seg_col in reversed(readout_segments):
                sw = float(mono_fm.horizontalAdvance(seg_txt)) + 4.0
                if cur_rx - sw < 220.0:
                    break
                painter.setPen(QColor(seg_col))
                painter.drawText(
                    QRectF(cur_rx - sw, hdr.top(), sw, LANE_HEADER_H),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    seg_txt,
                )
                cur_rx -= sw + 10.0
            if stats_str and cur_rx > 360.0:
                painter.setPen(QPen(QColor(pal.border_hover), 1.0))
                painter.drawLine(QPointF(cur_rx, hdr.top() + 7.0), QPointF(cur_rx, hdr.bottom() - 7.0))
                cur_rx -= 10.0
        if stats_str and cur_rx > 320.0:
            sw = float(mono_fm.horizontalAdvance(stats_str)) + 4.0
            if cur_rx - sw >= 240.0:
                painter.setPen(QColor(pal.text_muted))
                painter.drawText(
                    QRectF(cur_rx - sw, hdr.top(), sw, LANE_HEADER_H),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    stats_str,
                )
                cur_rx -= sw + 12.0

        # 左侧名称 / 来源 / 单位标签
        cur_x = 12.0
        left_limit = max(140.0, cur_rx - 8.0)
        if is_calc:
            f_rect = QRectF(cur_x, hdr.top() + 6.0, 18.0, 16.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(f_rect, 4.0, 4.0)
            f_font = QFont(self.font())
            f_font.setItalic(True)
            f_font.setBold(True)
            f_font.setPointSizeF(max(9.0, self.font().pointSizeF() - 1.5))
            painter.setFont(f_font)
            painter.setPen(QColor(pal.accent_soft_text))
            painter.drawText(f_rect, int(Qt.AlignmentFlag.AlignCenter), "ƒ")
            cur_x += 23.0

        unit_w = (sub_fm.horizontalAdvance(unit) + 12.0) if unit else 0.0
        flt_w = (sub_fm.horizontalAdvance(flt_tag) + 10.0) if flt_tag else 0.0
        avail_name = max(48, int(left_limit - cur_x - unit_w - flt_w - 10.0))
        elided_name = name_fm.elidedText(name, Qt.TextElideMode.ElideRight, avail_name)
        name_w = float(name_fm.horizontalAdvance(elided_name))
        painter.setFont(name_font)
        painter.setPen(QColor(pal.text_primary))
        painter.drawText(
            QRectF(cur_x, hdr.top(), name_w + 4.0, LANE_HEADER_H),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_name,
        )
        cur_x += name_w + 8.0

        if src_text and cur_x + 48.0 < left_limit - unit_w - flt_w:
            avail_src = max(36, int(left_limit - cur_x - unit_w - flt_w - 10.0))
            elided_src = sub_fm.elidedText(src_text, Qt.TextElideMode.ElideRight, avail_src)
            src_w = float(sub_fm.horizontalAdvance(elided_src))
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(
                QRectF(cur_x, hdr.top(), src_w + 2.0, LANE_HEADER_H),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                elided_src,
            )
            cur_x += src_w + 8.0

        if unit and cur_x + unit_w <= left_limit:
            u_rect = QRectF(cur_x, hdr.top() + 5.5, unit_w, 17.0)
            painter.setPen(QPen(QColor(pal.border), 0.9))
            painter.setBrush(QColor(pal.control))
            painter.drawRoundedRect(u_rect, 4.0, 4.0)
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.text_secondary))
            painter.drawText(u_rect, int(Qt.AlignmentFlag.AlignCenter), unit)
            cur_x += unit_w + 6.0

        if flt_tag and cur_x + flt_w <= left_limit:
            fl_rect = QRectF(cur_x, hdr.top() + 5.5, flt_w, 17.0)
            painter.setPen(QPen(QColor(pal.accent_soft_border), 0.9))
            painter.setBrush(QColor(pal.accent_soft_bg))
            painter.drawRoundedRect(fl_rect, 4.0, 4.0)
            painter.setFont(sub_font)
            painter.setPen(QColor(pal.accent_soft_text))
            painter.drawText(fl_rect, int(Qt.AlignmentFlag.AlignCenter), flt_tag)

        painter.restore()

    def _draw_center_message(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(theme_tokens.current().plot_axis_text))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def _view_is_cross_day(self) -> bool:
        """当前视图在绝对时间口径下是否跨越了自然日（00:00 边界）。"""
        if self._time_format != "absolute" or not self._t_min_str:
            return False
        dt0 = _abs_datetime(self._view[0], self._t_min_str)
        dt1 = _abs_datetime(self._view[1], self._t_min_str)
        return bool(dt0 is not None and dt1 is not None and dt0.date() != dt1.date())

    def _draw_time_grid(self, painter: QPainter, rect: QRectF) -> None:
        pal = theme_tokens.current()
        pen = QPen(QColor(pal.plot_grid))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        for tick in range(1, TICK_COUNT):
            fraction = tick / TICK_COUNT
            x = rect.left() + fraction * rect.width()
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

        # CANalyzer 风格：绝对时间跨天时在 00:00:00 边界绘制醒目的柔和跨日分割线
        if self._time_format == "absolute" and self._t_min_str and rect.width() > 40:
            t0, t1 = self._view
            span = t1 - t0
            if span > 1e-9:
                dt0 = _abs_datetime(t0, self._t_min_str)
                dt1 = _abs_datetime(t1, self._t_min_str)
                if dt0 is not None and dt1 is not None:
                    day_span = (dt1.date() - dt0.date()).days
                    if 1 <= day_span <= 31:
                        day_pen = QPen(QColor(pal.accent), 1.0)
                        day_pen.setStyle(Qt.PenStyle.DashLine)
                        c = day_pen.color()
                        c.setAlpha(115 if pal.mode == theme_tokens.DARK_MODE else 135)
                        day_pen.setColor(c)
                        painter.save()
                        painter.setPen(day_pen)
                        cur_mid = datetime(dt0.year, dt0.month, dt0.day) + timedelta(days=1)
                        while cur_mid <= dt1:
                            t_mid = t0 + (cur_mid - dt0).total_seconds()
                            frac = (t_mid - t0) / span
                            if 0.0 <= frac <= 1.0:
                                x = rect.left() + frac * rect.width()
                                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                            cur_mid += timedelta(days=1)
                        painter.restore()

    def _draw_grid(self, painter: QPainter, rect: QRectF) -> None:
        pen = QPen(QColor(theme_tokens.current().plot_grid))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        for tick in range(1, TICK_COUNT - 1):
            fraction = tick / (TICK_COUNT - 1)
            y = rect.bottom() - fraction * rect.height()
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

    def _single_enum_meta(self, keys: list[str]) -> dict | None:
        """仅当一条轴/泳道只含一个带 VAL_ 枚举的信号时返回其元数据。"""
        if not keys or len(keys) != 1:
            return None
        meta = self._signal_meta.get(keys[0])
        return meta if plot_enum.has_enum(meta) else None

    def _axis_tick_choices(self, meta: dict | None, lo: float, hi: float, count: int):
        """枚举信号优先用真实枚举值作刻度；否则回退常规 nice ticks。"""
        if meta is not None:
            values = plot_enum.enum_tick_values(meta, lo, hi)
            if len(values) >= 2:
                return values, plot_enum.tick_decimals(values)
        return _nice_ticks(lo, hi, count)

    def _axis_tick_label(
        self, meta: dict | None, value: float, decimals: int,
        width: float | None = None, font: QFont | None = None,
    ) -> str:
        text = _fmt_num(value, decimals)
        label = _lookup_enum_label(value, meta) if meta is not None else None
        if label:
            text = f"{text} {label}"
        if width is not None and text:
            metrics = QFontMetrics(font or _scaled_font(self.font(), -2.0))
            if metrics.horizontalAdvance(text) > width:
                elided = metrics.elidedText(
                    text, Qt.TextElideMode.ElideRight, max(8, int(width))
                )
                text = elided or text[:1]
        return text

    def _draw_axes(
        self, painter: QPainter, rect: QRectF, axes: list[dict],
        *, axis_keys: list[list[str]] | None = None,
    ) -> None:
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        painter.setFont(font)
        label_width = float(AXIS_WIDTH - 12)
        for axis_index, axis in enumerate(axes):
            x = rect.left() - axis_index * AXIS_WIDTH
            color = QColor(axis.get("color") or pal.plot_axis_text)
            pen = QPen(color)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            lo, hi = _safe_range(axis["vmin"], axis["vmax"])
            keys = (
                axis_keys[axis_index]
                if axis_keys is not None and axis_index < len(axis_keys)
                else []
            )
            enum_meta = None if axis.get("normalized") else self._single_enum_meta(keys)
            if axis.get("normalized"):
                ticks = [lo + (hi - lo) * tick / (TICK_COUNT - 1)
                         for tick in range(TICK_COUNT)]
                decimals = 0
            else:
                ticks, decimals = self._axis_tick_choices(enum_meta, lo, hi, TICK_COUNT)
            last_y = -1e9
            for value in ticks:
                y = rect.bottom() - (value - lo) / (hi - lo) * rect.height()
                clamped_y = max(rect.top() + 8.0, min(rect.bottom() - 8.0, y))
                if abs(clamped_y - last_y) < 14.0:
                    continue
                last_y = clamped_y
                painter.drawLine(QPointF(x - 4, y), QPointF(x + 2, y))
                label = (
                    f"{value:.0f}%" if axis.get("normalized")
                    else self._axis_tick_label(enum_meta, value, decimals, label_width, font)
                )
                painter.drawText(QRectF(x - AXIS_WIDTH + 2, clamped_y - 8, AXIS_WIDTH - 10, 16),
                                 int(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter), label)
            painter.drawText(QRectF(x - AXIS_WIDTH, rect.top() - 22, AXIS_WIDTH, 16),
                             int(Qt.AlignmentFlag.AlignCenter), str(axis.get("unit") or ""))

    def _draw_lane_axis(self, painter: QPainter, key: str, rect: QRectF) -> None:
        pal = theme_tokens.current()
        lo, hi = _safe_range(*self._y_range(key))
        top_y, bottom_y = self._lane_plot_bounds(rect)
        span_y = max(1.0, bottom_y - top_y)

        tick_font = _scaled_font(self.font(), -2.0)
        painter.setFont(tick_font)
        tick_pen = QPen(QColor(pal.plot_border), 1.0)
        text_color = QColor(pal.plot_axis_text)
        enum_meta = self._single_enum_meta([key])
        ticks, decimals = self._axis_tick_choices(enum_meta, lo, hi, 3)
        last_y = -1e9
        label_w = max(24.0, LANE_LEFT - 10.0)
        for value in sorted(ticks, reverse=True):
            y = bottom_y - (value - lo) / (hi - lo) * span_y
            clamped_y = max(rect.top() + LANE_HEADER_H + 8.0, min(rect.bottom() - 9.0, y))
            if clamped_y - last_y < 16.0:
                continue
            last_y = clamped_y
            painter.setPen(tick_pen)
            painter.drawLine(QPointF(rect.left() - 3.0, clamped_y),
                             QPointF(rect.left(), clamped_y))
            painter.setPen(text_color)
            painter.drawText(QRectF(2.0, clamped_y - 8.0, label_w, 16.0),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             self._axis_tick_label(enum_meta, value, decimals,
                                                   label_w - 4.0, tick_font))

    def _draw_time_axis(self, painter: QPainter, rect: QRectF, *, at_top: bool) -> None:
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        bold_font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        bold_metrics = QFontMetrics(bold_font)
        t0, t1 = self._view
        span = max(1e-12, t1 - t0)
        ticks, decimals = _nice_ticks(t0, t1, TICK_COUNT + 1)
        y = (rect.top() - 22.0) if at_top else (rect.bottom() + 6.0)

        is_abs = (self._time_format == "absolute" and bool(self._t_min_str))
        dt0 = _abs_datetime(t0, self._t_min_str) if is_abs else None
        dt1 = _abs_datetime(t1, self._t_min_str) if is_abs else None
        day_span = (dt1.date() - dt0.date()).days if (dt0 is not None and dt1 is not None) else 0
        cross_day = bool(dt0 is not None and dt1 is not None and day_span != 0)

        # CANalyzer 风格：绝对时间在时间轴左侧角标显示当前日期 / 跨天范围徽章
        if dt0 is not None and rect.left() >= 48.0:
            badge_font = _scaled_font(self.font(), -2.5, weight=QFont.Weight.DemiBold)
            badge_fm = QFontMetrics(badge_font)
            avail_left = max(46.0, rect.left() - 6.0)
            if cross_day:
                badge_text = (
                    f"{dt0.strftime('%m-%d')} +{day_span}天"
                    if avail_left < 116.0
                    else f"{dt0.strftime('%Y-%m-%d')} (+{day_span}天)"
                )
            else:
                badge_text = (
                    dt0.strftime("%Y-%m-%d")
                    if badge_fm.horizontalAdvance(dt0.strftime("%Y-%m-%d")) <= avail_left - 6
                    else dt0.strftime("%m-%d")
                )
            bw = min(avail_left, float(badge_fm.horizontalAdvance(badge_text) + 8))
            bx = max(2.0, rect.left() - bw - 4.0)
            badge_rect = QRectF(bx, y - 1.0, bw, 18.0)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor(pal.accent_soft_border if cross_day else pal.border), 0.9))
            painter.setBrush(QColor(pal.accent_soft_bg if cross_day else pal.surface_header))
            painter.drawRoundedRect(badge_rect, 4.0, 4.0)
            painter.setFont(badge_font)
            painter.setPen(QColor(pal.accent_soft_text if cross_day else pal.text_secondary))
            painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter),
                             badge_fm.elidedText(badge_text, Qt.TextElideMode.ElideRight, int(bw - 4)))
            painter.restore()

        tick_decimals = 0 if (is_abs and span >= 120.0) else decimals
        last_right = -1e9
        prev_date = None
        for t in ticks:
            fraction = (t - t0) / span
            if fraction < -0.02 or fraction > 1.02:
                continue
            dt_t = _abs_datetime(t, self._t_min_str) if is_abs else None
            date_changed = bool(dt_t is not None and prev_date is not None and dt_t.date() != prev_date)
            show_date = bool(cross_day and (prev_date is None or date_changed or span >= 86400.0))
            label = format_tick_time(
                t, self._time_format, self._t_min_str,
                decimals=tick_decimals, raw_min=self._raw_min,
                include_date=show_date,
            )
            use_highlight = bool(cross_day and (date_changed or (prev_date is None and show_date)))
            fm = bold_metrics if use_highlight else metrics
            x = rect.left() + max(0.0, min(1.0, fraction)) * rect.width()
            width = fm.horizontalAdvance(label) + 10
            left = min(max(rect.left(), x - width / 2.0), rect.right() - width)
            if left < last_right + 4.0:
                continue
            last_right = left + width
            painter.setFont(bold_font if use_highlight else font)
            painter.setPen(QColor(pal.accent if use_highlight else pal.plot_axis_text))
            painter.drawText(QRectF(left, y, width, 16),
                             int(Qt.AlignmentFlag.AlignCenter), label)
            if dt_t is not None:
                prev_date = dt_t.date()

    def _draw_series(self, painter: QPainter, key: str) -> None:
        entry = self._ensure_geometry(key)
        if entry is None:
            return
        style = self._styles.get(key) or SeriesStyle(series_color(0))
        color = QColor(style.color)
        highlighted = bool(self._highlight_key and self._highlight_key == key)
        selected = bool(self._selected_key and self._selected_key == key)
        emphasized = highlighted or selected
        dimmed = bool(self._highlight_key and self._highlight_key != key and self._mode != "lanes")
        if dimmed:
            color.setAlpha(78)
        base_width = max(0.5, float(getattr(style, "line_width", 1.5) or 1.5))
        pen = QPen(color)
        pen.setWidthF(base_width + 0.7 if emphasized else base_width)
        pen.setStyle(_qt_pen_style(getattr(style, "pen_style", "solid")))
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        active_style = entry.get("style", style.line_style)
        if active_style == "scatter":
            pts: QPolygonF = entry["scatter"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            r = max(2.0, base_width + 0.5) + (0.6 if emphasized else 0.0)
            for idx in range(pts.size()):
                pt = pts.at(idx)
                painter.drawEllipse(pt, r, r)
        else:
            plot_render_buffer.draw_envelope(painter, entry["path"])
            # 单点信号退化保护：即使折线/阶梯模式也画实心圆点，避免画布完全空白
            single_pt = entry.get("single_pt")
            if single_pt is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(single_pt, 3.2, 3.2)
        show_mean = self._show_mean if style.show_mean is None else bool(style.show_mean)
        if show_mean and active_style != "scatter" and not entry["mean"].isEmpty():
            mean_color = QColor(color)
            mean_color.setAlpha(42 if dimmed else MEAN_ALPHA)
            mean_pen = QPen(mean_color)
            mean_pen.setWidthF(max(0.9, base_width * 0.72))
            mean_pen.setCosmetic(True)
            painter.setPen(mean_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(entry["mean"])

    def _cursor_handle_top(self, rect: QRectF) -> float:
        """游标顶部抓手 Y 坐标：堆叠模式紧贴吸顶时间轴下方，叠加模式紧贴绘图区顶边。"""
        if self._is_stacked_mode():
            return max(rect.top() + 2.0, self._last_sticky_top + PLOT_TOP + 2.0)
        return rect.top() + 2.0

    def _draw_cursor_intersections(self, painter: QPainter, x: float, t_val: float,
                                   cursor_color: QColor) -> None:
        """在可见曲线上绘制游标交点圆点，拖动游尺时即时对准各曲线采样值。"""
        pal = theme_tokens.current()
        stroke_bg = QColor(pal.plot_bg)
        for key in self.waveform_viewport_keys():
            rect = self._rect_for_key(key)
            if rect is None or rect.width() <= 2 or rect.height() <= 2:
                continue
            style = self.style(key)
            reading = self._reading(key, t_val)
            val = None if reading.mixed else reading.value
            if val is None or not math.isfinite(val):
                continue
            lo, hi = _safe_range(*self._y_range(key))
            if self._is_stacked_mode():
                top_y, bot_y = self._lane_plot_bounds(rect)
            else:
                top_y, bot_y = rect.top(), rect.bottom()
            span_y = max(1e-12, bot_y - top_y)
            py = bot_y - (val - lo) / (hi - lo) * span_y
            if not (rect.top() - 2.0 <= py <= rect.bottom() + 2.0):
                continue
            painter.setPen(QPen(stroke_bg, 1.6))
            painter.setBrush(QColor(style.color))
            painter.drawEllipse(QPointF(x, py), 3.8, 3.8)

    def _draw_cursors(self, painter: QPainter, rect: QRectF) -> None:
        """绘制单游尺 C 与 A/B 双游标（纯拖拽抓手 + 区间着色 + 曲线交点）。"""
        if rect.width() <= 1:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0, weight=QFont.Weight.DemiBold)
        time_font = _scaled_font(self.font(), -2.5)
        time_fm = QFontMetrics(time_font)
        handle_y = self._cursor_handle_top(rect)
        cross_day = self._view_is_cross_day()
        decimals = max(2, min(6, -int(math.floor(math.log10(span))) + 2)) if span > 0 else 3
        if self._time_format == "absolute" and span >= 120.0:
            decimals = min(decimals, 1)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 当 A/B 双游标同时就位时，在区间内叠一层极轻的半透明高亮带
        if self._cursor_a is not None and self._cursor_b is not None:
            xa = rect.left() + (self._cursor_a - self._view[0]) / span * rect.width()
            xb = rect.left() + (self._cursor_b - self._view[0]) / span * rect.width()
            x_lo = max(rect.left(), min(xa, xb))
            x_hi = min(rect.right(), max(xa, xb))
            if x_hi > x_lo:
                band = QColor(pal.accent)
                band.setAlpha(18 if pal.mode == theme_tokens.DARK_MODE else 14)
                painter.fillRect(QRectF(x_lo, rect.top(), x_hi - x_lo, rect.height()), band)

        single_col = "#22D3EE" if pal.mode == theme_tokens.DARK_MODE else "#0891B2"
        cursor_specs = (
            ("A", self._cursor_a, pal.accent),
            ("B", self._cursor_b, pal.warning),
            ("C", self._cursor_c, single_col),
        )
        for tag, t_val, col_hex in cursor_specs:
            if t_val is None:
                continue
            x = rect.left() + (t_val - self._view[0]) / span * rect.width()
            if not (rect.left() - 1 <= x <= rect.right() + 1):
                continue
            active = (self._dragging_cursor == tag or self._hovered_cursor == tag)
            c = QColor(col_hex)
            pen = QPen(c, 2.2 if active else 1.5)
            pen.setStyle(Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

            # 曲线交点圆点
            self._draw_cursor_intersections(painter, x, t_val, c)

            # 顶部可拖拽抓手胶囊
            badge_w = 22.0 if active else 20.0
            badge_h = 18.0
            bx = max(rect.left() + 1.0, min(rect.right() - badge_w - 1.0, x - badge_w * 0.5))
            badge = QRectF(bx, handle_y, badge_w, badge_h)
            if active:
                painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(c)
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), tag)

            # 正在拖拽该游标时，紧邻抓手显示实时 X 时间角标
            if self._dragging_cursor == tag:
                t_text = format_tick_time(
                    t_val, self._time_format, self._t_min_str,
                    decimals=decimals, raw_min=self._raw_min,
                    include_date=cross_day,
                )
                tw = time_fm.horizontalAdvance(t_text) + 10.0
                tx = badge.right() + 4.0
                if tx + tw > rect.right() - 2.0:
                    tx = max(rect.left() + 2.0, badge.left() - tw - 4.0)
                t_rect = QRectF(tx, handle_y, tw, badge_h)
                bg = QColor(pal.surface)
                bg.setAlpha(238)
                painter.setPen(QPen(c, 1.0))
                painter.setBrush(bg)
                painter.drawRoundedRect(t_rect, 4.0, 4.0)
                painter.setFont(time_font)
                painter.setPen(QColor(pal.text_primary))
                painter.drawText(t_rect, int(Qt.AlignmentFlag.AlignCenter), t_text)
        painter.restore()

    def _draw_ab_cursors(self, painter: QPainter, rect: QRectF) -> None:
        """兼容旧调用名。"""
        self._draw_cursors(painter, rect)

    def _draw_hover_hud(self, painter: QPainter, rect: QRectF) -> None:
        """十字线时间角标：堆叠模式贴靠顶部粘性时间轴，叠加模式贴靠绘图区底部。"""
        hover_t = self._hover_t
        if hover_t is None or self._hover_pos is None or rect.width() < 120:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        x = rect.left() + (hover_t - self._view[0]) / span * rect.width()
        if not (rect.left() <= x <= rect.right()):
            return
        pal = theme_tokens.current()
        font = _scaled_font(self.font(), -2.0)
        metrics = QFontMetrics(font)
        decimals = max(2, min(6, -int(math.floor(math.log10(span))) + 2)) if span > 0 else 3
        text = format_tick_time(hover_t, self._time_format, self._t_min_str,
                                decimals=decimals, raw_min=self._raw_min,
                                include_date=self._view_is_cross_day())
        for label, key in self._readout_groups():
            if self._is_enum(key):
                reading = self._reading(key, hover_t)
                if reading.value is not None or reading.label:
                    text += f"   {label}: {reading.legend(self.effective_decimals(key), unit=self.effective_unit(key), limit=16)}"
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(1, int(rect.width() - 20)))
        tw = metrics.horizontalAdvance(text) + 12
        th = 18
        bx = min(max(rect.left() + 4.0, x - tw / 2.0), rect.right() - tw - 4.0)
        if not self._is_stacked_mode():
            by = rect.bottom() - th - 4.0
        else:
            by = self._last_sticky_top + max(3.0, (PLOT_TOP - th) * 0.5)
        painter.save()
        painter.setFont(font)
        bg = QColor(pal.surface)
        bg.setAlpha(232)
        painter.setPen(QPen(QColor(pal.border_hover), 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(QRectF(bx, by, tw, th), 4.0, 4.0)
        painter.setPen(QColor(pal.text_primary))
        painter.drawText(QRectF(bx, by, tw, th), int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()

    def _draw_crosshair(self, painter: QPainter, rect: QRectF) -> None:
        hover_t = self._hover_t
        if hover_t is None or rect.width() <= 1:
            return
        span = max(1e-12, self._view[1] - self._view[0])
        x = rect.left() + (hover_t - self._view[0]) / span * rect.width()
        if not (rect.left() - 1 <= x <= rect.right() + 1):
            return
        pen = QPen(QColor(theme_tokens.current().plot_crosshair))
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        if self._hover_pos is not None:
            y = max(rect.top(), min(rect.bottom(), self._hover_pos.y()))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

    def _selection_rect(self) -> QRectF:
        if self._select_anchor is None or self._select_pos is None:
            return QRectF()
        box = QRectF(self._select_anchor, self._select_pos).normalized()
        plot = self._time_rect()
        if plot.width() <= 1 or plot.height() <= 1:
            return QRectF()
        return box.intersected(plot)

    def _selection_is_x_only(self, box: QRectF) -> bool:
        """纵向不足 16px，或堆叠模式下跨越多条车道时，仅缩放时间轴（避免误截断各车道 Y 轴导致曲线消失）。"""
        if box.height() < 16.0:
            return True
        if self._mode == "lanes":
            hit_lanes = sum(
                1 for _key, lane in self._lane_rects()
                if min(lane.bottom(), box.bottom()) - max(lane.top(), box.top()) >= 4.0
            )
            if hit_lanes >= 2:
                return True
        elif self._mode == "unit_lanes":
            hit_lanes = sum(
                1 for _u, _keys, lane in self._unit_lane_rects()
                if min(lane.bottom(), box.bottom()) - max(lane.top(), box.top()) >= 4.0
            )
            if hit_lanes >= 2:
                return True
        return False

    def _draw_selection(self, painter: QPainter) -> None:
        """B：虚线框 + 半透明填充；纵向不足 16px 或跨车道时自动切换为水平仅缩放时间轴。"""
        box = self._selection_rect()
        if box.width() < 1:
            return
        plot = self._time_rect()
        x_only = self._selection_is_x_only(box)
        draw_box = QRectF(box.left(), plot.top(), box.width(), plot.height()) if x_only else box
        if draw_box.height() < 1:
            return
        pal = theme_tokens.current()
        painter.save()
        painter.setClipRect(plot)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(*pal.plot_select_fill)))
        painter.drawRect(draw_box)
        pen = QPen(QColor(pal.plot_select_stroke))
        pen.setStyle(Qt.PenStyle.DashLine)
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(draw_box)
        if x_only and draw_box.width() > 64:
            font = _scaled_font(self.font(), -2.0)
            painter.setFont(font)
            painter.setPen(QColor(pal.plot_select_stroke))
            painter.drawText(QRectF(draw_box.left(), draw_box.top() + 4, draw_box.width(), 16),
                             int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                             i18n.tr("仅缩放时间轴"))
        painter.restore()

    # ------------------------------------------------- 固定读数条 ----
    def _signal_label(self, key: str) -> str:
        meta = self._signal_meta.get(key, {})
        return str(meta.get("signal") or key)

    def _readout_groups(self) -> list[tuple[str, str]]:
        """所有三种模式下均返回全部可见信号（避免叠加模式只显示第 1 条信号值）。"""
        return [(self._signal_label(key), key) for key in self.visible_keys()]

    def _is_enum(self, key: str) -> bool:
        return plot_enum.has_enum(self._signal_meta.get(key))

    def _has_visible_enum(self) -> bool:
        return any(self._is_enum(key) for key in self.visible_keys())

    def _reading(self, key: str, t: float | None) -> plot_enum.Reading:
        if t is None:
            return plot_enum.EMPTY
        meta = self._signal_meta.get(key)
        if plot_enum.has_enum(meta):
            if self._session is not None:
                return plot_enum.real_reading(self._enum_query.value(key, t), meta)
            tolerance = (self._view[1] - self._view[0]) / max(1.0, self._time_rect().width()) * 0.51
            return self._enum_buckets.reading(key, t, meta, tolerance)
        cache = self._cache.get(key)
        value = (self._point_readouts.value(key, t) if cache is None else
                 self._sample_at_time(cache, t, line_style=self.style(key).line_style))
        return plot_enum.Reading(value)

    def _hover_reading(self, key: str) -> plot_enum.Reading:
        if self._is_enum(key) and self._hover_pos is None and not self._external_hover:
            return plot_enum.EMPTY
        return self._reading(key, self._readout_t)

    @staticmethod
    def _bucket_sample(cache: SeriesCache, index: int) -> float | None:
        """桶读数：mean 优先，缺失时退回 min/max 中点；空桶向两侧再看 4 个。"""
        if index < 0:
            return None
        for offset in (0, -1, 1, -2, 2, -3, 3, -4, 4):
            position = index + offset
            if position < 0 or position >= len(cache.times):
                continue
            value = cache.means[position] if position < len(cache.means) else None
            if _finite(value):
                return float(value)
            low = cache.mins[position] if position < len(cache.mins) else None
            high = cache.maxs[position] if position < len(cache.maxs) else None
            if _finite(low) and _finite(high):
                return (float(low) + float(high)) / 2.0
            if _finite(low):
                return float(low)
            if _finite(high):
                return float(high)
        return None

    @classmethod
    def _sample_at_time(cls, cache: SeriesCache | None, t: float, *,
                        line_style: str = "line") -> float | None:
        """按时间取读数：优先命中窗口内桶；窗口内无样本时用左右边界锚点插值/保持。"""
        if cache is None:
            return None
        if cache.times:
            val = cls._bucket_sample(cache, cls._nearest_index(cache.times, t))
            if val is not None:
                return val
        la, ra = cache.left_anchor, cache.right_anchor
        if line_style == "step":
            if la is not None and math.isfinite(la[1]):
                return float(la[1])
            return None
        if la is not None and ra is not None and ra[0] > la[0]:
            v = la[1] + (ra[1] - la[1]) * ((t - la[0]) / (ra[0] - la[0]))
            return float(v) if math.isfinite(v) else None
        if la is not None and math.isfinite(la[1]):
            return float(la[1])
        if ra is not None and math.isfinite(ra[1]):
            return float(ra[1])
        return None

    def _readout_text(self) -> str:
        """E：``t = …`` + 各可见信号实时数值；若激活单游尺 C 或 A/B 双游标则展示游标读数。"""
        parts: list[str] = []
        if self._cursor_a is not None and self._cursor_b is not None:
            dt = self._cursor_b - self._cursor_a
            abs_dt = abs(dt)
            dt_str = _format_delta_time(dt)
            freq_str = f" ({1.0 / abs_dt:.2f} Hz)" if abs_dt > 1e-9 else ""
            parts.append(f"Δt(A→B) = {dt_str}{freq_str}")
            for label, key in self._readout_groups()[:4]:
                a, b = self._reading(key, self._cursor_a), self._reading(key, self._cursor_b)
                delta = plot_enum.difference(a, b)
                lo, hi = self._y_range(key)
                dec = self.effective_decimals(key)
                if self._is_enum(key):
                    unit = self.effective_unit(key)
                    parts.append(f"{label}: A {a.canvas(lo, hi, decimals=dec, unit=unit)}  B {b.canvas(lo, hi, decimals=dec, unit=unit)}")
                if delta is not None:
                    parts.append(f"Δ{label} = {_fmt_readout(delta, lo, hi, decimals=dec)}")
            return "   ".join(parts)
        ref_t = self._cursor_c if (self._single_cursor_enabled and self._cursor_c is not None) else self._readout_t
        if ref_t is None or not self._keys:
            if self._ab_enabled:
                return "A/B 游标模式：直接拖动图中 A / B 竖线调整测量区间（Esc 清除）"
            if self._single_cursor_enabled:
                return "单游尺模式：直接拖动图中 C 竖线查看 X/Y 读数"
            return ""
        span = max(1e-12, self._view[1] - self._view[0])
        decimals = max(3, min(6, -int(math.floor(math.log10(span))) + 2))
        prefix = "C" if (self._single_cursor_enabled and self._cursor_c is not None) else "t"
        parts.append(
            f"{prefix} = {format_tick_time(ref_t, self._time_format, self._t_min_str, decimals=decimals, raw_min=self._raw_min, include_date=self._view_is_cross_day())}"
        )
        groups = self._readout_groups()
        shown = 0
        for label, key in groups:
            reading = self._reading(key, ref_t) if prefix == "C" else self._hover_reading(key)
            if reading.value is None and not reading.label:
                continue
            lo, hi = self._y_range(key)
            val_txt = reading.canvas(lo, hi, decimals=self.effective_decimals(key),
                                     unit=self.effective_unit(key) if self._is_enum(key) else "")
            parts.append(f"{label} = {val_txt}")
            shown += 1
            if shown >= 10:
                remaining = len(groups) - shown
                if remaining > 0:
                    parts.append(f"… +{remaining}")
                break
        return "   ".join(parts)

    def _cursor_data_payload(self) -> dict:
        """构造结构化游标读数负载（含单游尺 C、A/B 双游标与全部可见信号，不访问内核）。"""
        cc = self._cursor_c
        ca = self._cursor_a
        cb = self._cursor_b
        dt: float | None = None
        freq_hz: float | None = None
        if ca is not None and cb is not None:
            dt = float(cb - ca)
            if abs(dt) > 1e-12:
                freq_hz = 1.0 / abs(dt)
        hover_t = self._readout_t
        rows: list[dict] = []
        row_by_key: dict[str, dict] = {}
        for key in self.readout_keys():
            meta = self._signal_meta.get(key, {})
            style = self.style(key)
            row = {
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.effective_unit(key),
                "decimals": self.effective_decimals(key),
                "color": style.color,
                "visible": bool(self._visible.get(key, False)),
                **plot_enum.payload_values(self._hover_reading(key), self._reading(key, cc),
                                           self._reading(key, ca), self._reading(key, cb),
                                           enumerated=plot_enum.has_enum(meta)),
            }
            rows.append(row)
            row_by_key[key] = row
        # 实时读数表列出全部已选信号（含已隐藏的）：隐藏信号保留一个眼睛关闭的行，
        # 方便在表内再次点眼睛显示；其数值列留空，不参与读数查询。
        live_rows: list[dict] = []
        for key in self._keys:
            row = row_by_key.get(key)
            if row is None:
                meta = self._signal_meta.get(key, {})
                style = self.style(key)
                row = {
                    "key": key,
                    "name": str(meta.get("signal") or key),
                    "unit": self.effective_unit(key),
                    "decimals": self.effective_decimals(key),
                    "color": style.color,
                    "visible": bool(self._visible.get(key, False)),
                    **plot_enum.payload_values(
                        plot_enum.EMPTY, plot_enum.EMPTY, plot_enum.EMPTY, plot_enum.EMPTY,
                        enumerated=plot_enum.has_enum(meta)),
                }
            live_rows.append(row)
        return {
            "single_enabled": bool(self._single_cursor_enabled),
            "cursor_c": cc,
            "ab_enabled": bool(self._ab_enabled),
            "cursor_a": ca,
            "cursor_b": cb,
            "dt": dt,
            "freq_hz": freq_hz,
            "hover_t": hover_t,
            "time_format": self._time_format,
            "t_min_str": self._t_min_str or "",
            "raw_min": float(self._raw_min),
            "cross_day": self._view_is_cross_day(),
            "rows": rows,
            "live_rows": live_rows,
        }

    def _publish_readout(self) -> None:
        if self._session is not None:
            readout_keys = self.readout_keys()
            keys = [key for key in readout_keys if self._is_enum(key)]
            point_keys = [key for key in readout_keys if key in self._active_keys
                          and key not in self._cache and not self._is_enum(key)]
            self._point_readouts.request(
                point_keys, (self._readout_t, self._cursor_c, self._cursor_a, self._cursor_b),
                mode=(self._data_version, self._time_format),
                offset=self._raw_min if self._time_format == "unix_s" else 0.0,
            )
            self._enum_query.request(
                keys, (self._readout_t if self._hover_pos is not None or self._external_hover else None,
                       self._cursor_c, self._cursor_a, self._cursor_b),
                mode=(self._time_format, self._mode, self._single_cursor_enabled, self._ab_enabled,
                      frozenset(key for key in keys if not self._signal_meta[key].get("cached", True))),
                offset=self._raw_min if self._time_format == "unix_s" else 0.0,
            )
        self._emit_readout()

    def reset_enum_tab(self) -> None:
        self._enum_query.invalidate()
        if self._has_visible_enum():
            self._hover_t = self._hover_pos = None
            self._emit_readout()

    def _enum_samples_ready(self) -> None:
        self._emit_readout()
        self.update()

    def _emit_readout(self) -> None:
        try:
            self.readout_changed.emit(self._readout_text())
            self.cursor_data_changed.emit(self._cursor_data_payload())
        except RuntimeError:  # 窗口正在销毁
            return

    @staticmethod
    def _nearest_index(times: list, t: float) -> int:
        if not times:
            return -1
        position = bisect.bisect_left(times, t)
        if position <= 0:
            return 0
        if position >= len(times):
            return len(times) - 1
        before, after = times[position - 1], times[position]
        return position if abs(after - t) < abs(before - t) else position - 1

    # ----------------------------------------------------------- 交互 ----
    def event(self, ev) -> bool:  # noqa: N802 - Qt 命名
        if ev.type() == QEvent.Type.NativeGesture:
            if getattr(ev, "gestureType", None) and ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                val = max(-0.8, min(2.0, float(ev.value())))
                factor = math.exp(-val * 1.5)
                self.pinch_zoom_at(ev.position(), factor)
                ev.accept()
                return True
        return super().event(ev)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.AltModifier:
            # Alt + 滚轮交给外层 PlotScrollArea 纵向滚动多车道。
            event.ignore()
            return
        delta = event.angleDelta()
        dx, dy = delta.x(), delta.y()
        if dx == 0 and dy == 0:
            pdelta = event.pixelDelta()
            dx, dy = pdelta.x(), pdelta.y()
        if is_trackpad_wheel_event(event):
            if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
                # Cmd/Ctrl + 触控板双指上下滑作为捏合缩放的备用手势
                self.wheel_at(event.position(), wheel_zoom_delta(event))
                event.accept()
                return
            if abs(dx) > abs(dy) and dx != 0:
                # 触控板双指横向滑动：平滑平移时间轴
                self.pan_pixels(dx * 0.65, fetch=True, coarse=True)
                event.accept()
                return
            # 触控板双指纵向滑动：交给外层 PlotScrollArea 纵向滚动多泳道
            event.ignore()
            return
        if abs(dx) > abs(dy) and dx != 0:
            self.pan_pixels(dx * 0.65, fetch=True, coarse=True)
            event.accept()
            return
        if (mods & Qt.KeyboardModifier.ShiftModifier) and dy != 0:
            # Shift + 滚轮：横向平移时间轴
            self.pan_pixels(dy * 0.65, fetch=True, coarse=True)
            event.accept()
            return
        self.wheel_at(event.position(), wheel_zoom_delta(event))
        event.accept()

    def pinch_zoom_at(self, position: QPointF, factor: float) -> None:
        """按区域语义执行连续缩放（供 macOS 双指捏合与滚轮复用）。"""
        if not math.isfinite(factor) or factor <= 0.0:
            return
        if self._time_axis_band().contains(position):
            self.zoom_at(factor, position.x(), fetch=True, coarse=True)
            return
        for _axis_id, keys, band in self._y_axis_bands():
            if not keys or band.width() <= 1 or band.height() <= 1:
                continue
            if not band.contains(position):
                continue
            if self._is_stacked_mode():
                top_b, bot_b = self._lane_plot_bounds(band)
                span_b = max(1.0, bot_b - top_b)
                fraction = (bot_b - position.y()) / span_b
            else:
                # fraction：底边 = 0（lo），顶边 = 1（hi），与锚点公式一致。
                fraction = (band.bottom() - position.y()) / band.height()
            self._zoom_y_axis(keys, factor, fraction)
            return
        self.zoom_at(factor, position.x(), fetch=True, coarse=True)

    def wheel_at(self, position: QPointF, delta: int) -> None:
        """A：X 轴带只缩 X；Y 轴带只缩该轴的 Y；其他区域保持整体缩放。"""
        if not delta:
            return
        # 标准鼠标滚轮一格 ±120 → 0.8 / 1.25；高精度设备小步长按比例平滑缩放。
        steps = max(0.15, min(2.0, abs(float(delta)) / 120.0))
        factor = (0.8 ** steps) if delta > 0 else (1.25 ** steps)
        self.pinch_zoom_at(position, factor)

    def _hit_lane_key(self, position: QPointF) -> str | None:
        """命中检测：优先精确命中信号图例胶囊，再按曲线纵坐标距离匹配。"""
        pill_key = self._hit_unit_pill_key(position)
        if pill_key is not None:
            return pill_key
        y = position.y()
        if self._mode == "lanes":
            rect_t = self._time_rect()
            span = max(1e-12, self._view[1] - self._view[0])
            t_click = (
                self._view[0]
                + max(0.0, min(1.0, (position.x() - rect_t.left()) / max(1.0, rect_t.width()))) * span
            )
            for _lbl, keys, rect, _is_grp in self._lane_group_rects():
                if rect.top() <= y <= rect.bottom():
                    if len(keys) <= 1:
                        return keys[0] if keys else None
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    span_y = max(1.0, bot_y - top_y)
                    best_key = keys[0]
                    best_dist = float("inf")
                    for k in keys:
                        cache = self._cache.get(k)
                        if cache is None:
                            continue
                        val = self._sample_at_time(cache, t_click, line_style=self.style(k).line_style)
                        if val is None or not math.isfinite(val):
                            continue
                        py = bot_y - (val - lo) / max(1e-12, hi - lo) * span_y
                        dist = abs(py - y)
                        if dist < best_dist:
                            best_dist = dist
                            best_key = k
                    return best_key
            return None
        if self._mode == "unit_lanes":
            rect_t = self._time_rect()
            span = max(1e-12, self._view[1] - self._view[0])
            t_click = (
                self._view[0]
                + max(0.0, min(1.0, (position.x() - rect_t.left()) / max(1.0, rect_t.width()))) * span
            )
            for _unit, keys, rect in self._unit_lane_rects():
                if rect.top() <= y <= rect.bottom():
                    if len(keys) <= 1:
                        return keys[0] if keys else None
                    # 选取纵坐标最接近点击位置的曲线
                    lo, hi = _safe_range(*self._y_range(keys[0]))
                    top_y, bot_y = self._lane_plot_bounds(rect)
                    span_y = max(1.0, bot_y - top_y)
                    best_key = keys[0]
                    best_dist = float("inf")
                    for k in keys:
                        val = self._sample_at_time(self._cache.get(k), t_click,
                                                   line_style=self.style(k).line_style)
                        if val is None:
                            continue
                        py = bot_y - (val - lo) / (hi - lo) * span_y
                        dist = abs(py - y)
                        if dist < best_dist:
                            best_dist = dist
                            best_key = k
                    return best_key
            return None
        return None

    def _hit_test_cursor(self, pos: QPointF) -> str | None:
        """游标拖拽命中检测：命中 C / A / B 竖线（±9px）或顶部抓手（±16px）。"""
        rect = self._time_rect()
        if rect.width() <= 1:
            return None
        span = max(1e-12, self._view[1] - self._view[0])
        handle_y = self._cursor_handle_top(rect)
        in_handle_y = (handle_y - 6.0 <= pos.y() <= handle_y + 24.0)
        in_line_y = (rect.top() - 4.0 <= pos.y() <= rect.bottom() + 4.0)
        if not (in_handle_y or in_line_y):
            return None
        best_tag: str | None = None
        best_dx = float("inf")
        for tag, t_val in (("C", self._cursor_c), ("A", self._cursor_a), ("B", self._cursor_b)):
            if t_val is None:
                continue
            cx = rect.left() + (t_val - self._view[0]) / span * rect.width()
            if not (rect.left() - 12.0 <= cx <= rect.right() + 12.0):
                continue
            dx = abs(pos.x() - cx)
            tol = 16.0 if in_handle_y else 9.0
            if dx <= tol and dx < best_dx:
                best_dx = dx
                best_tag = tag
        return best_tag

    def _hit_lane_action(self, position: QPointF) -> tuple[str, str, QRectF] | None:
        """命中泳道内嵌顶条上的快捷按钮（改色 / 独奏 / 隐藏 / 曲线调参）。"""
        for action, key, rect in self._lane_action_rects:
            if rect.adjusted(-2.0, -2.0, 2.0, 2.0).contains(position):
                return (action, key, rect)
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if (event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            hit_act = self._hit_lane_action(position)
            if hit_act is not None:
                action, key, rect = hit_act
                self.set_selected_key(key)
                self.series_clicked.emit(key)
                if action == "solo":
                    self.lane_solo_requested.emit(key)
                elif action == "hide":
                    self.lane_hide_requested.emit(key)
                elif action == "color":
                    self.lane_color_requested.emit(key)
                elif action == "style":
                    gpos = self.mapToGlobal(QPoint(int(rect.right()), int(rect.bottom() + 4)))
                    self.lane_style_requested.emit(key, gpos)
                event.accept()
                return
            swatch_key = self._hit_unit_pill_swatch(position)
            if swatch_key is not None:
                self.set_selected_key(swatch_key)
                self.series_clicked.emit(swatch_key)
                self.lane_color_requested.emit(swatch_key)
                event.accept()
                return
            hit_cursor = self._hit_test_cursor(position)
            if hit_cursor is not None:
                # 单游尺 C 与 A/B 双游标均采用纯拖拽，空白区单击不再跳位。
                self._dragging_cursor = hit_cursor
                self._hovered_cursor = hit_cursor
                self.setCursor(Qt.CursorShape.SplitHCursor)
                self.update()
                event.accept()
                return
            hit_sep = self._hit_lane_separator(position)
            if hit_sep is not None:
                mode_tag, sep_idx, lane_ids, orig_heights = hit_sep
                self._dragging_lane_sep = (mode_tag, sep_idx, float(position.y()), lane_ids, orig_heights)
                self.setCursor(Qt.CursorShape.SplitVCursor)
                event.accept()
                return
        shift_left = (event.button() == Qt.MouseButton.LeftButton
                      and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        if shift_left or event.button() == Qt.MouseButton.RightButton:
            # B：先判选框状态，再判平移 anchor；两个状态机互斥。
            self._drag_anchor = None
            self._drag_moved = False
            self._select_anchor = position
            self._select_pos = position
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            event.accept()
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._select_anchor = None
            self._select_pos = None
            self._drag_anchor = position
            self._drag_moved = False
            self._drag_view = [self._view[0], self._view[1]]
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        position = event.position()
        if self._dragging_lane_sep is not None:
            mode_tag, sep_idx, start_y, lane_ids, orig_heights = self._dragging_lane_sep
            state = self._lane_heights if mode_tag == "lanes" else self._unit_lane_heights
            state.apply_drag(lane_ids, orig_heights, sep_idx, float(position.y()) - start_y)
            self._invalidate_layout()
            self.update()
            event.accept()
            return
        if self._dragging_cursor is not None:
            rect = self._time_rect()
            if rect.width() > 1:
                fraction = max(0.0, min(1.0, (position.x() - rect.left()) / rect.width()))
                t_val = self._view[0] + fraction * (self._view[1] - self._view[0])
                if self._dragging_cursor == "C":
                    self._cursor_c = t_val
                elif self._dragging_cursor == "A":
                    self._cursor_a = t_val
                elif self._dragging_cursor == "B":
                    self._cursor_b = t_val
                self._readout_t = t_val
                if self._has_visible_enum():
                    self._hover_pos = position
                    self._hover_t = t_val
                self._publish_readout()
                self.update()
            event.accept()
            return
        if self._select_anchor is not None:
            # 框选期间只画框，绝不动 _view（否则每次 move 都重建全部 QPainterPath）。
            self._select_pos = position
            self.update()
            return
        if self._drag_anchor is not None:
            dx = position.x() - self._drag_anchor.x()
            dy = position.y() - self._drag_anchor.y()
            if not self._drag_moved:
                if abs(dx) < 3.0 and abs(dy) < 3.0:
                    return
                self._drag_moved = True
                self._push_undo()
            rect = self._time_rect()
            if rect.width() > 1:
                span = self._drag_view[1] - self._drag_view[0]
                shift = -dx / rect.width() * span
                self._view = [self._drag_view[0] + shift, self._drag_view[1] + shift]
                self._prune_view()
                self._schedule_coarse_fetch()
                self._schedule_refine()
            return
        hit_cursor = self._hit_test_cursor(position)
        hit_act = self._hit_lane_action(position) if hit_cursor is None else None
        hit_sep = self._hit_lane_separator(position) if (hit_cursor is None and hit_act is None) else None
        hit_pill = self._hit_unit_pill_key(position) if (hit_cursor is None and hit_act is None and hit_sep is None) else None
        if hit_cursor != self._hovered_cursor:
            self._hovered_cursor = hit_cursor
        if hit_cursor is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        elif hit_sep is not None:
            self.setCursor(Qt.CursorShape.SplitVCursor)
        elif hit_act is not None or hit_pill is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        rect = self._time_rect()
        fraction = (position.x() - rect.left()) / max(1.0, rect.width())
        if -0.05 <= fraction <= 1.05:
            self._external_hover = False
            self._hover_t = self._view[0] + max(0.0, min(1.0, fraction)) * (
                self._view[1] - self._view[0])
            self._hover_pos = position
            self._readout_t = self._hover_t
            self._publish_readout()
        else:
            self._hover_t = None
            self._hover_pos = None
            if self._has_visible_enum():
                self._publish_readout()
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        release = event.button()
        if self._dragging_lane_sep is not None and release == Qt.MouseButton.LeftButton:
            self._dragging_lane_sep = None
            hit_sep = self._hit_lane_separator(event.position())
            self.setCursor(
                Qt.CursorShape.SplitVCursor if hit_sep is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.lane_heights_changed.emit()
            event.accept()
            return
        if self._dragging_cursor is not None and release == Qt.MouseButton.LeftButton:
            self._dragging_cursor = None
            hit = self._hit_test_cursor(event.position())
            self._hovered_cursor = hit
            self.setCursor(
                Qt.CursorShape.SplitHCursor if hit is not None
                else Qt.CursorShape.ArrowCursor
            )
            self._publish_readout()
            self.update()
            event.accept()
            return
        if self._select_anchor is not None and release in (
                Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            anchor = self._select_anchor
            position = self._select_pos if self._select_pos is not None else anchor
            self._select_anchor = None
            self._select_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if (release == Qt.MouseButton.RightButton
                    and abs(position.x() - anchor.x()) < 4.0
                    and abs(position.y() - anchor.y()) < 4.0):
                self._last_context_pos = QPointF(position)
                self.update()
                self.context_menu_requested.emit(event.globalPosition().toPoint())
                event.accept()
                return
            self._commit_selection(anchor, position)
            self.update()
            event.accept()
            return
        if release in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            was_dragging = self._drag_anchor is not None
            did_move = self._drag_moved
            self._drag_anchor = None
            self._drag_moved = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_dragging and did_move:
                # 先提交最后一帧粗粒度视图，再在停手后异步精化。
                self._pan_timer.stop()
                self._flush_pending_coarse_fetch()
                self._schedule_refine()
                self._publish_readout()
            elif release == Qt.MouseButton.LeftButton and was_dragging and not did_move:
                # 纯点击（无拖动）：先检查是否点中 Y 轴刻度区（自动联动「坐标轴与视图」Y 轴范围），再检查曲线。
                y_hit = plot_y_range.hit_y_axis(self, event.position())
                if y_hit is not None:
                    y_keys = y_hit[1]
                    if y_keys:
                        self.set_selected_key(y_keys[0])
                        self.series_clicked.emit(y_keys[0])
                    self.y_axis_clicked.emit(y_hit)
                else:
                    hit_key = self._hit_lane_key(event.position())
                    if hit_key:
                        self.set_selected_key(hit_key)
                        self.series_clicked.emit(hit_key)
        super().mouseReleaseEvent(event)

    def _commit_selection(self, anchor: QPointF, position: QPointF) -> None:
        """B：像素 → 数据域；X 排序；纵向 >= 16px 时同时写 Y 覆盖，否则仅缩放时间轴。"""
        rect = self._time_rect()
        if rect.width() <= 2 or rect.height() <= 2:
            return
        left = max(rect.left(), min(anchor.x(), position.x()))
        right = min(rect.right(), max(anchor.x(), position.x()))
        top = max(rect.top(), min(anchor.y(), position.y()))
        bottom = min(rect.bottom(), max(anchor.y(), position.y()))
        width = right - left
        height = bottom - top
        if width < 4:
            return                     # 误触
        span = self._view[1] - self._view[0]
        t0 = self._view[0] + (left - rect.left()) / rect.width() * span
        t1 = self._view[0] + (right - rect.left()) / rect.width() * span
        if t1 <= t0:
            return
        self._push_undo()
        box = QRectF(left, top, width, height)
        self._view = [t0, t1]
        self._prune_view()
        if not self._selection_is_x_only(box):
            self._apply_y_selection(top, bottom)
        # X 变了：必须重新取数。
        self._pan_timer.stop()
        self._pending_coarse_fetch = False
        self._refine_timer.stop()
        self._request_view(self._coarse_width(), force=True)
        self._schedule_refine()
        self._publish_readout()

    def _apply_y_selection(self, top: float, bottom: float) -> None:
        """把选框纵向范围换算成 Y 覆盖；按模式写满该轴的可见 key。"""
        changed = False
        for _axis_id, keys, band in self._y_axis_bands():
            if not keys or band.height() <= 1:
                continue
            if self._is_stacked_mode():
                plot_top, plot_bottom = self._lane_plot_bounds(band)
            else:
                plot_top, plot_bottom = band.top(), band.bottom()
            plot_h = max(1.0, plot_bottom - plot_top)
            band_top = max(plot_top, top)
            band_bottom = min(plot_bottom, bottom)
            if band_bottom - band_top < 4:
                continue
            lo, hi = self._y_range(keys[0])
            if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
                continue
            y_lo = lo + (plot_bottom - band_bottom) / plot_h * (hi - lo)
            y_hi = lo + (plot_bottom - band_top) / plot_h * (hi - lo)
            if not (math.isfinite(y_lo) and math.isfinite(y_hi)) or y_hi <= y_lo:
                continue
            for key in keys:
                self._y_override[key] = (y_lo, y_hi)
            changed = True
        if changed:
            self._invalidate_layout()

    def _hit_lane_for_popup(self, position: QPointF) -> tuple[str, list[str]] | None:
        """定位双击命中的泳道标题栏或泳道空白区，返回 ``(显示标题, keys)``。"""
        y = float(position.y())
        if self._mode == "lanes":
            for label, keys, rect, is_grp in self._lane_group_rects():
                if keys and rect.top() <= y <= rect.bottom():
                    if is_grp or len(keys) > 1:
                        return str(label), list(keys)
                    k = keys[0]
                    meta = self._signal_meta.get(k) or {}
                    sig = str(meta.get("signal") or k)
                    unit = self.effective_unit(k)
                    title = f"{sig} [{unit}]" if unit else sig
                    return title, [k]
        elif self._mode == "unit_lanes":
            for unit, keys, rect in self._unit_lane_rects():
                if keys and rect.top() <= y <= rect.bottom():
                    title = f"{unit} ({len(keys)})" if unit else f"({len(keys)})"
                    return title, list(keys)
        return None

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            y_hit = plot_y_range.hit_y_axis(self, pos)
            if y_hit is not None:
                _label, hit_keys, _bounds, is_locked = y_hit
                if is_locked:
                    self.set_y_override_keys(hit_keys, None, None)
                    event.accept()
                    return
            if self._single_cursor_enabled:
                rect = self._time_rect()
                if rect.width() > 1 and rect.left() <= pos.x() <= rect.right():
                    fraction = max(0.0, min(1.0, (pos.x() - rect.left()) / rect.width()))
                    t_val = self._view[0] + fraction * (self._view[1] - self._view[0])
                    self._cursor_c = t_val
                    self._readout_t = t_val
                    self._publish_readout()
                    self.update()
                    event.accept()
                    return
            popup_hit = self._hit_lane_for_popup(pos)
            if popup_hit is not None:
                title, keys = popup_hit
                self.lane_popup_requested.emit(title, keys)
                event.accept()
                return
            self._refine_timer.stop()
            self._coarse = False
            self.fit_all()
            # Qt 的默认实现会把双击转发成一次 mousePressEvent：那会让 _drag_anchor 被设上、
            # 光标变抓手，并在随后的抬起里多触发一次 view() 取数。双击语义已完成，
            # 这里直接接受并返回，不再转发。
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # E：十字线隐藏，但读数条保留最后一次数值。
        self._hover_t = None
        self._hover_pos = None
        if self._has_visible_enum():
            self._publish_readout()
        self.update()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        width = int(event.size().width())
        width_changed = width != self._last_canvas_width
        self._last_canvas_width = width
        scroll = self._find_scroll_area()
        container_w = int(scroll.width()) if scroll is not None else width
        container_changed = (self._last_container_width == 0
                             or container_w != self._last_container_width)
        self._last_container_width = container_w
        self._invalidate_layout()
        # 嵌入模式兼容：拖拽分割线 / 展开收起右侧抽屉改变画布宽度时正常精化，
        # 滚动条显隐引起的宽度微调（外层容器宽度未变）及模式切换抑制期绝不触发额外 view()。
        if (width_changed and container_changed and width > 0
                and self._session is not None
                and not self._suppress_resize_refine):
            if self._resize_deferred:
                self._deferred_resize_pending = True
            else:
                self._schedule_refine(40)
        super().resizeEvent(event)


# ---------------------------------------------------------------------------
# 后台 add_signals：勾选未缓存信号时绝不冻结已有信号的缩放/平移
# ---------------------------------------------------------------------------
















# ---------------------------------------------------------------------------
# 预览窗口
# ---------------------------------------------------------------------------
class PreviewWindow(QWidget):
    """独立预览窗口：顶栏信息 + 画布 + 单复选框信号面板 + 内联缓存横幅。"""

    closed = Signal()
    settings_changed = Signal(dict)
    #: F1：三个动作通过信号交给 main（session 生命周期在 main 里管理）。
    budget_retry_requested = Signal(int)
    reduce_selection_requested = Signal()
    no_cache_requested = Signal()
    ref_line_deleted = Signal(object)

    def __init__(self, session=None, *, info: dict | None = None,
                 stats: list[dict] | None = None, config: dict | None = None,
                 initial_keys: list[str] | None = None,
                 time_format: str = "relative_s",
                 time_format_choices: list[tuple[str, str]] | None = None,
                 cache_budget_mb: int = 200,
                 format_meta: dict | None = None,
                 static_data: dict | None = None,
                 view_settings: dict | None = None,
                 on_refetch=None,
                 error_message: str | None = None,
                 error_code: str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("plotWindow")
        self.setWindowTitle("Fast BLF Converter · 数据预览")
        self.resize(1300, 780)

        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        self._config = dict(config or {})
        self._initial_keys = list(initial_keys or [])
        self._format_meta = dict(format_meta or {})
        self._static_data = static_data
        self._on_refetch = on_refetch
        self._cache_budget_mb = int(cache_budget_mb or 200)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._time_format = str(time_format or "relative_s")
        self._choices = list(time_format_choices or TIME_FORMAT_CHOICES)
        if view_settings:
            self._view_settings = dict(view_settings)
        else:
            # 跨进程记住"显示模式 / 颜色 / 线型"，但不恢复可见性：
            # E4 要求新开预览默认最多 3 条可见，可见性只由本次勾选 / 命名预设决定。
            saved = load_view_settings()
            self._view_settings = {key: value for key, value in saved.items()
                                   if key not in ("visible", "order")}
        self._error_code = error_code
        self._closed = False
        self._session_gen: int = 0
        self._add_worker: AddSignalsWorker | None = None
        self._pending_keys: list[str] = []
        self._prefetch_idle_ticks = 0
        self._loading_keys: set[str] = set()
        self._cancelled_loading_keys: set[str] = set()
        self._last_time_format_ms = 0.0
        self._solo_backup: dict[str, bool] | None = None
        self._solo_key: str | None = None

        self._build_ui()
        self._setup_shortcuts()
        self._restore_window_prefs()
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setInterval(250)
        self._prefetch_timer.timeout.connect(self._poll_prefetch)
        self._prefetch_seen_busy = False
        # 设置落盘做 300ms 防抖：勾选 / 改色不该每次都同步写磁盘。
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(300)
        self._settings_timer.timeout.connect(self._save_view_settings_now)

        if error_message:
            self._show_error(error_message, error_code)
        elif static_data is not None:
            self.set_static_data(static_data, time_format=self._time_format,
                                 settings=self._view_settings)
            self.show_notice("未建缓存：切换时间口径需重新取数")
        elif session is not None:
            self.set_session(session, self._info, self._stats, self._config,
                             self._initial_keys, format_meta=self._format_meta,
                             settings=self._view_settings)
        else:
            self._show_error("没有可用的预览会话", error_code)

    # ----------------------------------------------------------- UI ----
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        top = QFrame(self)
        top.setObjectName("plotTopBar")
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(12, 9, 12, 9)
        top_layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl_t = QLabel("时间口径", top)
        lbl_t.setObjectName("fieldLabel")
        row.addWidget(lbl_t)
        self.combo_time = QComboBox(self)
        self.combo_time.setMinimumWidth(164)
        for label, value in self._choices:
            self.combo_time.addItem(label, value)
        self.combo_time.setToolTip("切换时间显示方式")
        self.combo_time.currentIndexChanged.connect(self._on_time_format_changed)
        row.addWidget(self.combo_time)
        row.addSpacing(6)
        lbl_m = QLabel("显示模式", top)
        lbl_m.setObjectName("fieldLabel")
        row.addWidget(lbl_m)
        self.combo_mode = QComboBox(self)
        self.combo_mode.setMinimumWidth(156)
        for label, value in DISPLAY_MODES:
            self.combo_mode.addItem(label, value)
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)
        row.addWidget(self.combo_mode)
        row.addStretch(1)
        self.lbl_window = QLabel("窗口 —")
        self.lbl_window.setObjectName("plotWindowLabel")
        self.lbl_full = QLabel("全量 —")
        self.lbl_full.setObjectName("plotFullLabel")
        self.lbl_visible = QLabel("可见 0 条 · 0 点")
        self.lbl_visible.setObjectName("plotVisibleLabel")
        self.lbl_cache = QLabel("缓存 —")
        self.lbl_cache.setObjectName("plotCacheLabel")
        for label in (self.lbl_window, self.lbl_full, self.lbl_visible, self.lbl_cache):
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            row.addWidget(label)
        top_layout.addLayout(row)

        self.lbl_warn = QLabel("")
        self.lbl_warn.setObjectName("plotWarn")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setVisible(False)
        top_layout.addWidget(self.lbl_warn)
        self.lbl_loading = QLabel("")
        self.lbl_loading.setObjectName("plotLoading")
        self.lbl_loading.setWordWrap(True)
        self.lbl_loading.setVisible(False)
        top_layout.addWidget(self.lbl_loading)
        outer.addWidget(top)

        # F1：缓存超额的内联横幅（绝不是 QMessageBox）。
        self.banner = QFrame(self)
        self.banner.setObjectName("plotBanner")
        banner_layout = QVBoxLayout(self.banner)
        banner_layout.setContentsMargins(10, 7, 10, 7)
        banner_layout.setSpacing(5)
        self.banner_label = QLabel("")
        self.banner_label.setObjectName("plotBannerText")
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_raise = QPushButton("提高上限并重试", self)
        self.btn_raise.setObjectName("plotBannerButton")
        self.btn_raise.clicked.connect(self._on_raise_budget)
        self.btn_reduce = QPushButton("只预览更少报文", self)
        self.btn_reduce.setObjectName("plotBannerButton")
        self.btn_reduce.clicked.connect(self.reduce_selection_requested.emit)
        self.btn_nocache = QPushButton("不建缓存继续（较慢）", self)
        self.btn_nocache.setObjectName("plotBannerButton")
        self.btn_nocache.clicked.connect(self.no_cache_requested.emit)
        actions.addWidget(self.btn_raise)
        actions.addWidget(self.btn_reduce)
        actions.addWidget(self.btn_nocache)
        actions.addStretch(1)
        banner_layout.addLayout(actions)
        self.banner.setVisible(False)
        outer.addWidget(self.banner)

        # 主体：可拖动分栏（左：画布+固定读数一体化卡片；右：信号面板卡片）
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.body_splitter.setChildrenCollapsible(False)
        self.body_splitter.setHandleWidth(10)

        plot_card = QFrame(self.body_splitter)
        plot_card.setObjectName("plotCard")
        area_layout = QVBoxLayout(plot_card)
        area_layout.setContentsMargins(0, 0, 0, 0)
        area_layout.setSpacing(0)

        self.scroll = PlotScrollArea(plot_card)
        self.scroll.setObjectName("plotScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = PlotCanvas(self, time_format=self._time_format)
        self.canvas.setObjectName("plotCanvas")
        self.canvas.view_refreshed.connect(self._update_top_info)
        self.scroll.setWidget(self.canvas)
        area_layout.addWidget(self.scroll, 1)

        self.readout = QLabel("移动光标至曲线区查看实时读数", plot_card)
        self.readout.setObjectName("plotReadout")
        self.readout.setFixedHeight(32)
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        self.readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        area_layout.addWidget(self.readout, 0)
        self.canvas.readout_changed.connect(
            lambda text: self.readout.setText(text or "移动光标至曲线区查看实时读数"))

        self.panel = SignalPanel(self.body_splitter)
        self.panel.all_toggled.connect(self._on_all_toggled)
        self.panel.visibility_toggled.connect(self._on_visibility_toggled)
        self.panel.color_changed.connect(self._on_color_changed)
        self.panel.line_style_changed.connect(self._on_line_style_changed)
        self.panel.hovered_changed.connect(self.canvas.set_highlight_key)
        self.panel.solo_requested.connect(self._on_solo_requested)
        self.panel.order_changed.connect(self._on_order_changed)

        self.body_splitter.addWidget(plot_card)
        self.body_splitter.addWidget(self.panel)
        self.body_splitter.setStretchFactor(0, 75)
        self.body_splitter.setStretchFactor(1, 25)
        self.body_splitter.setSizes([940, 320])
        outer.addWidget(self.body_splitter, 1)

        # 底部独立控制底座卡片
        bottom_bar = QFrame(self)
        bottom_bar.setObjectName("plotBottomBar")
        controls = QHBoxLayout(bottom_bar)
        controls.setContentsMargins(14, 8, 14, 8)
        controls.setSpacing(8)
        self.chk_mean = QCheckBox("叠加均值线", bottom_bar)
        self.chk_mean.setChecked(True)
        self.chk_mean.toggled.connect(self._on_show_mean)
        controls.addWidget(self.chk_mean)

        bdiv = QFrame(bottom_bar)
        bdiv.setObjectName("vDivider")
        bdiv.setFixedHeight(16)
        controls.addWidget(bdiv)

        self.btn_fit_x = QPushButton("FIT X", bottom_bar)
        self.btn_fit_x.setObjectName("plotFitButton")
        self.btn_fit_x.clicked.connect(self.canvas.fit_x)
        self.btn_fit_y = QPushButton("FIT Y", bottom_bar)
        self.btn_fit_y.setObjectName("plotFitButton")
        self.btn_fit_y.clicked.connect(self.canvas.fit_y)
        self.btn_fit_all = QPushButton("FIT ALL", bottom_bar)
        self.btn_fit_all.setObjectName("plotFitButton")
        self.btn_fit_all.setToolTip("全量复位（快捷键 R / F / 双击）")
        self.btn_fit_all.clicked.connect(self.canvas.fit_all)
        for button in (self.btn_fit_x, self.btn_fit_y, self.btn_fit_all):
            controls.addWidget(button)

        self.btn_ab = QToolButton(bottom_bar)
        self.btn_ab.setObjectName("filterChip")
        self.btn_ab.setText("A/B 游标")
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=13))
        self.btn_ab.setIconSize(QSize(13, 13))
        self.btn_ab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_ab.setCheckable(True)
        self.btn_ab.setToolTip("开启后左键点击曲线区依次放置游标 A/B，测量 Δt、频率与 Δy（Esc 清除）")
        self.btn_ab.toggled.connect(self.canvas.set_ab_mode)
        controls.addWidget(self.btn_ab)

        self.btn_undo = QToolButton(bottom_bar)
        self.btn_undo.setObjectName("panelActionBtn")
        self.btn_undo.setIcon(ui_icons.icon("undo", size=13))
        self.btn_undo.setToolTip("撤销视图缩放（Ctrl+Z）")
        self.btn_undo.clicked.connect(self.canvas.undo_view)
        controls.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(bottom_bar)
        self.btn_redo.setObjectName("panelActionBtn")
        self.btn_redo.setIcon(ui_icons.icon("redo", size=13))
        self.btn_redo.setToolTip("重做视图缩放（Ctrl+Y）")
        self.btn_redo.clicked.connect(self.canvas.redo_view)
        controls.addWidget(self.btn_redo)

        self._export_menu = QMenu(self)
        act_png = self._export_menu.addAction("导出当前视图 PNG…")
        act_png.triggered.connect(self.export_view_png)
        act_csv = self._export_menu.addAction("导出当前窗口 CSV…")
        act_csv.triggered.connect(self.export_window_csv)
        self.btn_export = QToolButton(bottom_bar)
        self.btn_export.setObjectName("panelActionBtn")
        self.btn_export.setText("导出")
        self.btn_export.setIcon(ui_icons.icon("download", size=13))
        self.btn_export.setIconSize(QSize(13, 13))
        self.btn_export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_export.setMenu(self._export_menu)
        controls.addWidget(self.btn_export)

        controls.addStretch(1)
        hint = QLabel("滚轮缩放 · 左键平移 · 右键框选 · 双击复位 · 双击信号独奏", bottom_bar)
        hint.setObjectName("hintLabel")
        controls.addWidget(hint)
        outer.addWidget(bottom_bar)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("R"), self, activated=self.canvas.fit_all)
        QShortcut(QKeySequence("F"), self, activated=self.canvas.fit_all)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape_pressed)
        QShortcut(QKeySequence("Left"), self, activated=lambda: self.canvas.pan_pixels(
            max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False))
        QShortcut(QKeySequence("Right"), self, activated=lambda: self.canvas.pan_pixels(
            -max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False))
        QShortcut(QKeySequence("+"), self, activated=lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False))
        QShortcut(QKeySequence("="), self, activated=lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False))
        QShortcut(QKeySequence("-"), self, activated=lambda: self.canvas.zoom_at(1.33, fetch=True, coarse=False))
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.canvas.undo_view)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.canvas.redo_view)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self.canvas.redo_view)

    def _on_escape_pressed(self) -> None:
        if self.canvas._select_anchor is not None:  # noqa: SLF001
            self.canvas._select_anchor = None  # noqa: SLF001
            self.canvas._select_pos = None  # noqa: SLF001
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
            self.canvas.update()
            return
        if self.canvas._cursor_a is not None or self.canvas._cursor_b is not None:  # noqa: SLF001
            self.canvas.clear_ab_cursors()
            return
        if self.btn_ab.isChecked():
            self.btn_ab.setChecked(False)

    def _restore_window_prefs(self) -> None:
        prefs = theme_tokens.load_ui_prefs()
        geom = prefs.get("plot_window")
        if isinstance(geom, dict):
            w, h = int(geom.get("w") or 0), int(geom.get("h") or 0)
            if w >= 720 and h >= 420:
                app = QApplication.instance()
                screen = app.primaryScreen() if isinstance(app, QApplication) else None
                if screen is not None:
                    avail = screen.availableGeometry()
                    w = min(w, avail.width())
                    h = min(h, avail.height())
                self.resize(w, h)
        sizes = prefs.get("plot_splitter")
        if (isinstance(sizes, list) and len(sizes) == 2
                and all(isinstance(v, (int, float)) and v >= 180 for v in sizes)):
            self.body_splitter.setSizes([int(sizes[0]), int(sizes[1])])

    def _save_window_prefs(self) -> None:
        try:
            theme_tokens.save_ui_prefs({
                "plot_window": {"w": int(self.width()), "h": int(self.height())},
                "plot_splitter": [int(v) for v in self.body_splitter.sizes()],
            })
        except Exception:  # noqa: BLE001
            pass

    def mark_inputs_stale(self, message: str) -> None:
        """主窗口修改了 BLF/DBC 时显示非阻断提醒横幅。"""
        if self._error_code is not None:
            return
        self.lbl_warn.setText(f"⚠ {message}")
        self.lbl_warn.setVisible(True)

    def export_view_png(self) -> None:
        """导出当前波形画布为高分辨率 PNG 截图。"""
        target, _flt = QFileDialog.getSaveFileName(
            self, "导出当前视图 PNG", "waveform_view.png", "PNG 图片 (*.png)")
        if not target:
            return
        if not target.lower().endswith(".png"):
            target += ".png"
        pm = self.canvas.grab_full_waveform()
        if pm.save(target, "PNG"):
            self.readout.setText(f"已导出视图 PNG：{target}")

    def export_window_csv(self) -> None:
        """把当前窗口可见信号的抽稀采样点（min/max/mean）导出为 CSV。"""
        vis_keys = self.canvas.visible_keys()
        if not vis_keys:
            self.readout.setText("当前没有可见信号可导出")
            return
        target, _flt = QFileDialog.getSaveFileName(
            self, "导出当前窗口 CSV", "waveform_window.csv", "CSV 表格 (*.csv)")
        if not target:
            return
        if not target.lower().endswith(".csv"):
            target += ".csv"
        full_caches = self.canvas.full_window_caches()
        caches = [(k, full_caches.get(k)) for k in vis_keys]
        caches = [(k, c) for k, c in caches if c is not None and c.times]
        if not caches:
            self.readout.setText("当前窗口无采样数据")
            return
        base_times = caches[0][1].times
        headers = [_csv_timestamp_header(self._time_format, self.canvas._t_min_str)]  # noqa: SLF001
        for k, _c in caches:
            headers.extend([f"{k}_min", f"{k}_max", f"{k}_mean"])
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                for idx, t in enumerate(base_times):
                    t_out = _format_csv_timestamp(
                        t, self._time_format, self.canvas._raw_min, self.canvas._t_min_str  # noqa: SLF001
                    )
                    row: list = [t_out]
                    for _k, c in caches:
                        dec_k = self.canvas.effective_decimals(_k)
                        for arr in (c.mins, c.maxs, c.means):
                            v = arr[idx] if idx < len(arr) else ""
                            if dec_k is not None and isinstance(v, (int, float)) and _finite(v):
                                row.append(f"{float(v):.{dec_k}f}")
                            else:
                                row.append(v)
                    writer.writerow(row)
            self.readout.setText(f"已导出当前窗口 CSV：{target}（{len(base_times)} 行）")
        except OSError as exc:
            self.readout.setText(f"导出 CSV 失败：{exc}")

    def apply_theme(self) -> None:
        """主窗口切换深/浅主题时，同步更新画布配色、默认曲线色板与面板图标。"""
        for key, style in self.canvas._styles.items():  # noqa: SLF001
            new_color = _remap_theme_color(style.color)
            if new_color != style.color:
                style.color = new_color
                self.panel.set_color(key, new_color)
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=13))
        self.btn_undo.setIcon(ui_icons.icon("undo", size=13))
        self.btn_redo.setIcon(ui_icons.icon("redo", size=13))
        self.btn_export.setIcon(ui_icons.icon("download", size=13))
        self.panel.refresh_theme()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        self._emit_settings()

    # ------------------------------------------------- 数据注入 / 同步 ----
    def _allowed_keys(self) -> list[str]:
        return _allowed_keys_from_selection(self._config.get("selected"), self._info)

    def _reap_add_worker(self) -> None:
        worker = self._add_worker
        self._add_worker = None
        self._pending_keys.clear()
        self._loading_keys.clear()
        self._cancelled_loading_keys.clear()
        if worker is not None:
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if worker.isRunning():
                worker.setParent(None)
                _ORPHAN_WORKERS.add(worker)

                def _reap(w=worker) -> None:
                    _ORPHAN_WORKERS.discard(w)
                    try:
                        w.deleteLater()
                    except RuntimeError:
                        pass

                worker.finished.connect(_reap)
                if not worker.isRunning():
                    _reap()
            else:
                try:
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    config: dict | None = None,
                    initial_keys: list[str] | None = None, *,
                    format_meta: dict | None = None,
                    settings: dict | None = None) -> None:
        self._session_gen += 1
        self._reap_add_worker()
        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        if config is not None:
            self._config = dict(config)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._format_meta = dict(format_meta or self._format_meta)
        self._initial_keys = list(initial_keys or self._initial_keys)
        allowed = self._allowed_keys()
        first = [key for key in self._initial_keys if key in set(allowed)]
        if not first:
            first = allowed[:3]
        self.canvas.set_session(
            session, self._info, self._stats, allowed_keys=allowed,
            initial_keys=first, format_meta=self._format_meta,
            settings=settings or self._view_settings,
            max_initial=3)
        self._initial_keys = first
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._schedule_prefetch_poll()
        # 预设里恢复出来的可见信号若尚未激活（例如 96 条里勾了 10 条），后台补加载。
        self._activate_keys(self.canvas.visible_keys())
        self._emit_settings()

    def set_static_data(self, data: dict | None, *, time_format: str | None = None,
                        settings: dict | None = None) -> None:
        self._session_gen += 1
        self._reap_add_worker()
        self._session = None
        self._static_data = dict(data or {})
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._cache_bytes = 0
        self._cache_hit = False
        self.canvas.set_static_data(self._static_data, self._time_format,
                                    settings=settings or self._view_settings,
                                    max_initial=3)
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._sync_prefetch_stopped()
        self._emit_settings()

    def _sync_panel(self) -> None:
        signals = []
        for key in self.canvas.keys():
            meta = dict(self.canvas._signal_meta.get(key) or {})
            meta.setdefault("key", key)
            signals.append(meta)
        styles = {key: self.canvas.style(key) for key in self.canvas.keys()}
        visible = {key: bool(self.canvas._visible.get(key)) for key in self.canvas.keys()}
        self.panel.set_signals(signals, styles, visible, self.canvas.normalized_keys())

    def _sync_combos(self) -> None:
        index = next((i for i, (_label, value) in enumerate(self._choices)
                      if value == self._time_format), 0)
        self.combo_time.blockSignals(True)
        try:
            self.combo_time.setCurrentIndex(index)
        finally:
            self.combo_time.blockSignals(False)
        mode_index = next((i for i, (_label, value) in enumerate(DISPLAY_MODES)
                           if value == self.canvas.mode), 0)
        self.combo_mode.blockSignals(True)
        try:
            self.combo_mode.setCurrentIndex(mode_index)
        finally:
            self.combo_mode.blockSignals(False)

    def _sync_prefetch_stopped(self) -> None:
        self._prefetch_timer.stop()
        self.lbl_loading.setVisible(False)

    def _update_top_info(self) -> None:
        self.lbl_window.setText(self.canvas.window_label())
        self.lbl_full.setText(self.canvas.full_label())
        points = self.canvas.visible_point_count()
        self.lbl_visible.setText(f"可见 {self.canvas.visible_count()} 条 · "
                                 f"{_fmt_points(points)} 点")
        hit = " · 命中" if self._cache_hit else ""
        self.lbl_cache.setText(f"缓存 {_fmt_mib(self._cache_bytes)}/{self._cache_budget_mb} MiB{hit}")
        self._update_loading_text()

    def _update_loading_text(self) -> None:
        pending = len(self._loading_keys)
        if self._add_worker is not None and self._add_worker.isRunning():
            done = max(0, len(self._add_worker._keys) - pending)
            total = len(self._add_worker._keys)
            text = f"正在加载新信号… {done}/{total}"
        elif pending:
            text = f"正在加载新信号… 0/{pending}"
        else:
            text = ""
        if text:
            self.lbl_loading.setText(text)
            self.lbl_loading.setVisible(True)
        else:
            self.lbl_loading.setVisible(False)

    def _update_warning(self) -> None:
        if self.canvas.mode == "single_axis" and self.canvas.mixed_units():
            self.lbl_warn.setText("⚠ 量纲混杂")
            self.lbl_warn.setVisible(True)
        elif self.canvas.normalized_keys():
            self.lbl_warn.setText("⚠ 超出 4 个量纲，已归一化到 0–100%")
            self.lbl_warn.setVisible(True)
        else:
            self.lbl_warn.setVisible(False)

    # ------------------------------------------------- 模式 / 口径切换 ----
    def _on_time_format_changed(self, index: int) -> None:
        value = self.combo_time.itemData(index)
        if not value or value == self._time_format:
            return
        self.apply_time_format(str(value))

    def apply_time_format(self, value: str) -> None:
        """E2：切口径——会话模式只调 set_time_format；静态回退才重新取数。"""
        if value == self._time_format:
            return
        if self._session is not None:
            self._last_time_format_ms = self.canvas.set_time_format(value)
            self._time_format = self.canvas.time_format
        else:
            self.canvas.set_time_format(value)
            self._time_format = str(value)
            if callable(self._on_refetch):
                self.lbl_loading.setText(f"正在按「{self.combo_time.currentText()}」重新取数…")
                self.lbl_loading.setVisible(True)
                self._on_refetch(str(value))
        self._sync_combos()
        self._update_top_info()

    def _on_mode_changed(self, index: int) -> None:
        value = self.combo_mode.itemData(index)
        if not value or value == self.canvas.mode:
            return
        self.apply_mode(str(value))

    def apply_mode(self, value: str) -> None:
        """B4：切模式只重算布局；不取数。"""
        self.canvas.set_mode(value)
        self._sync_combos()
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_show_mean(self, checked: bool) -> None:
        self.canvas._show_mean = bool(checked)  # noqa: SLF001 - 同模块控件
        self.canvas.update()

    # ------------------------------------------------- 可见性 / 加载 ----
    def _deactivate_keys(self, keys: list[str]) -> None:
        """隐藏信号时通知内核释放激活集，并同步取消待加载/加载中的信号。"""
        if self._session is None or not keys:
            return
        remove_set = {str(k) for k in keys}
        # 离开当前视图的信号同时退出共轴组（避免图例出现空组/幽灵成员）；仅改组关系，不动原始数据与缓存
        self.canvas.remove_from_axis_groups(list(remove_set))  # noqa: SLF001
        in_flight = (
            set(self._add_worker._keys)  # noqa: SLF001
            if (self._add_worker is not None and self._add_worker.isRunning())
            else set()
        )
        loading_changed = False
        if self._pending_keys:
            removed_pending = [k for k in self._pending_keys if k in remove_set]
            if removed_pending:
                self._pending_keys = [k for k in self._pending_keys if k not in remove_set]
                for k in removed_pending:
                    if k not in in_flight:
                        self._loading_keys.discard(k)
                loading_changed = True
        for k in remove_set:
            if k in self._loading_keys:
                self._cancelled_loading_keys.add(k)
        active = set(self.canvas.active_keys())
        to_remove = [k for k in keys if k in active]
        if to_remove:
            try:
                self._session.remove_signals(to_remove)
            except Exception:  # noqa: BLE001
                pass
            remaining = [k for k in self.canvas.active_keys() if k not in set(to_remove)]
            self.canvas.set_active_keys(remaining)
        if loading_changed:
            self._update_loading_text()

    def _on_solo_requested(self, key: str) -> None:
        """双击信号行：独奏该信号；再次双击恢复独奏前的可见性集合。"""
        if self._solo_key == key and self._solo_backup is not None:
            backup = dict(self._solo_backup)
            self._solo_backup = None
            self._solo_key = None
            self.canvas.set_series_visible_bulk(backup)
            for k, vis in backup.items():
                row = self.panel._rows.get(k)  # noqa: SLF001
                if row is not None:
                    row.set_visible(vis)
            self.panel._sync_tristate()  # noqa: SLF001
            to_activate = [k for k, vis in backup.items() if vis]
            to_deactivate = [k for k, vis in backup.items() if not vis]
            if to_activate:
                self._activate_keys(to_activate)
            if to_deactivate:
                self._deactivate_keys(to_deactivate)
        else:
            self._solo_backup = {k: bool(self.canvas._visible.get(k)) for k in self.canvas.keys()}  # noqa: SLF001
            self._solo_key = key
            updates = {k: (k == key) for k in self.canvas.keys()}
            self.canvas.set_series_visible_bulk(updates)
            for k, vis in updates.items():
                row = self.panel._rows.get(k)  # noqa: SLF001
                if row is not None:
                    row.set_visible(vis)
            self.panel._sync_tristate()  # noqa: SLF001
            self._activate_keys([key])
            self._deactivate_keys([k for k in self.canvas.keys() if k != key])
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_order_changed(self, new_order: list[str]) -> None:
        self.canvas.reorder_keys(new_order)
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_all_toggled(self, checked: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_all_visible(checked)
        if checked:
            self._activate_keys(self.canvas.keys())
        else:
            self._deactivate_keys(self.canvas.keys())
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self.canvas.update()
        self._emit_settings()

    def _on_visibility_toggled(self, key: str, visible: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible(key, visible)
        if visible:
            self._activate_keys([key])
        else:
            self._deactivate_keys([key])
        self.panel.set_normalized(self.canvas.normalized_keys())
        self._update_top_info()
        self._update_warning()
        self._emit_settings()

    def _on_color_changed(self, key: str, color: str) -> None:
        self.canvas.set_series_color(key, color)
        self._emit_settings()

    def _on_line_style_changed(self, key: str, style: str) -> None:
        self.canvas.set_series_line_style(key, style)
        self._emit_settings()

    def _activate_keys(self, keys: list[str]) -> None:
        if self._session is None:
            return
        for key in keys:
            self._cancelled_loading_keys.discard(str(key))
        active = set(self.canvas.active_keys())
        wanted = [key for key in keys if key not in active and key not in self._loading_keys]
        if not wanted:
            return
        self._loading_keys.update(wanted)
        self._pending_keys.extend(wanted)
        self._update_loading_text()
        self._start_add_worker()

    def _start_add_worker(self) -> None:
        if self._add_worker is not None and self._add_worker.isRunning():
            return
        if not self._pending_keys or self._session is None:
            return
        keys = list(dict.fromkeys(self._pending_keys))
        self._pending_keys.clear()
        gen = self._session_gen
        worker = AddSignalsWorker(self._session, keys, self)
        self._add_worker = worker
        worker.done.connect(
            lambda payload, g=gen, w=worker: self._on_add_done(payload, gen=g, worker=w)
        )
        worker.failed.connect(
            lambda message, g=gen, w=worker: self._on_add_failed(message, gen=g, worker=w)
        )
        worker.finished.connect(
            lambda g=gen, w=worker: self._on_add_finished(gen=g, worker=w)
        )
        worker.start()
        self._update_loading_text()

    def _on_add_done(self, payload: dict, *, gen: int | None = None,
                     worker: AddSignalsWorker | None = None) -> None:
        del worker
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        keys = [str(key) for key in (payload.get("keys") or [])]
        for key in keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        kept = [k for k in keys if self.canvas._visible.get(k, False)]  # noqa: SLF001
        stale = [k for k in keys if not self.canvas._visible.get(k, False)]  # noqa: SLF001
        if stale and self._session is not None:
            try:
                self._session.remove_signals(stale)
            except Exception:  # noqa: BLE001
                pass
        if kept:
            self.canvas.set_active_keys(self.canvas.active_keys() + kept)
        self.canvas.set_stats(payload.get("stats") or [])
        info = payload.get("info") or {}
        if info:
            self._info = dict(info)
            self._cache_bytes = int(info.get("cache_bytes") or self._cache_bytes)
            self._cache_hit = bool(info.get("cache_hit", self._cache_hit))
            for item in (info.get("signals") or []):
                key = str(item.get("key"))
                if key in self.canvas._signal_meta:
                    self.canvas._signal_meta[key] = dict(item)
        self.panel.update_cache(self._info.get("signals") or [])
        # 新信号已缓存则立即出现在 view() 里；仍在预取的等预取完成后再刷新。
        if kept:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
        self._update_top_info()
        if self._pending_keys:
            self._start_add_worker()

    def _on_add_failed(self, message: str, *, gen: int | None = None,
                       worker: AddSignalsWorker | None = None) -> None:
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        failed_keys = (
            [str(k) for k in worker._keys]  # noqa: SLF001
            if worker is not None
            else list(self._loading_keys)
        )
        for key in failed_keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        self.lbl_loading.setText(f"加载新信号失败：{message}")
        self.lbl_loading.setVisible(True)
        print(f"[preview] 加载新信号失败：{message}", file=sys.stderr)

    def _on_add_finished(self, *, gen: int | None = None,
                         worker: AddSignalsWorker | None = None) -> None:
        worker_ref = worker if worker is not None else self._add_worker
        if self._add_worker is worker_ref:
            self._add_worker = None
        if worker_ref is not None:
            try:
                worker_ref.deleteLater()
            except RuntimeError:
                pass
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        if self._pending_keys:
            self._start_add_worker()
        else:
            self._update_loading_text()

    def _schedule_prefetch_poll(self) -> None:
        if self._session is None or self._closed:
            return
        self._prefetch_idle_ticks = 0
        if not self._prefetch_timer.isActive():
            self._prefetch_timer.start()

    def _poll_prefetch(self) -> None:
        if self._closed or self._session is None:
            self._prefetch_timer.stop()
            return
        try:
            status = self._session.prefetch_status()
        except Exception:  # noqa: BLE001 - 会话已关闭
            self._prefetch_timer.stop()
            return
        busy = bool(status.get("busy"))
        done = int(status.get("done") or 0)
        total = int(status.get("total") or 0)
        if busy:
            self._prefetch_seen_busy = True
            self._prefetch_idle_ticks = 0
            self.lbl_loading.setText(f"正在加载新信号… {done}/{total}")
            self.lbl_loading.setVisible(True)
            return
        if self._add_worker is not None and self._add_worker.isRunning():
            self._prefetch_idle_ticks = 0
            return
        self._prefetch_idle_ticks += 1
        if self._prefetch_idle_ticks >= 2:
            self._prefetch_timer.stop()
            self._loading_keys.clear()
            self.lbl_loading.setVisible(False)
            if self._prefetch_seen_busy:
                self._prefetch_seen_busy = False
                self._refresh_after_prefetch()

    def _refresh_after_prefetch(self) -> None:
        if self._session is None:
            return
        try:
            info = self._session.info()
            stats = self._session.stats(self.canvas.active_keys())
        except Exception:  # noqa: BLE001 - 会话已关闭
            return
        self._info = dict(info)
        self._cache_bytes = int(info.get("cache_bytes") or 0)
        self._cache_hit = bool(info.get("cache_hit"))
        self.canvas.set_stats(stats)
        for item in (info.get("signals") or []):
            key = str(item.get("key"))
            if key in self.canvas._signal_meta:
                self.canvas._signal_meta[key] = dict(item)
        self.panel.update_cache(info.get("signals") or [])
        self.canvas.refresh_view()
        self._update_top_info()

    # ------------------------------------------------- F1 横幅 / 错误 ----
    def _show_error(self, message: str, code: str | None) -> None:
        self._error_code = code
        self.canvas.setEnabled(False)
        self.panel.setEnabled(False)
        self.combo_mode.setEnabled(False)
        self.combo_time.setEnabled(False)
        for button in (self.btn_fit_x, self.btn_fit_y, self.btn_fit_all):
            button.setEnabled(False)
        self.lbl_window.setText("窗口 —")
        self.lbl_full.setText("全量 —")
        self.lbl_visible.setText("可见 0 条 · 0 点")
        self.lbl_cache.setText(f"缓存 —/{self._cache_budget_mb} MiB")
        self._sync_combos()
        self.banner_label.setText(
            f"<b>预览会话未创建</b><br>{message}")
        self.banner.setVisible(True)
        cache_error = (code == "CACHE_BUDGET_EXCEEDED"
                       or "CACHE_BUDGET_EXCEEDED" in str(message))
        self.btn_raise.setVisible(cache_error)
        self.btn_reduce.setVisible(cache_error)
        self.btn_nocache.setVisible(cache_error)
        if not cache_error:
            self.btn_raise.setVisible(False)
            self.btn_reduce.setText("返回主窗口")
            self.btn_reduce.setVisible(True)
            self.btn_nocache.setVisible(False)

    def show_notice(self, text: str) -> None:
        self.banner_label.setText(text)
        self.banner.setVisible(True)
        self.btn_raise.setVisible(False)
        self.btn_reduce.setVisible(False)
        self.btn_nocache.setVisible(False)

    def _on_raise_budget(self) -> None:
        suggested = max(self._cache_budget_mb * 2, self._cache_budget_mb + 64)
        value, accepted = QInputDialog.getInt(
            self, "提高缓存上限", "设置新的缓存上限（MiB，32–8192）：",
            int(min(8192, suggested)), 32, 8192, 16)
        if accepted:
            self._cache_budget_mb = int(value)
            self.budget_retry_requested.emit(int(value))

    # ------------------------------------------------- 预设 / 自检接口 ----
    def plot_settings(self) -> dict:
        """可序列化的预览设置（Step 18 写入预设；Step 19 可继续扩展）。"""
        styles = {key: {"color": style.color, "line": style.line_style}
                  for key, style in self.canvas._styles.items()}
        line_widths = {key: round(float(style.line_width), 2)
                       for key, style in self.canvas._styles.items()
                       if abs(float(style.line_width) - 1.5) > 1e-3}
        result = {
            "mode": self.canvas.mode,
            "styles": styles,
            "visible": self.canvas.visible_keys(),
            "order": self.canvas.keys(),
        }
        if line_widths:
            result["line_widths"] = line_widths
        return result

    def apply_plot_settings(self, settings: dict | None) -> None:
        """恢复预设里的模式 / 颜色 / 线型 / 可见性（不取数）。"""
        if not isinstance(settings, dict):
            return
        mode = settings.get("mode")
        if mode in {value for _label, value in DISPLAY_MODES}:
            self.canvas.set_mode(str(mode))
        if "hud_tools" in settings and isinstance(settings.get("hud_tools"), list):
            self._hud_optional_tools = {str(t) for t in settings["hud_tools"] if isinstance(t, str)}
            if not defer_ui:
                self._apply_hud_tool_visibility()
        self.canvas._apply_settings_to_style(settings)  # noqa: SLF001
        self._sync_panel()
        self._sync_combos()
        self._update_top_info()
        self._update_warning()
        self._activate_keys(self.canvas.visible_keys())
        self.canvas.update()

    def _emit_settings(self) -> None:
        try:
            settings = self.plot_settings()
        except RuntimeError:
            return
        self._view_settings = settings
        self.settings_changed.emit(settings)
        self._settings_timer.start()

    def _save_view_settings_now(self) -> None:
        try:
            save_view_settings(self._view_settings)
        except Exception:  # noqa: BLE001 - 偏好落盘失败不影响预览
            pass

    # ------------------------------------------------- 自检辅助 ----
    def visible_points(self) -> dict[str, int]:
        result = {}
        for key in self.canvas.visible_keys():
            cache = self.canvas.cache_for(key)
            result[key] = 0 if cache is None else len(cache.times)
        return result

    def select_all(self) -> None:
        self.panel.select_all()

    def select_none(self) -> None:
        self.panel.select_none()

    def set_signal_visible(self, key: str, visible: bool) -> None:
        self.panel.set_visible(key, visible)

    # ------------------------------------------------- 关闭 ----
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._closed:
            super().closeEvent(event)
            return
        self._closed = True
        self._session_gen += 1
        self._prefetch_timer.stop()
        self._settings_timer.stop()
        self._save_view_settings_now()
        self._save_window_prefs()
        self.canvas._refine_timer.stop()  # noqa: SLF001
        self.canvas._pan_timer.stop()  # noqa: SLF001
        worker = self._add_worker
        self._add_worker = None
        if worker is not None and worker.isRunning():
            # 断开到本窗口的所有信号，防止窗口销毁后排队槽回调触发 RuntimeError；
            # 完成后自动从 _ORPHAN_WORKERS 移除并回收，消除进程级内存泄漏。
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:  # noqa: BLE001
                    pass
            worker.setParent(None)
            _ORPHAN_WORKERS.add(worker)

            def _reap(w=worker) -> None:
                _ORPHAN_WORKERS.discard(w)
                try:
                    w.deleteLater()
                except RuntimeError:
                    pass

            worker.finished.connect(_reap)
            if not worker.isRunning():
                _reap()
        self.canvas.close_session()
        if self._session is not None:
            try:
                self._session.close()
            except Exception:  # noqa: BLE001
                pass
            self._session = None
        self.closed.emit()
        super().closeEvent(event)




# ---------------------------------------------------------------------------
# 辅助：小色点图标 & SlideDrawer 兼容加载
# ---------------------------------------------------------------------------






# ---------------------------------------------------------------------------
# 新增组件 1：MinimapScrubber（28px 概览缩略条）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 新增组件 2：CursorReadoutDrawer（A/B 游标读数抽屉）
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# 新增组件 3：ChartStyleDrawer（Excel 式右侧曲线与图表样式抽屉）
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# 新增组件 3.5：SelectedSignalsPanel（右侧 CANalyzer 风格交互图例：正方形色块 + Y 值列 + 按需样式入口）
# ---------------------------------------------------------------------------



















# ---------------------------------------------------------------------------
# v1.0.0 组件：紧凑信号胶囊条（叠加/单轴/X-Y）、浮动游标条、浮动视图设置弹层
# ---------------------------------------------------------------------------






# ---------------------------------------------------------------------------
# 新增组件 4：PreviewWorkspace（嵌入主窗口的预览工作区 · 全宽泳道 + 悬浮仪表条）
# ---------------------------------------------------------------------------
class PreviewWorkspace(QWidget):
    """可嵌入 MainWindow 的全宽波形分析工作区（泳道内嵌顶条 + 底部悬浮仪表条 + 上下文浮层）。"""

    sidebar_toggle_requested = Signal()
    maximize_toggle_requested = Signal(bool)
    export_html_requested = Signal()
    refresh_requested = Signal()
    start_preview_requested = Signal()
    cancel_preview_requested = Signal()
    signals_dropped = Signal(list)
    quick_add_signals_requested = Signal(list)
    copy_from_tab_requested = Signal(int)
    plot_state_changed = Signal(set, dict)
    settings_changed = Signal(dict)
    time_format_changed = Signal(str)
    budget_retry_requested = Signal(int)
    reduce_selection_requested = Signal()
    no_cache_requested = Signal()
    ref_line_deleted = Signal(object)
    new_computed_requested = Signal()
    computed_edit_requested = Signal(str)
    computed_delete_requested = Signal(str)
    remove_signals_requested = Signal(list)
    right_sidebar_pin_changed = Signal(bool)
    session_changed = Signal()  # 数据源被替换或清空（事件检索等依赖会话的工具窗口据此失效）

    def __init__(self, *, time_format: str = "relative_s",
                 time_format_choices: list[tuple[str, str]] | None = None,
                 cache_budget_mb: int = 200,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("previewWorkspace")
        self.setAcceptDrops(True)

        self._session = None
        self._info: dict = {}
        self._stats: list[dict] = []
        self._config: dict = {}
        self._initial_keys: list[str] = []
        self._format_meta: dict = {}
        self._static_data: dict | None = None
        self._on_refetch = None
        self._annotation_menu_hook = None
        self._cache_budget_mb = int(cache_budget_mb or 200)
        self._cache_bytes = 0
        self._cache_hit = False
        self._time_format = str(time_format or "relative_s")
        self._choices = list(time_format_choices or TIME_FORMAT_CHOICES)
        saved = load_view_settings()
        self._view_settings = {k: v for k, v in saved.items() if k not in ("visible", "order")}
        self._error_code: str | None = None
        self._closed = False
        self._lane_popups: list = []
        # 外部数据源的文件/工作表来源信息由主窗口从外部数据面板同步进来；
        # Rust 会话的 info() 只返回曲线级元数据，不包含这些 provenance 字段。
        self._signal_source_metadata: dict[str, dict] = {}
        self._session_gen: int = 0
        self._add_worker: AddSignalsWorker | None = None
        self._pending_keys: list[str] = []
        self._prefetch_idle_ticks = 0
        self._loading_keys: set[str] = set()
        self._cancelled_loading_keys: set[str] = set()
        self._warm_pyramid_keys: set[str] = set()
        self._materialized_computed_json: dict[str, str] = {}
        self._last_drawer_sig: tuple | None = None
        self._prefetch_seen_busy = False
        self._last_time_format_ms = 0.0
        self._solo_backup: dict[str, bool] | None = None
        self._solo_key: str | None = None
        self._minimap_user_pref: bool | None = None  # None=缩放时自动显示，True/False=用户强制
        self._overview_populated = False
        self._drawer_guard = False
        self._maximized: bool = False
        self._layout_animating: bool = False
        self._drawer_animating: bool = False
        self._legend_visible: bool = False
        self._legend_saved_width: int = 304
        self._right_saved_heights: dict[str, int] = {"selected": 360, "axis": 260, "drawer": 240}
        self._streaming_preview_active: bool = False
        self._prefetch_pending_refresh: bool = False
        self._uncached_keys: set[str] = set()
        self._pending_computed_keys: set[str] = set()
        self._show_units: bool = bool(self._view_settings.get("show_units", True))
        self._palette_id: str = color_palettes.get_palette(
            str(self._view_settings.get("palette_id") or "")
        ).id
        self._x_mode: str = "time"        # "time" | "xy"
        self._xy_x_key: str | None = None
        self._xy_y_keys: list[str] = []   # 第一项为主 Y 轴，后续为可选叠加 Y 轴
        self._xy_align: str = "zoh"
        self._xy_style: str = "scatter"
        self._xy_bar_guard: bool = False
        self._xy_dirty: bool = True
        self._xy_has_plotted: bool = False
        self._computed_specs: dict[str, computed_expr.ComputedSignalSpec] = {}
        self._computed_errors: dict[str, str] = {}

        self._build_ui()
        self._setup_shortcuts()

        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setInterval(250)
        self._prefetch_timer.timeout.connect(self._poll_prefetch)

        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(300)
        self._settings_timer.timeout.connect(self._save_view_settings_now)

        self.apply_theme()

    # ----------------------------------------------------------- 构建 UI ----
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 多视图标签栏（共享同一 PlotSession，按当前视图懒加载） ----
        self.tab_strip = view_tabs.ViewTabStrip(self)
        outer.addWidget(self.tab_strip, 0)

        # ---- Tier-2 Local Plot Toolbar (42px) ----
        self.setMinimumWidth(420)
        self.local_bar = QFrame(self)
        self.local_bar.setObjectName("plotLocalBar")
        self.local_bar.setFixedHeight(42)
        self.local_bar.setMinimumWidth(0)
        self.local_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bar = QHBoxLayout(self.local_bar)
        bar.setContentsMargins(8, 0, 8, 0)
        bar.setSpacing(4)

        self.btn_sidebar = QToolButton(self.local_bar)
        self.btn_sidebar.setObjectName("plotIconBtn")
        self.btn_sidebar.setCheckable(True)
        self.btn_sidebar.setChecked(True)
        self.btn_sidebar.setFixedSize(30, 28)
        self.btn_sidebar.setIconSize(QSize(16, 16))
        self.btn_sidebar.setToolTip("展开或折叠左侧信号面板")
        self.btn_sidebar.clicked.connect(self.sidebar_toggle_requested.emit)
        bar.addWidget(self.btn_sidebar)

        bar.addWidget(self._make_vsep(self.local_bar))

        # 显式「开始预览」主按钮 + 加载中止按钮（默认不自动导入 BLF，避免全选信号卡死）
        if ui_kit is not None and hasattr(ui_kit, "ProgressButton"):
            self.btn_start_preview = ui_kit.ProgressButton("开始预览", self.local_bar)
            self.btn_start_preview.setMinimumWidth(92)
            self.btn_start_preview.setFixedHeight(28)
        else:
            self.btn_start_preview = QPushButton("开始预览", self.local_bar)
            self.btn_start_preview.setFixedHeight(28)
        self.btn_start_preview.setObjectName("previewStartBtn")
        self.btn_start_preview.setToolTip("按当前已选信号加载 BLF 波形数据（避免全选自动导入卡顿）")
        self.btn_start_preview.clicked.connect(self.start_preview_requested.emit)
        bar.addWidget(self.btn_start_preview)

        self.btn_cancel_preview = QToolButton(self.local_bar)
        self.btn_cancel_preview.setObjectName("cancelTaskBtn")
        self.btn_cancel_preview.setFixedSize(28, 28)
        self.btn_cancel_preview.setIconSize(QSize(15, 15))
        self.btn_cancel_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_preview.setToolTip("中止当前预览数据加载")
        self.btn_cancel_preview.setVisible(False)
        self.btn_cancel_preview.clicked.connect(self.cancel_preview_requested.emit)
        bar.addWidget(self.btn_cancel_preview)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_fit_all = QToolButton(self.local_bar)
        self.btn_fit_all.setObjectName("plotToolBtn")
        self.btn_fit_all.setText("适配")
        self.btn_fit_all.setIconSize(QSize(14, 14))
        self.btn_fit_all.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_all.setFixedHeight(26)
        self.btn_fit_all.setToolTip("全量复位（R / F）")
        self._fit_menu = QMenu(self)
        self._act_fit_all_m = self._fit_menu.addAction("全量复位")
        self._act_fit_all_m.setShortcut(QKeySequence("R"))
        self._act_fit_all_m.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        self._act_fit_x_m = self._fit_menu.addAction("适配时间轴 (X)")
        self._act_fit_y_m = self._fit_menu.addAction("适配 Y 轴量程")
        self._act_fit_all_m.triggered.connect(self._on_fit_all_clicked)
        self._act_fit_x_m.triggered.connect(self._on_fit_x_clicked)
        self._act_fit_y_m.triggered.connect(self._on_fit_y_clicked)
        self.btn_fit_all.setMenu(self._fit_menu)
        self.btn_fit_all.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addWidget(self.btn_fit_all)

        self.btn_fit_x = QToolButton(self.local_bar)
        self.btn_fit_x.setObjectName("plotToolBtn")
        self.btn_fit_x.setText("X")
        self.btn_fit_x.setIconSize(QSize(15, 15))
        self.btn_fit_x.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_x.setFixedHeight(28)
        self.btn_fit_x.setToolTip("适配时间轴全范围（保留 Y 轴缩放）")
        bar.addWidget(self.btn_fit_x)

        self.btn_fit_y = QToolButton(self.local_bar)
        self.btn_fit_y.setObjectName("plotToolBtn")
        self.btn_fit_y.setText("Y")
        self.btn_fit_y.setIconSize(QSize(15, 15))
        self.btn_fit_y.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_fit_y.setFixedHeight(28)
        self.btn_fit_y.setToolTip("按当前时间窗口适配各 Y 轴量程")
        bar.addWidget(self.btn_fit_y)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_undo = QToolButton(self.local_bar)
        self.btn_undo.setObjectName("plotIconBtn")
        self.btn_undo.setFixedSize(28, 26)
        self.btn_undo.setIconSize(QSize(15, 15))
        self.btn_undo.setToolTip("撤销视图缩放（Ctrl+Z）")
        bar.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(self.local_bar)
        self.btn_redo.setObjectName("plotIconBtn")
        self.btn_redo.setFixedSize(28, 26)
        self.btn_redo.setIconSize(QSize(15, 15))
        self.btn_redo.setToolTip("重做视图缩放（Ctrl+Y）")
        bar.addWidget(self.btn_redo)

        bar.addStretch(1)

        # 显示模式分段按钮：车道 | 同单位 | 叠加 | 单轴 | X-Y
        self._mode_seg = QFrame(self.local_bar)
        self._mode_seg.setObjectName("plotModeSegment")
        m_row = QHBoxLayout(self._mode_seg)
        m_row.setContentsMargins(2, 2, 2, 2)
        m_row.setSpacing(2)
        self._mode_buttons: dict[str, QToolButton] = {}
        for label, mode_val in (
            ("车道", "lanes"),
            ("同单位", "unit_lanes"),
            ("叠加", "multi_axis"),
            ("单轴", "single_axis"),
        ):
            btn = QToolButton(self._mode_seg)
            btn.setObjectName("plotModeBtn")
            btn.setText(label)
            btn.setCheckable(True)
            btn.setFixedHeight(24)
            btn.clicked.connect(lambda _c=False, m=mode_val: self.apply_mode(m))
            m_row.addWidget(btn)
            self._mode_buttons[mode_val] = btn
        self._btn_xy_mode = QToolButton(self._mode_seg)
        self._btn_xy_mode.setObjectName("plotModeBtn")
        self._btn_xy_mode.setText("X-Y")
        self._btn_xy_mode.setCheckable(True)
        self._btn_xy_mode.setFixedHeight(24)
        self._btn_xy_mode.setToolTip("切换到 X-Y 信号关系图（直接分别选择 X 轴与 Y 轴信号）")
        self._btn_xy_mode.clicked.connect(lambda _c=False: self.set_x_mode("xy"))
        m_row.addWidget(self._btn_xy_mode)
        bar.addWidget(self._mode_seg)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_single_cursor = QToolButton(self.local_bar)
        self.btn_single_cursor.setObjectName("plotToggleChip")
        self.btn_single_cursor.setText("游尺")
        self.btn_single_cursor.setIconSize(QSize(14, 14))
        self.btn_single_cursor.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_single_cursor.setCheckable(True)
        self.btn_single_cursor.setFixedHeight(26)
        self.btn_single_cursor.setToolTip("单游尺 C（拖动竖线或双击画布定位，Esc 清除）")
        self.btn_single_cursor.toggled.connect(self._on_single_cursor_toggled)
        bar.addWidget(self.btn_single_cursor)

        self.btn_ab = QToolButton(self.local_bar)
        self.btn_ab.setObjectName("plotToggleChip")
        self.btn_ab.setText("双游标")
        self.btn_ab.setIconSize(QSize(14, 14))
        self.btn_ab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_ab.setCheckable(True)
        self.btn_ab.setFixedHeight(26)
        self.btn_ab.setToolTip("A/B 双游标测量（直接拖动竖线，Esc 清除）")
        self.btn_ab.toggled.connect(self._on_ab_button_toggled)
        bar.addWidget(self.btn_ab)

        self.btn_ref_lines = QToolButton(self.local_bar)
        self.btn_ref_lines.setObjectName("plotToolBtn")
        self.btn_ref_lines.setText("参考线")
        self.btn_ref_lines.setIcon(ui_icons.icon("ref-line", size=14))
        self.btn_ref_lines.setIconSize(QSize(14, 14))
        self.btn_ref_lines.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_ref_lines.setCheckable(True)
        self.btn_ref_lines.setFixedHeight(26)
        self.btn_ref_lines.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ref_lines.setToolTip("水平参考线管理")
        self.btn_ref_lines.clicked.connect(self._on_ref_lines_btn_clicked)
        bar.addWidget(self.btn_ref_lines)

        self.btn_equal_lanes = QToolButton(self.local_bar)
        self.btn_equal_lanes.setObjectName("plotToolBtn")
        self.btn_equal_lanes.setText(i18n.tr("恢复等高"))
        self.btn_equal_lanes.setFixedHeight(26)
        self.btn_equal_lanes.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_equal_lanes.setToolTip(i18n.tr("将所有泳道一键恢复为等高排布"))
        self.btn_equal_lanes.clicked.connect(self._on_reset_lane_heights)
        self.btn_equal_lanes.setVisible(False)
        bar.addWidget(self.btn_equal_lanes)

        self.btn_style = QToolButton(self.local_bar)
        self.btn_style.setObjectName("hudViewBtn")
        self.btn_style.setText("视图")
        self.btn_style.setIconSize(QSize(14, 14))
        self.btn_style.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_style.setCheckable(True)
        self.btn_style.setChecked(False)
        self.btn_style.setFixedHeight(26)
        self.btn_style.setToolTip("坐标轴、概览、配色方案与参考线")
        self.btn_style.toggled.connect(self._on_style_button_toggled)
        bar.addWidget(self.btn_style)

        self._export_menu = QMenu(self)
        self._act_copy_img = self._export_menu.addAction("复制波形截图")
        self._act_copy_img.setShortcut(QKeySequence("Ctrl+Shift+C"))
        self._act_copy_img.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        self._act_copy_img.triggered.connect(self.copy_waveform_screenshot)
        self._act_png = self._export_menu.addAction("保存波形截图 (PNG)")
        self._act_png.triggered.connect(self.export_view_png)
        self._act_csv = self._export_menu.addAction("导出当前时间窗口 (CSV)")
        self._act_csv.triggered.connect(self.export_window_csv)
        self._export_menu.addSeparator()
        self._act_html = self._export_menu.addAction("导出离线交互报告 (HTML)")
        self._act_html.triggered.connect(self.export_html_requested.emit)

        self.btn_export = QToolButton(self.local_bar)
        self.btn_export.setObjectName("plotToolBtn")
        self.btn_export.setText("导出 ▾")
        self.btn_export.setIconSize(QSize(15, 15))
        self.btn_export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_export.setMenu(self._export_menu)
        self.btn_export.setFixedHeight(28)
        bar.addWidget(self.btn_export)

        bar.addWidget(self._make_vsep(self.local_bar))

        self.btn_legend = QToolButton(self.local_bar)
        self.btn_legend.setObjectName("sidebarToggleBtn")
        self.btn_legend.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_legend.setCheckable(True)
        self.btn_legend.setChecked(True)
        self.btn_legend.setFixedSize(28, 28)
        self.btn_legend.setIconSize(QSize(16, 16))
        self.btn_legend.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_legend.setToolTip(i18n.tr("展开或收起右侧图例与视图栏"))
        self.btn_legend.clicked.connect(lambda checked=False: self.set_legend_visible(bool(checked)))
        bar.addWidget(self.btn_legend)

        self.btn_maximize = QToolButton(self.local_bar)
        self.btn_maximize.setObjectName("plotIconBtn")
        self.btn_maximize.setCheckable(True)
        self.btn_maximize.setChecked(False)
        self.btn_maximize.setFixedSize(28, 26)
        self.btn_maximize.setIconSize(QSize(15, 15))
        self.btn_maximize.setToolTip("最大化曲线画布：一键收起 / 还原两侧栏（快捷键 M）")
        self.btn_maximize.clicked.connect(
            lambda checked=False: self.maximize_toggle_requested.emit(bool(checked))
        )
        bar.addWidget(self.btn_maximize)

        outer.addWidget(self.local_bar, 0)
        # v1.0：默认收起传统顶部局部工具栏，主操控迁移至画布底部悬浮仪表条（兼容控件仍保留）
        self.local_bar.setVisible(False)

        # ---- 可选：输入已过期提醒条（默认隐藏） ----
        self._stale_bar = QFrame(self)
        self._stale_bar.setObjectName("plotStaleBar")
        st_row = QHBoxLayout(self._stale_bar)
        st_row.setContentsMargins(12, 5, 12, 5)
        st_row.setSpacing(8)
        self._stale_label = QLabel("", self._stale_bar)
        self._stale_label.setObjectName("plotStaleText")
        st_row.addWidget(self._stale_label, 1)
        self._btn_refresh = QPushButton("刷新", self._stale_bar)
        self._btn_refresh.setObjectName("plotStaleRefreshBtn")
        self._btn_refresh.setFixedHeight(22)
        self._btn_refresh.clicked.connect(self.refresh_requested.emit)
        st_row.addWidget(self._btn_refresh, 0)
        self._stale_bar.setVisible(False)
        outer.addWidget(self._stale_bar, 0)

        # ---- 可选：加载进度 / 量纲警告细条（仅在触发时出现，零底栏污染） ----
        self._inline_notice = QLabel("", self)
        self._inline_notice.setObjectName("plotInlineNotice")
        self._inline_notice.setContentsMargins(12, 4, 12, 4)
        self._inline_notice.setVisible(False)
        outer.addWidget(self._inline_notice, 0)

        # ---- F1：缓存超额内联横幅（保留全部三个动作按钮） ----
        self.banner = QFrame(self)
        self.banner.setObjectName("plotBanner")
        banner_layout = QVBoxLayout(self.banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        banner_layout.setSpacing(6)
        self.banner_label = QLabel("", self.banner)
        self.banner_label.setObjectName("plotBannerText")
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_raise = QPushButton("提高上限并重试", self.banner)
        self.btn_raise.setObjectName("plotBannerButton")
        self.btn_raise.clicked.connect(self._on_raise_budget)
        self.btn_reduce = QPushButton("只预览更少报文", self.banner)
        self.btn_reduce.setObjectName("plotBannerButton")
        self.btn_reduce.clicked.connect(self.reduce_selection_requested.emit)
        self.btn_nocache = QPushButton("不建缓存继续（较慢）", self.banner)
        self.btn_nocache.setObjectName("plotBannerButton")
        self.btn_nocache.clicked.connect(self.no_cache_requested.emit)
        actions.addWidget(self.btn_raise)
        actions.addWidget(self.btn_reduce)
        actions.addWidget(self.btn_nocache)
        actions.addStretch(1)
        banner_layout.addLayout(actions)
        self.banner.setVisible(False)
        outer.addWidget(self.banner, 0)

        # ---- 主体区：左主波形画布 | 右侧 CANalyzer 交互图例（底部按需展开样式/游标设置） ----
        self._workspace_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._workspace_splitter.setObjectName("previewWorkspaceSplitter")
        self._workspace_splitter.setChildrenCollapsible(False)
        self._workspace_splitter.setHandleWidth(5)

        main_col = QWidget(self._workspace_splitter)
        main_col.setMinimumWidth(260)
        self._stage_container = main_col
        main_col.installEventFilter(self)
        main_v = QVBoxLayout(main_col)
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.setSpacing(0)

        # ---- 全视图统一顶部可折叠信号标签条（车道 / 同单位 / 叠加 / 单轴 / X-Y） ----
        self.signal_chip_strip = SignalChipStrip(main_col)
        self.signal_chip_strip.setVisible(False)
        self.signal_chip_strip.signal_selected.connect(self._on_canvas_series_clicked)
        self.signal_chip_strip.color_requested.connect(self._on_lane_color_requested)
        self.signal_chip_strip.style_requested.connect(self._open_curve_style_popover)
        self.signal_chip_strip.menu_requested.connect(self._show_signal_action_menu)
        self.signal_chip_strip.visibility_toggled.connect(self._on_chip_visibility_toggled)
        self.signal_chip_strip.add_signal_requested.connect(self.sidebar_toggle_requested.emit)
        self.signal_chip_strip.add_computed_requested.connect(self.new_computed_requested.emit)
        self.signal_chip_strip.collapsed_changed.connect(lambda _c: self._position_floating_overlays())
        main_v.addWidget(self.signal_chip_strip, 0)

        # ---- 直接置顶 X-Y 轴选择条（仅在 X-Y 模式下显身） ----
        self._xy_bar = QFrame(main_col)
        self._xy_bar.setObjectName("xyControlBar")
        xyb = QHBoxLayout(self._xy_bar)
        xyb.setContentsMargins(10, 6, 10, 6)
        xyb.setSpacing(8)

        lbl_bx = QLabel("X 轴", self._xy_bar)
        lbl_bx.setObjectName("styleFieldLabel")
        xyb.addWidget(lbl_bx, 0)

        self.combo_xy_bar_x = QComboBox(self._xy_bar)
        self.combo_xy_bar_x.setObjectName("styleTargetCombo")
        self.combo_xy_bar_x.setIconSize(QSize(10, 10))
        self.combo_xy_bar_x.setMinimumWidth(140)
        self.combo_xy_bar_x.setMaximumWidth(260)
        self.combo_xy_bar_x.setFixedHeight(26)
        self.combo_xy_bar_x.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_xy_bar_x.currentIndexChanged.connect(self._on_xy_bar_x_changed)
        xyb.addWidget(self.combo_xy_bar_x, 1)

        self.btn_xy_bar_swap = QToolButton(self._xy_bar)
        self.btn_xy_bar_swap.setObjectName("plotToolBtn")
        self.btn_xy_bar_swap.setText("⇄")
        self.btn_xy_bar_swap.setFixedSize(28, 26)
        self.btn_xy_bar_swap.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_swap.setToolTip("互换 X 轴与 Y 轴信号")
        self.btn_xy_bar_swap.clicked.connect(self.swap_xy_signals)
        xyb.addWidget(self.btn_xy_bar_swap, 0)

        lbl_by = QLabel("Y 轴", self._xy_bar)
        lbl_by.setObjectName("styleFieldLabel")
        xyb.addWidget(lbl_by, 0)

        self.combo_xy_bar_y = QComboBox(self._xy_bar)
        self.combo_xy_bar_y.setObjectName("styleTargetCombo")
        self.combo_xy_bar_y.setIconSize(QSize(10, 10))
        self.combo_xy_bar_y.setMinimumWidth(140)
        self.combo_xy_bar_y.setMaximumWidth(260)
        self.combo_xy_bar_y.setFixedHeight(26)
        self.combo_xy_bar_y.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_xy_bar_y.currentIndexChanged.connect(self._on_xy_bar_y_changed)
        xyb.addWidget(self.combo_xy_bar_y, 1)

        self._xy_extra_menu = QMenu(self._xy_bar)
        self.btn_xy_bar_extra_y = QToolButton(self._xy_bar)
        self.btn_xy_bar_extra_y.setObjectName("plotToolBtn")
        self.btn_xy_bar_extra_y.setText("+ 叠加 Y ▾")
        self.btn_xy_bar_extra_y.setFixedHeight(26)
        self.btn_xy_bar_extra_y.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_xy_bar_extra_y.setMenu(self._xy_extra_menu)
        self.btn_xy_bar_extra_y.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_extra_y.setToolTip("可选：在同一 X 轴上叠加显示更多 Y 轴信号")
        xyb.addWidget(self.btn_xy_bar_extra_y, 0)

        xyb.addWidget(self._make_vsep(self._xy_bar))

        self.combo_xy_bar_style = QComboBox(self._xy_bar)
        self.combo_xy_bar_style.setObjectName("styleTimeCombo")
        self.combo_xy_bar_style.setFixedHeight(26)
        self.combo_xy_bar_style.addItem("散点", "scatter")
        self.combo_xy_bar_style.addItem("轨迹连线", "line")
        self.combo_xy_bar_style.currentIndexChanged.connect(self._on_xy_bar_style_changed)
        xyb.addWidget(self.combo_xy_bar_style, 0)

        self.combo_xy_bar_align = QComboBox(self._xy_bar)
        self.combo_xy_bar_align.setObjectName("styleTimeCombo")
        self.combo_xy_bar_align.setFixedHeight(26)
        self.combo_xy_bar_align.addItem("ZOH 保持", "zoh")
        self.combo_xy_bar_align.addItem("线性插值", "linear")
        self.combo_xy_bar_align.currentIndexChanged.connect(self._on_xy_bar_align_changed)
        xyb.addWidget(self.combo_xy_bar_align, 0)

        self.btn_xy_bar_plot = QPushButton("绘制", self._xy_bar)
        self.btn_xy_bar_plot.setObjectName("primaryButton")
        self.btn_xy_bar_plot.setFixedHeight(26)
        self.btn_xy_bar_plot.setMinimumWidth(68)
        self.btn_xy_bar_plot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xy_bar_plot.setToolTip("按所选 X 轴与 Y 轴信号计算并绘制 X-Y 图（避免每次改选自动重算）")
        self.btn_xy_bar_plot.clicked.connect(self.plot_xy_now)
        xyb.addWidget(self.btn_xy_bar_plot, 0)

        xyb.addStretch(1)
        self._xy_bar.setVisible(False)
        main_v.addWidget(self._xy_bar, 0)

        self._stage_stack = QStackedWidget(main_col)

        # Page 0：极简空态画布 + 显式「开始预览」引导按钮
        self._empty_page = QWidget(self._stage_stack)
        self._empty_page.setObjectName("plotEmptyState")
        e_lay = QVBoxLayout(self._empty_page)
        e_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.setSpacing(12)
        self._empty_icon = QLabel(self._empty_page)
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.addWidget(self._empty_icon)
        self._empty_text = QLabel("在左侧添加 BLF 与 DBC，勾选或拖入需要查看的信号后点击「开始预览」",
                                  self._empty_page)
        self._empty_text.setObjectName("plotEmptyText")
        self._empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_text.setWordWrap(True)
        e_lay.addWidget(self._empty_text)
        self._empty_sub = QLabel("为避免全选信号自动导入导致卡顿，预览数据需手动点击开始加载",
                                 self._empty_page)
        self._empty_sub.setObjectName("hintLabel")
        self._empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_sub.setWordWrap(True)
        e_lay.addWidget(self._empty_sub)
        self.btn_empty_start = QPushButton("开始预览", self._empty_page)
        self.btn_empty_start.setObjectName("primaryButton")
        self.btn_empty_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_start.setFixedHeight(34)
        self.btn_empty_start.setMinimumWidth(144)
        self.btn_empty_start.setEnabled(False)
        self.btn_empty_start.clicked.connect(self.start_preview_requested.emit)
        e_lay.addWidget(self.btn_empty_start, 0, Qt.AlignmentFlag.AlignHCenter)
        self._stage_stack.addWidget(self._empty_page)

        # Page 1：PlotScrollArea(PlotCanvas) 直到底边，零底栏
        self.scroll = PlotScrollArea(self._stage_stack)
        self.scroll.setObjectName("plotScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas = PlotCanvas(self.scroll, time_format=self._time_format)
        self.canvas.set_empty_message("暂无可见信号 · 请在右侧「图例 · 已选信号」栏勾选或拖入信号")
        self.scroll.setWidget(self.canvas)
        self._stage_stack.addWidget(self.scroll)

        # Page 2：自定义 X-Y 信号轴画布（类 CANalyzer X-Y Mode）
        self.xy_canvas = XyPlotCanvas(self._stage_stack)
        self.xy_canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        self.xy_canvas.sample_hovered.connect(self.canvas.set_external_readout_time)
        self.xy_canvas.y_axis_clicked.connect(self._on_xy_y_axis_clicked)
        self._stage_stack.addWidget(self.xy_canvas)

        # Page 3：空白新标签页的「从已加载信号快速添加」内联选择器
        self._empty_tab_picker = LoadedSignalsQuickPicker(self._stage_stack, embedded=True)
        self._empty_tab_picker.signals_chosen.connect(self.quick_add_signals_requested.emit)
        self._empty_tab_picker.copy_tab_requested.connect(self.copy_from_tab_requested.emit)
        self._stage_stack.addWidget(self._empty_tab_picker)

        self._stage_stack.setCurrentIndex(0)
        main_v.addWidget(self._stage_stack, 1)

        # ---- 底部全宽概览缩略条 ----
        self.minimap = MinimapScrubber(main_col)
        self.minimap.setVisible(False)
        self.minimap.window_requested.connect(self._on_minimap_window_requested)
        self.minimap.fit_requested.connect(self._on_minimap_fit_requested)
        main_v.addWidget(self.minimap, 0)

        self._main_col = main_col
        self._main_v = main_v
        self._readout_enabled = False
        self.live_readouts = LiveReadoutPanel(main_col)
        self.live_readouts.setVisible(False)
        self.live_readouts.expanded_changed.connect(lambda _expanded: self._position_floating_overlays())
        self.live_readouts.popout_requested.connect(self.popout_live_readouts)
        self.live_readouts.capture_requested.connect(self._on_readout_capture)
        self.live_readouts.color_requested.connect(self._on_lane_color_requested)
        self.live_readouts.menu_requested.connect(self._show_signal_action_menu)
        self.live_readouts.computed_edit_requested.connect(self.computed_edit_requested.emit)
        self.live_readouts.computed_delete_requested.connect(self.computed_delete_requested.emit)
        self.live_readouts.visibility_toggled.connect(self.set_signal_visible)
        main_v.addWidget(self.live_readouts, 0)

        # ---- 悬浮控件 1：顶部居中游标实时读数条（开启游尺/游标时显身） ----
        self.cursor_float_strip = CursorFloatStrip(main_col)
        self.cursor_float_strip.clear_requested.connect(self._clear_all_cursors)
        self._clipboard_toast = plot_clipboard.ClipboardToast(main_col)

        # ---- 悬浮控件 2：左下快捷胶囊（+ 信号 | ƒ 公式 | 已隐藏计数） ----
        self.floating_quick_pill = QFrame(main_col)
        self.floating_quick_pill.setObjectName("floatingQuickPill")
        self.floating_quick_pill.setFixedHeight(36)
        qp_row = QHBoxLayout(self.floating_quick_pill)
        qp_row.setContentsMargins(5, 0, 5, 0)
        qp_row.setSpacing(2)

        self.btn_hud_add_sig = QToolButton(self.floating_quick_pill)
        self.btn_hud_add_sig.setObjectName("hudQuickBtn")
        self.btn_hud_add_sig.setText("+ 信号")
        self.btn_hud_add_sig.setFixedHeight(26)
        self.btn_hud_add_sig.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_add_sig.setToolTip("打开信号库（Ctrl+K）")
        self.btn_hud_add_sig.clicked.connect(self.sidebar_toggle_requested.emit)
        qp_row.addWidget(self.btn_hud_add_sig, 0)

        qp_row.addWidget(self._make_vsep(self.floating_quick_pill))

        self.btn_hud_add_calc = QToolButton(self.floating_quick_pill)
        self.btn_hud_add_calc.setObjectName("hudQuickBtn")
        self.btn_hud_add_calc.setText("ƒ 公式")
        self.btn_hud_add_calc.setFixedHeight(26)
        self.btn_hud_add_calc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_add_calc.setToolTip("新建计算信号")
        self.btn_hud_add_calc.clicked.connect(self.new_computed_requested.emit)
        qp_row.addWidget(self.btn_hud_add_calc, 0)

        self._qp_hidden_sep = self._make_vsep(self.floating_quick_pill)
        self._qp_hidden_sep.setVisible(False)
        qp_row.addWidget(self._qp_hidden_sep)

        self.btn_hud_hidden_sigs = QToolButton(self.floating_quick_pill)
        self.btn_hud_hidden_sigs.setObjectName("hudQuickBtn")
        self.btn_hud_hidden_sigs.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_hud_hidden_sigs.setIconSize(QSize(13, 13))
        self.btn_hud_hidden_sigs.setFixedHeight(26)
        self.btn_hud_hidden_sigs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_hidden_sigs.setToolTip("查看并恢复已隐藏信号")
        self.btn_hud_hidden_sigs.setVisible(False)
        self.btn_hud_hidden_sigs.clicked.connect(self._show_hidden_signals_menu)
        qp_row.addWidget(self.btn_hud_hidden_sigs, 0)

        # ---- 悬浮控件 3：底部居中极简悬浮仪表控制条（默认仅放极少核心图标 + 可自定义扩展） ----
        saved_hud = self._view_settings.get("hud_tools")
        self._hud_optional_tools: set[str] = (
            {str(t) for t in saved_hud if isinstance(t, str)}
            if isinstance(saved_hud, list)
            else set()
        )
        self.floating_hud = QFrame(main_col)
        self.floating_hud.setObjectName("floatingHudBar")
        self.floating_hud.setFixedHeight(36)
        hud_row = QHBoxLayout(self.floating_hud)
        hud_row.setContentsMargins(5, 0, 5, 0)
        hud_row.setSpacing(3)

        # 核心组 1：布局模式（车道 | 同单位 | 叠加 | 单轴 | X-Y）
        self._mode_seg.setParent(self.floating_hud)
        hud_row.addWidget(self._mode_seg, 0)
        self._hud_sep_nav = self._make_vsep(self.floating_hud)
        hud_row.addWidget(self._hud_sep_nav)

        # 核心组 2：适配复位（撤销/重做为可选工具）
        for w in (self.btn_fit_all, self.btn_undo, self.btn_redo):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)
        self._hud_sep_meas = self._make_vsep(self.floating_hud)
        hud_row.addWidget(self._hud_sep_meas)

        # 核心组 3：测量（单游尺 | 双游标；参考线/恢复等高为可选工具）
        for w in (self.btn_single_cursor, self.btn_ab, self.btn_ref_lines, self.btn_equal_lanes):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)
        self._hud_sep_ext = self._make_vsep(self.floating_hud)
        hud_row.addWidget(self._hud_sep_ext)

        # 可选工具：独立图例浮窗 & 复制截图 & 视图设置浮层
        self.btn_hud_legend_popout = QToolButton(self.floating_hud)
        self.btn_hud_legend_popout.setObjectName("plotIconBtn")
        self.btn_hud_legend_popout.setCheckable(True)
        self.btn_hud_legend_popout.setFixedSize(28, 26)
        self.btn_hud_legend_popout.setIconSize(QSize(15, 15))
        self.btn_hud_legend_popout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_legend_popout.setToolTip(i18n.tr("弹出独立图例浮窗"))
        self.btn_hud_legend_popout.clicked.connect(self._on_hud_legend_popout_clicked)
        hud_row.addWidget(self.btn_hud_legend_popout, 0)

        self.btn_hud_copy_img = QToolButton(self.floating_hud)
        self.btn_hud_copy_img.setObjectName("plotIconBtn")
        self.btn_hud_copy_img.setFixedSize(28, 26)
        self.btn_hud_copy_img.setIconSize(QSize(15, 15))
        self.btn_hud_copy_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_copy_img.setToolTip(i18n.tr("复制截图") + " (Ctrl+Shift+C)")
        self.btn_hud_copy_img.clicked.connect(self.copy_waveform_screenshot)
        hud_row.addWidget(self.btn_hud_copy_img, 0)

        for w in (self.btn_style, self.btn_maximize):
            w.setParent(self.floating_hud)
            hud_row.addWidget(w, 0)

        self.btn_hud_customize = QToolButton(self.floating_hud)
        self.btn_hud_customize.setObjectName("plotIconBtn")
        self.btn_hud_customize.setFixedSize(26, 26)
        self.btn_hud_customize.setIconSize(QSize(14, 14))
        self.btn_hud_customize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hud_customize.setToolTip(i18n.tr("自定义底部工具栏图标"))
        self.btn_hud_customize.clicked.connect(self._show_hud_customize_menu)
        hud_row.addWidget(self.btn_hud_customize, 0)

        for ov in (self.floating_hud, self.floating_quick_pill, self.cursor_float_strip):
            eff = QGraphicsDropShadowEffect(ov)
            eff.setBlurRadius(22)
            eff.setOffset(0, 4)
            eff.setColor(QColor(28, 27, 25, 28))
            ov.setGraphicsEffect(eff)
            ov.raise_()

        self._workspace_splitter.addWidget(main_col)

        # 右侧栏（与左侧栏平级结构对称）：上方「图例 · 已选信号」| 中间平级可折叠「坐标轴与视图」| 按需抽屉 + 底部置顶占位
        self._right_pane = QFrame(self._workspace_splitter)
        self._right_pane.setObjectName("previewRightPane")
        self._right_pane.setMinimumWidth(220)
        self._right_pane.setMaximumWidth(560)
        rp_lay = QVBoxLayout(self._right_pane)
        rp_lay.setContentsMargins(0, 0, 0, 0)
        rp_lay.setSpacing(0)
        self._right_pane_layout = rp_lay

        self._right_splitter = QSplitter(Qt.Orientation.Vertical, self._right_pane)
        self._right_splitter.setObjectName("previewRightSplitter")
        self._right_splitter.setChildrenCollapsible(False)
        self._right_splitter.setHandleWidth(4)

        self.selected_panel = SelectedSignalsPanel(self._right_splitter)
        self.selected_panel.setMinimumHeight(140)
        self.selected_panel.set_show_units(self._show_units, emit=False)
        self._right_splitter.addWidget(self.selected_panel)

        self.axis_view_panel = AxisViewPanel(time_choices=self._choices, parent=self._right_splitter)
        self.axis_view_panel.setMinimumHeight(140)
        self.axis_view_panel.set_state(
            time_format=self._time_format,
            show_mean=True,
            show_units=self._show_units,
        )
        self._right_splitter.addWidget(self.axis_view_panel)

        self.drawer = _DockInspectorDrawer(target_width=304, parent=self._right_splitter)
        self.cursor_drawer = CursorReadoutDrawer(self.drawer)
        self.style_drawer = ChartStyleDrawer(time_choices=self._choices, include_global=False, parent=self.drawer)
        self.drawer.register_page("cursor", "A/B 游标详表", self.cursor_drawer)
        self.drawer.register_page("style", "曲线样式设置", self.style_drawer)
        self._right_splitter.addWidget(self.drawer)
        self._right_splitter.setStretchFactor(0, 3)
        self._right_splitter.setStretchFactor(1, 2)
        self._right_splitter.setStretchFactor(2, 2)
        self._right_splitter.setSizes([380, 260, 0])

        # 点击图例/泳道 ··· 弹出的轻量单曲线样式气泡浮层
        self.curve_popover = CurveStylePopover(self)
        # 坐标轴与视图独立悬浮窗（可自由拖动、置顶，关闭后自动归位右侧栏）
        self.view_popover = ViewRefFloatingWindow(self, title_key="坐标轴与视图")
        self.view_popover.closed.connect(self._on_view_popover_closed)
        # 图例 · 已选信号独立悬浮窗（可自由拖动、置顶，关闭后自动归位右侧栏）
        self.legend_popover = ViewRefFloatingWindow(self, title_key="图例 · 已选信号")
        self.legend_popover.closed.connect(self._on_legend_popover_closed)
        # 实时读数独立悬浮窗（可自由拖动、缩放、置顶，关闭后自动回到底部）
        self.readout_popover = ViewRefFloatingWindow(
            self, title_key="实时读数", default_width=760, default_height=280
        )
        self.readout_popover.closed.connect(self._on_readout_popover_closed)
        self.btn_pin_right_sidebar = self.selected_panel.btn_pin

        rp_lay.addWidget(self._right_splitter, 1)
        # 底部弹性占位：图例与坐标轴栏全折叠且抽屉关闭时显身，保证标题栏严格置顶不往下跑
        self._right_bottom_fill = QWidget(self._right_pane)
        self._right_bottom_fill.setObjectName("previewRightBottomFill")
        self._right_bottom_fill.setStyleSheet("background: transparent;")
        self._right_bottom_fill.setVisible(False)
        rp_lay.addWidget(self._right_bottom_fill, 0)

        self._workspace_splitter.addWidget(self._right_pane)
        self._workspace_splitter.setStretchFactor(0, 1)
        self._workspace_splitter.setStretchFactor(1, 0)
        self._workspace_splitter.setSizes([720, 312])
        # v1.0：默认隐藏右侧栏，画布全宽直抵窗口最右缘
        self._right_pane.setVisible(False)
        self.btn_legend.setChecked(False)

        outer.addWidget(self._workspace_splitter, 1)

        # ---- 连接内部信号 ----
        self.btn_fit_all.clicked.connect(self._on_fit_all_clicked)
        self.btn_fit_x.clicked.connect(self._on_fit_x_clicked)
        self.btn_fit_y.clicked.connect(self._on_fit_y_clicked)
        self.btn_undo.clicked.connect(self.canvas.undo_view)
        self.btn_redo.clicked.connect(self.canvas.redo_view)

        self.canvas.view_refreshed.connect(self._on_canvas_view_refreshed)
        self.canvas.cursor_data_changed.connect(self.cursor_drawer.update_data)
        self.canvas.cursor_data_changed.connect(self.selected_panel.update_cursor_readout)
        self.selected_panel.color_changed.connect(self._on_selected_panel_color_changed)
        self.canvas.cursor_data_changed.connect(self.live_readouts.update_payload)
        self.canvas.cursor_data_changed.connect(self._on_cursor_float_updated)
        self.canvas.viewport_changed.connect(self._on_canvas_viewport_changed)
        self.canvas.series_clicked.connect(self._on_canvas_series_clicked)
        self.canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        self.canvas.lane_solo_requested.connect(self._on_lane_solo_requested)
        self.canvas.lane_hide_requested.connect(self._on_lane_hide_requested)
        self.canvas.lane_style_requested.connect(self._on_lane_style_requested)
        self.canvas.lane_color_requested.connect(self._on_lane_color_requested)
        self.canvas.lane_heights_changed.connect(self._sync_equal_lanes_button)
        self.canvas.lane_popup_requested.connect(self._open_lane_popup)
        self.canvas.y_axis_clicked.connect(self._on_canvas_y_axis_clicked)

        self.selected_panel.style_requested_at.connect(self._on_legend_style_requested_at)
        self.selected_panel.style_requested.connect(self._on_legend_style_requested)
        self.selected_panel.style_toggle_requested.connect(self._on_legend_style_toggled)
        self.selected_panel.collapse_toggled.connect(lambda _c: self._sync_right_pane_layout())
        self.selected_panel.popout_requested.connect(self.popout_legend_panel)
        self.selected_panel.pin_toggled.connect(self.right_sidebar_pin_changed.emit)
        self.selected_panel.y_range_requested.connect(self._open_y_range_for_key)
        self.selected_panel.show_units_toggled.connect(self._on_show_units_toggled)
        self.selected_panel.display_settings_requested.connect(self._on_display_settings_requested)
        self.selected_panel.set_xy_x_requested.connect(self._on_set_xy_x_from_menu)
        self.selected_panel.set_xy_y_requested.connect(self._on_set_xy_y_from_menu)
        self.selected_panel.group_create_requested.connect(self._on_group_create_requested)
        self.selected_panel.group_ungroup_requested.connect(self._on_group_ungroup_requested)
        self.selected_panel.group_rename_requested.connect(self._on_group_rename_requested)

        self.axis_view_panel.collapse_toggled.connect(lambda _c: self._sync_right_pane_layout())
        self.axis_view_panel.popout_requested.connect(self.popout_axis_panel)
        self.axis_view_panel.y_axis_selected.connect(self._on_axis_y_selected)
        self.axis_view_panel.y_axis_range_applied.connect(self._on_axis_y_range_applied)
        self.axis_view_panel.time_format_changed.connect(self._on_style_time_format_changed)
        self.axis_view_panel.minimap_toggled.connect(self._on_style_minimap_toggled)
        self.axis_view_panel.mean_toggled.connect(self._on_style_mean_toggled)
        self.axis_view_panel.show_units_toggled.connect(self._on_show_units_toggled)
        self.axis_view_panel.palette_changed.connect(self._on_palette_changed)
        self.axis_view_panel.add_ref_line_requested.connect(self._on_add_ref_line_requested)
        self.axis_view_panel.ref_line_toggled.connect(self._on_ref_line_toggled)
        self.axis_view_panel.ref_line_edit_requested.connect(self._on_edit_ref_line_requested)
        self.axis_view_panel.ref_line_delete_requested.connect(self._on_delete_ref_line_requested)
        self.axis_view_panel.x_mode_changed.connect(self.set_x_mode)
        self.axis_view_panel.xy_signal_changed.connect(self.set_xy_signal)
        self.axis_view_panel.xy_y_signal_changed.connect(self.set_xy_y_signal)
        self.axis_view_panel.xy_swap_requested.connect(self.swap_xy_signals)
        self.axis_view_panel.xy_plot_requested.connect(self.plot_xy_now)
        self.axis_view_panel.xy_align_changed.connect(self.set_xy_align)
        self.axis_view_panel.xy_style_changed.connect(self.set_xy_style)

        self.cursor_drawer.row_hovered.connect(self.canvas.set_highlight_key)
        self.cursor_drawer.row_menu_requested.connect(self._show_signal_action_menu)
        self.cursor_drawer.clear_requested.connect(self.canvas.clear_ab_cursors)

        for sp in (self.style_drawer, self.curve_popover.style_panel):
            sp.color_changed.connect(self._on_style_color_changed)
            sp.line_style_changed.connect(self._on_style_line_style_changed)
            sp.pen_style_changed.connect(self._on_style_pen_style_changed)
            sp.line_width_changed.connect(self._on_style_line_width_changed)
            sp.palette_changed.connect(self._on_palette_changed)
            sp.mean_toggled.connect(self._on_style_mean_toggled)
            sp.y_range_changed.connect(self._on_style_y_range_changed)
            sp.outlier_filter_changed.connect(self._on_style_outlier_filter_changed)
            sp.time_format_changed.connect(self._on_style_time_format_changed)
            sp.minimap_toggled.connect(self._on_style_minimap_toggled)
            sp.target_changed.connect(self.canvas.set_selected_key)

        self.drawer.visibility_changed.connect(self._on_drawer_visibility_changed)
        self.drawer.page_changed.connect(self._on_drawer_page_changed)
        self.drawer.close_requested.connect(self._on_drawer_closed)
        if hasattr(self.drawer, "width_changed"):
            self.drawer.width_changed.connect(self._on_drawer_width_changed)

        self.canvas._palette_id = self._palette_id  # noqa: SLF001
        self.axis_view_panel.set_palette_id(self._palette_id)
        self.style_drawer.set_palette_id(self._palette_id)
        self.curve_popover.style_panel.set_palette_id(self._palette_id)
        self.selected_panel.set_palette_id(self._palette_id)
        self._sync_mode_buttons()
        self._set_toolbar_enabled(False)
        self._apply_hud_tool_visibility()
        self._sync_right_pane_layout()

    @staticmethod
    def _make_vsep(parent: QWidget) -> QFrame:
        sep = QFrame(parent)
        sep.setObjectName("plotBarDivider")
        sep.setFixedSize(1, 16)
        return sep

    def _setup_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        bindings = [
            ("R", self.canvas.fit_all),
            ("F", self.canvas.fit_all),
            ("M", lambda: self.maximize_toggle_requested.emit(not self._maximized)),
            ("Escape", self._on_escape_pressed),
            ("Left", lambda: self.canvas.pan_pixels(
                max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False)),
            ("Right", lambda: self.canvas.pan_pixels(
                -max(40.0, self.canvas.width() * 0.18), fetch=True, coarse=False)),
            ("+", lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False)),
            ("=", lambda: self.canvas.zoom_at(0.75, fetch=True, coarse=False)),
            ("-", lambda: self.canvas.zoom_at(1.33, fetch=True, coarse=False)),
            ("Ctrl+Z", self.canvas.undo_view),
            ("Ctrl+Y", self.canvas.redo_view),
            ("Ctrl+Shift+Z", self.canvas.redo_view),
            ("Ctrl+Shift+C", self.copy_waveform_screenshot),
        ]
        self._shortcuts: list[QShortcut] = []
        for seq, slot in bindings:
            sc = QShortcut(QKeySequence(seq), self, activated=slot)
            sc.setContext(ctx)
            self._shortcuts.append(sc)

    def _on_escape_pressed(self) -> None:
        if self.canvas._select_anchor is not None:  # noqa: SLF001
            self.canvas._select_anchor = None  # noqa: SLF001
            self.canvas._select_pos = None  # noqa: SLF001
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
            self.canvas.update()
            return
        if self.canvas._cursor_a is not None or self.canvas._cursor_b is not None:  # noqa: SLF001
            self.canvas.set_ab_mode(False)
            self._sync_drawer_buttons()
            return
        if self.canvas._single_cursor_enabled or self.canvas._cursor_c is not None:  # noqa: SLF001
            self.canvas.set_single_cursor_mode(False)
            self._sync_drawer_buttons()
            return
        if self.drawer.is_open():
            self.drawer.close_drawer()
            self._on_drawer_closed()

    def _set_toolbar_enabled(self, enabled: bool) -> None:
        for w in (self.btn_fit_all, self.btn_fit_x, self.btn_fit_y,
                  self.btn_undo, self.btn_redo, self.btn_single_cursor,
                  self.btn_ab, self.btn_ref_lines, self.btn_style, self.btn_export,
                  self._btn_xy_mode, *self._mode_buttons.values()):
            w.setEnabled(bool(enabled))
        self._readout_enabled = bool(enabled)
        if not self._readout_enabled and hasattr(self, "readout_popover") and self.readout_popover.isVisible():
            self.readout_popover.hide()
        if self.live_readouts.parentWidget() is getattr(self, "_main_col", None):
            self.live_readouts.setVisible(self._readout_enabled)

    # --------------------------------------------------- v1.0 悬浮控件与泳道联动 ----
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "_stage_container", None) and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest
        ):
            self._position_floating_overlays()
        return super().eventFilter(obj, event)

    def _position_floating_overlays(self) -> None:
        host = getattr(self, "_stage_container", None)
        if host is None:
            return
        w, h = int(host.width()), int(host.height())
        if w < 120 or h < 120:
            return
        mm_h = self.minimap.height() if self.minimap.isVisible() else 0
        readout_h = (
            self.live_readouts.height()
            if hasattr(self, "live_readouts")
            and self.live_readouts.isVisible()
            and self.live_readouts.parentWidget() is getattr(self, "_main_col", None)
            else 0
        )
        dock = getattr(self, "_bottom_dock", None)
        dock_h = dock.height() if dock is not None and dock.isVisible() else 0
        bottom_y = max(12, h - mm_h - readout_h - dock_h - 46)

        qp_w = 0
        has_qp = hasattr(self, "floating_quick_pill")
        if has_qp:
            qp_w = self.floating_quick_pill.sizeHint().width()

        if hasattr(self, "floating_hud"):
            hud_w = min(w - 24, self.floating_hud.sizeHint().width())
            if has_qp and qp_w + 14 + 12 + hud_w + 12 <= w:
                # 宽度足够容纳左右两枚胶囊时，优先居中；若左侧胶囊变宽（如出现隐藏计数）则轻微右让，避免隐藏左下快捷胶囊
                hud_x = min(w - hud_w - 12, max(14 + qp_w + 12, (w - hud_w) // 2))
                self.floating_quick_pill.setGeometry(14, bottom_y, qp_w, 36)
                self.floating_quick_pill.setVisible(True)
            else:
                hud_x = max(12, (w - hud_w) // 2)
                if has_qp:
                    self.floating_quick_pill.setVisible(False)
            self.floating_hud.setGeometry(hud_x, bottom_y, hud_w, 36)

        if hasattr(self, "cursor_float_strip") and self.cursor_float_strip.isVisible():
            cw = min(w - 32, self.cursor_float_strip.sizeHint().width())
            cy = max(12, bottom_y - 34)
            self.cursor_float_strip.setGeometry(max(12, (w - cw) // 2), cy, cw, 28)

        if hasattr(self, "_clipboard_toast") and self._clipboard_toast.isVisible():
            self._clipboard_toast.reposition()

    def _on_cursor_float_updated(self, payload: dict) -> None:
        if hasattr(self, "cursor_float_strip"):
            if self.cursor_float_strip.update_payload(payload, selected_key=self.canvas.selected_key()):
                self._position_floating_overlays()
        if hasattr(self, "signal_chip_strip") and self.signal_chip_strip.isVisible():
            self.signal_chip_strip.update_readouts(plot_enum.chip_readouts(payload))

    def _on_readout_capture(self, tag: str, time: float) -> None:
        self.canvas.set_cursor_time(tag, time)
        self._sync_drawer_buttons()

    def _clear_all_cursors(self) -> None:
        self.canvas.set_ab_mode(False)
        self.canvas.set_single_cursor_mode(False)
        self._sync_drawer_buttons()

    def _return_selected_panel_to_right_pane(self) -> None:
        if self.selected_panel.parentWidget() is not self._right_splitter:
            self.selected_panel.setParent(self._right_splitter)
            self._right_splitter.insertWidget(0, self.selected_panel)
            self.selected_panel.setVisible(True)
        self.selected_panel.set_popout_button_visible(True)
        self.selected_panel.set_pin_visible(True)

    def _return_axis_panel_to_right_pane(self) -> None:
        if self.axis_view_panel.parentWidget() is not self._right_splitter:
            self.axis_view_panel.setParent(self._right_splitter)
            insert_idx = 1 if self.selected_panel.parentWidget() is self._right_splitter else 0
            self._right_splitter.insertWidget(insert_idx, self.axis_view_panel)
            self.axis_view_panel.setVisible(True)
        self.axis_view_panel.set_popout_button_visible(True)

    def popout_legend_panel(self) -> None:
        """将右侧「图例 · 已选信号」弹出为可自由拖动、置顶的独立悬浮窗；关闭后自动归位右侧栏。"""
        self.selected_panel.set_collapsed(False, emit=False)
        self.selected_panel.set_popout_button_visible(False)
        self.selected_panel.set_pin_visible(False)
        self.legend_popover.host_widget(self.selected_panel)
        anchor = self.mapToGlobal(QPoint(max(240, self.width() - 20), 56))
        self.legend_popover.show_near(anchor)
        self._sync_right_pane_layout()
        self._sync_drawer_buttons()

    def popout_axis_panel(self, *, tab: str | None = None) -> None:
        """将右侧「坐标轴与视图」弹出为可自由拖动、置顶的独立悬浮窗；关闭后自动归位右侧栏。"""
        self.axis_view_panel.set_collapsed(False, emit=False)
        if tab is not None:
            self.axis_view_panel.set_active_tab(tab)
        self.axis_view_panel.set_popout_button_visible(False)
        self.view_popover.host_widget(self.axis_view_panel)
        anchor = self.mapToGlobal(QPoint(max(240, self.width() - 20), 96))
        self.view_popover.show_near(anchor)
        self._sync_right_pane_layout()
        self._sync_drawer_buttons()

    def _on_hud_legend_popout_clicked(self, checked: bool) -> None:
        if checked:
            self.popout_legend_panel()
        elif self.legend_popover.isVisible():
            self.legend_popover.hide()

    def _open_view_popover(self, anchor_btn: QToolButton, *, tab: str | None = None) -> None:
        self.axis_view_panel.set_collapsed(False, emit=False)
        if tab is not None:
            self.axis_view_panel.set_active_tab(tab)
        self.axis_view_panel.set_popout_button_visible(False)
        self.view_popover.host_widget(self.axis_view_panel)
        anchor = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() // 2, 0))
        self.view_popover.show_above(anchor)
        self._sync_right_pane_layout()
        self._drawer_guard = True
        try:
            active_tab = self.axis_view_panel.active_tab()
            self.btn_style.setChecked(active_tab == "view")
            self.btn_ref_lines.setChecked(active_tab == "ref_lines")
        finally:
            self._drawer_guard = False

    def _on_ref_lines_btn_clicked(self) -> None:
        if self.is_legend_visible() and self.axis_view_panel.parentWidget() is self._right_splitter:
            self.axis_view_panel.set_active_tab("ref_lines")
            self.axis_view_panel.set_collapsed(False, emit=False)
            self._sync_right_pane_layout()
            self.btn_ref_lines.setChecked(False)
            return
        if self.view_popover.isVisible() and self.axis_view_panel.active_tab() == "ref_lines":
            self.view_popover.hide()
        else:
            self._open_view_popover(self.btn_ref_lines, tab="ref_lines")

    def _on_view_popover_closed(self) -> None:
        self._return_axis_panel_to_right_pane()
        self._sync_right_pane_layout()
        self._drawer_guard = True
        try:
            self.btn_style.setChecked(False)
            self.btn_ref_lines.setChecked(False)
        finally:
            self._drawer_guard = False

    def _on_legend_popover_closed(self) -> None:
        self._return_selected_panel_to_right_pane()
        self._sync_right_pane_layout()
        self._sync_drawer_buttons()

    def attach_bottom_dock(self, widget: QWidget) -> None:
        """把一个工具面板（事件检索）停靠在波形 / 概览条之下、实时读数之上。"""
        self._bottom_dock = widget
        widget.setParent(self._main_col)
        self._main_v.insertWidget(self._main_v.indexOf(self.live_readouts), widget, 0)

    def bottom_dock_changed(self) -> None:
        self._position_floating_overlays()

    def ab_range(self) -> tuple[float, float] | None:
        """A/B 游标均已放置时返回升序的 (起, 止)。"""
        a, b = self.canvas._cursor_a, self.canvas._cursor_b  # noqa: SLF001
        if a is None or b is None:
            return None
        return (float(min(a, b)), float(max(a, b)))

    def _return_live_readouts_to_bottom(self) -> None:
        self.live_readouts.set_floating_mode(False)
        if self.live_readouts.parentWidget() is not self._main_col:
            self.live_readouts.setParent(self._main_col)
            self._main_v.addWidget(self.live_readouts, 0)
        self.live_readouts.setVisible(bool(self._readout_enabled))
        self._position_floating_overlays()

    def popout_live_readouts(self) -> None:
        """将底部「实时读数」弹出为可自由拖动、缩放与置顶的独立悬浮窗；关闭后自动回到底部。"""
        self.live_readouts.set_floating_mode(True)
        self.readout_popover.host_widget(self.live_readouts)
        anchor = self.mapToGlobal(QPoint(max(380, self.width() // 2), max(260, self.height() - 48)))
        self.readout_popover.show_above(anchor)
        self._position_floating_overlays()

    def _on_readout_popover_closed(self) -> None:
        self._return_live_readouts_to_bottom()

    def is_right_sidebar_pinned(self) -> bool:
        return bool(self.selected_panel.is_pinned())

    def set_right_sidebar_pinned(self, pinned: bool, *, emit: bool = False) -> None:
        self.selected_panel.set_pinned(bool(pinned), emit=emit)

    def hud_visible_tools(self) -> set[str]:
        return set(self._hud_optional_tools)

    def set_hud_tool_visible(self, tool_id: str, visible: bool, *, persist: bool = True) -> None:
        tid = str(tool_id or "")
        if visible:
            self._hud_optional_tools.add(tid)
        else:
            self._hud_optional_tools.discard(tid)
        self._apply_hud_tool_visibility()
        if persist:
            self._emit_settings()

    def _apply_hud_tool_visibility(self) -> None:
        opts = self._hud_optional_tools
        show_ur = "undo_redo" in opts
        self.btn_undo.setVisible(show_ur)
        self.btn_redo.setVisible(show_ur)
        self.btn_ref_lines.setVisible("ref_lines" in opts)
        self.btn_style.setVisible("view_popover" in opts)
        self.btn_hud_legend_popout.setVisible("legend_popover" in opts)
        self.btn_hud_copy_img.setVisible("screenshot" in opts)
        show_eq = bool(
            self.has_data()
            and self._x_mode == "time"
            and (self.canvas.has_custom_lane_heights() or "equal_lanes" in opts)
        )
        self.btn_equal_lanes.setVisible(show_eq)
        self._position_floating_overlays()

    def _show_hud_customize_menu(self) -> None:
        menu = QMenu(self)
        defs = [
            ("undo_redo", i18n.tr("撤销 / 重做缩放")),
            ("ref_lines", i18n.tr("参考线快捷浮窗")),
            ("view_popover", i18n.tr("坐标轴与视图浮窗")),
            ("legend_popover", i18n.tr("图例独立浮窗")),
            ("equal_lanes", i18n.tr("恢复等高泳道")),
            ("screenshot", i18n.tr("一键复制截图")),
        ]
        acts: dict = {}
        for tid, lbl in defs:
            act = menu.addAction(lbl)
            act.setCheckable(True)
            act.setChecked(tid in self._hud_optional_tools)
            acts[act] = tid
        menu.addSeparator()
        act_pop_legend = menu.addAction(ui_icons.icon("popout", size=13), i18n.tr("立即弹出图例浮窗"))
        act_pop_axis = menu.addAction(ui_icons.icon("popout", size=13), i18n.tr("立即弹出坐标轴与视图浮窗"))
        menu.addSeparator()
        act_reset = menu.addAction(i18n.tr("恢复极简默认"))
        gpos = self.btn_hud_customize.mapToGlobal(QPoint(0, -menu.sizeHint().height()))
        chosen = menu.exec(gpos)
        if chosen in acts:
            tid = acts[chosen]
            self.set_hud_tool_visible(tid, tid not in self._hud_optional_tools)
        elif chosen is act_pop_legend:
            self.popout_legend_panel()
        elif chosen is act_pop_axis:
            self.popout_axis_panel()
        elif chosen is act_reset:
            self._hud_optional_tools.clear()
            self._apply_hud_tool_visibility()
            self._emit_settings()

    def _on_lane_solo_requested(self, key: str) -> None:
        all_keys = list(self.canvas.keys())
        if len(all_keys) <= 1:
            return
        vis = self.canvas.visible_keys()
        if vis == [key] and self._solo_backup:
            for k, v in self._solo_backup.items():
                self.canvas.set_key_visible(k, bool(v))
            self._solo_backup = None
            self._solo_key = None
        else:
            self._solo_backup = {k: self.canvas.is_key_visible(k) for k in all_keys}
            self._solo_key = key
            for k in all_keys:
                self.canvas.set_key_visible(k, k == key)
        self._sync_signal_chips()
        self._emit_plot_state()

    def _on_lane_hide_requested(self, key: str) -> None:
        self.canvas.set_key_visible(key, False)
        self._sync_signal_chips()
        self._emit_plot_state()

    def _on_chip_visibility_toggled(self, key: str, visible: bool) -> None:
        self.canvas.set_key_visible(key, bool(visible))
        self._sync_signal_chips()
        self._emit_plot_state()

    def _open_lane_popup(self, title: str, keys: list[str]) -> None:
        """双击泳道弹出独立大图窗口（复用当前会话与金字塔缓存，零重解码）。"""
        if not self.has_data() or not keys:
            return
        key_tuple = tuple(str(k) for k in keys if k)
        for existing in list(self._lane_popups):
            if existing.lane_keys == key_tuple:
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return
        popup = plot_lane_popup.LanePopupWindow(
            title=title,
            keys=list(key_tuple),
            main_canvas=self.canvas,
            canvas_factory=PlotCanvas,
            parent=self,
        )
        popup.closed.connect(self._on_lane_popup_closed)
        popup.computed_edit_requested.connect(self.computed_edit_requested.emit)
        popup.computed_delete_requested.connect(self.computed_delete_requested.emit)
        popup.y_range_requested.connect(self._open_y_range_for_key)
        popup.color_requested.connect(self._on_lane_color_requested)
        popup.visibility_toggled.connect(self.set_signal_visible)
        self._lane_popups.append(popup)
        popup.show()
        popup.raise_()

    def _on_lane_popup_closed(self, popup) -> None:
        if popup in self._lane_popups:
            self._lane_popups.remove(popup)

    def _close_all_lane_popups(self) -> None:
        for popup in list(self._lane_popups):
            try:
                popup.close()
            except RuntimeError:
                pass
        self._lane_popups.clear()

    def set_signal_source_metadata(self, entries: list[dict] | None) -> None:
        """同步外部信号的文件来源元数据，并刷新主画布及已打开的弹窗。"""
        fields = ("message", "source_kind", "source_id", "source_path", "count")
        source_meta: dict[str, dict] = {}
        for entry in entries or []:
            key = str(entry.get("key") or "")
            if not key:
                continue
            source_meta[key] = {
                field: entry[field] for field in fields if field in entry
            }
        self._signal_source_metadata = source_meta
        self._refresh_lane_popup_metadata()

    def _merge_signal_source_metadata(self) -> None:
        """在会话信息重建 canvas 元数据后，补回真实数据源的文件来源信息。"""
        for key, source_meta in self._signal_source_metadata.items():
            meta = self.canvas._signal_meta.get(key)  # noqa: SLF001
            if isinstance(meta, dict):
                meta.update(source_meta)

    def _refresh_lane_popup_metadata(self) -> None:
        """把主画布最新的信号元数据同步到已打开的泳道弹窗（不重取数据）。"""
        self._merge_signal_source_metadata()
        for popup in list(self._lane_popups):
            refresh = getattr(popup, "refresh_shared_metadata", None)
            if refresh is None:
                continue
            try:
                refresh()
            except RuntimeError:
                # 弹窗对象可能已在 Qt 侧销毁；下一次打开会重新从主画布继承。
                continue

    def _on_reset_lane_heights(self) -> None:
        self.canvas.reset_lane_heights()
        self._sync_equal_lanes_button()
        self._emit_settings()

    def _sync_equal_lanes_button(self) -> None:
        if hasattr(self, "btn_equal_lanes"):
            opts = getattr(self, "_hud_optional_tools", set())
            show = bool(
                self.has_data()
                and self._x_mode == "time"
                and (self.canvas.has_custom_lane_heights() or "equal_lanes" in opts)
            )
            if self.btn_equal_lanes.isVisible() != show:
                self.btn_equal_lanes.setVisible(show)
                self._position_floating_overlays()

    def _on_lane_color_requested(self, key: str) -> None:
        if not key:
            return
        cur_col = self.canvas.style(key).color
        hex_c = plot_color_actions.pick_series_color(self, cur_col, palette_id=self._palette_id)
        if hex_c:
            self._on_style_color_changed(key, hex_c)

    def _open_curve_style_popover(self, key: str, global_pos: QPoint) -> None:
        if not key:
            return
        self.canvas.set_selected_key(key)
        self._sync_style_drawer()
        self.style_drawer.select_series(key)
        self.curve_popover.style_panel.select_series(key)
        self.curve_popover.show_near(global_pos)

    def _on_lane_style_requested(self, key: str, global_pos: QPoint) -> None:
        """点击泳道顶条或信号胶囊的 ···：打开综合信号设置菜单（曲线样式只是其中一项）。"""
        self._show_signal_action_menu(key, global_pos)

    def _show_signal_action_menu(self, key: str, global_pos: QPoint) -> None:
        """统一信号动作菜单（泳道 ··· / 顶部芯片 ··· / 实时读数 / 游标详表）。"""
        if not key:
            return
        self.canvas.set_selected_key(key)
        vis = bool(self.canvas.is_key_visible(key))
        is_comp = plot_signal_menu.is_computed_key(key)
        menu = QMenu(self)
        acts = plot_signal_menu.populate_signal_menu(
            menu,
            key=key,
            visible=vis,
            is_computed=is_comp,
            can_style=self.has_data(),
            can_y_range=self.has_data(),
            can_display=True,
            can_solo=(len(self.canvas.keys()) > 1),
            can_hide=True,
            can_xy=self.has_data(),
            can_remove=True,
        )
        try:
            chosen = menu.exec(global_pos)
        finally:
            menu.setParent(None)
            menu.deleteLater()
        if chosen is None:
            return
        if chosen is acts.get("style"):
            self._open_curve_style_popover(key, global_pos)
        elif chosen is acts.get("color"):
            self._on_lane_color_requested(key)
        elif chosen is acts.get("y_range"):
            self._open_y_range_for_key(key)
        elif chosen is acts.get("display"):
            self.selected_panel.display_settings_requested.emit(key)
        elif chosen is acts.get("vis"):
            self._on_chip_visibility_toggled(key, not vis)
        elif chosen is acts.get("solo"):
            self._on_lane_solo_requested(key)
        elif chosen is acts.get("edit_computed"):
            self.computed_edit_requested.emit(key)
        elif chosen is acts.get("delete_computed"):
            self.computed_delete_requested.emit(key)
        elif chosen is acts.get("set_x"):
            self.selected_panel.set_xy_x_requested.emit(key)
        elif chosen is acts.get("set_y"):
            self.selected_panel.set_xy_y_requested.emit(key)
        elif chosen is acts.get("remove"):
            self.remove_signals_requested.emit([key])

    def _show_hidden_signals_menu(self) -> None:
        hidden = [k for k in self.canvas.keys() if not self.canvas.is_key_visible(k)]
        if not hidden:
            return
        menu = QMenu(self)
        act_all = menu.addAction(f"恢复全部隐藏信号 ({len(hidden)})")
        menu.addSeparator()
        acts: dict = {}
        for k in hidden:
            meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
            name = str(meta.get("signal") or k)
            acts[menu.addAction(name)] = k
        try:
            chosen = menu.exec(self.btn_hud_hidden_sigs.mapToGlobal(QPoint(0, -menu.sizeHint().height())))
        finally:
            menu.setParent(None)
            menu.deleteLater()
        if chosen is act_all:
            for k in hidden:
                self.canvas.set_key_visible(k, True)
            self._sync_signal_chips()
            self._emit_plot_state()
        elif chosen in acts:
            self.canvas.set_key_visible(acts[chosen], True)
            self._sync_signal_chips()
            self._emit_plot_state()

    def _sync_signal_chips(self) -> None:
        if not hasattr(self, "signal_chip_strip"):
            return
        keys = list(self.canvas.keys())
        hidden_cnt = sum(1 for k in keys if not self.canvas.is_key_visible(k))
        if hasattr(self, "btn_hud_hidden_sigs"):
            has_h = hidden_cnt > 0
            self.btn_hud_hidden_sigs.setText(str(hidden_cnt))
            self.btn_hud_hidden_sigs.setVisible(has_h)
            self._qp_hidden_sep.setVisible(has_h)
        show_strip = bool(self.has_data() and keys)
        self.signal_chip_strip.setVisible(show_strip)
        if not show_strip:
            # 清空全部后不能保留旧卡片：标签条内部仍有 _chip_frames/_items 状态
            self.signal_chip_strip.set_items([], selected_key=None)
            self._position_floating_overlays()
            return
        items: list[dict] = []
        for k in keys:
            meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
            items.append({
                "key": k,
                "name": str(meta.get("signal") or k),
                "color": self.canvas.style(k).color,
                "visible": self.canvas.is_key_visible(k),
            })
        self.signal_chip_strip.set_items(items, selected_key=self.canvas.selected_key())
        if self.canvas._has_visible_enum():  # noqa: SLF001
            self.signal_chip_strip.update_readouts(plot_enum.chip_readouts(self.canvas._cursor_data_payload()))
        self._position_floating_overlays()

    # ----------------------------------------------------------- 右侧图例与抽屉联动 ----
    def is_legend_visible(self) -> bool:
        return bool(self._legend_visible and self._right_pane.isVisible())

    def set_legend_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag == self._legend_visible and self._right_pane.isVisible() == flag:
            return
        if not flag:
            w = int(self._right_pane.width())
            if w >= 220:
                self._legend_saved_width = w
            self._legend_visible = False
            self._right_pane.setVisible(False)
        else:
            if self.view_popover.isVisible():
                self.view_popover.hide()
            if self.legend_popover.isVisible():
                self.legend_popover.hide()
            self._return_selected_panel_to_right_pane()
            self._return_axis_panel_to_right_pane()
            self._legend_visible = True
            self._right_pane.setVisible(True)
            total_w = max(600, int(self._workspace_splitter.width()))
            rw = max(220, min(520, int(self._legend_saved_width or 304)))
            self._workspace_splitter.setSizes([max(260, total_w - rw), rw])
            self._sync_right_pane_layout()
        self.btn_legend.blockSignals(True)
        try:
            self.btn_legend.setChecked(flag)
        finally:
            self.btn_legend.blockSignals(False)
        self._sync_legend_toggle_icon()
        self._position_floating_overlays()

    def _sync_legend_toggle_icon(self) -> None:
        is_open = bool(self._legend_visible and self._right_pane.isVisible())
        self.btn_legend.setIcon(
            ui_icons.icon("panel-right-filled" if is_open else "panel-right", size=16)
        )
        self.btn_legend.setToolTip(
            i18n.tr("收起右侧图例与视图栏") if is_open else i18n.tr("展开右侧图例与视图栏")
        )

    def _on_single_cursor_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        self.canvas.set_single_cursor_mode(bool(checked))
        self._sync_drawer_buttons()

    def _on_ab_button_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        self.canvas.set_ab_mode(bool(checked))
        self._sync_drawer_buttons()

    def _sync_right_pane_layout(self) -> None:
        """同步右侧栏「图例 · 已选信号」与「坐标轴与视图」折叠/展开/弹出高度，全折叠时严格置顶。"""
        sel_docked = self.selected_panel.parentWidget() is self._right_splitter
        axis_docked = self.axis_view_panel.parentWidget() is self._right_splitter
        if not sel_docked and self.legend_popover.isVisible():
            self.legend_popover.sync_hosted_size()
        if not axis_docked and self.view_popover.isVisible():
            self.view_popover.sync_hosted_size()

        header_h = 34
        sel_col = self.selected_panel.is_collapsed() if sel_docked else True
        axis_col = self.axis_view_panel.is_collapsed() if axis_docked else True
        drawer_open = self.drawer.isVisible() and self.drawer.is_open()

        docked_widgets = [self._right_splitter.widget(i) for i in range(self._right_splitter.count())]
        cur_sizes = list(self._right_splitter.sizes())
        for idx, w in enumerate(docked_widgets):
            if idx >= len(cur_sizes):
                continue
            if w is self.selected_panel and not sel_col and cur_sizes[idx] > 60:
                self._right_saved_heights["selected"] = int(cur_sizes[idx])
            elif w is self.axis_view_panel and not axis_col and cur_sizes[idx] > 60:
                self._right_saved_heights["axis"] = int(cur_sizes[idx])
            elif w is self.drawer and drawer_open and cur_sizes[idx] > 60:
                self._right_saved_heights["drawer"] = int(cur_sizes[idx])

        if sel_docked:
            if sel_col:
                self.selected_panel.setMinimumHeight(header_h)
                self.selected_panel.setMaximumHeight(header_h)
            else:
                self.selected_panel.setMinimumHeight(140)
                self.selected_panel.setMaximumHeight(16777215)

        if axis_docked:
            if axis_col:
                self.axis_view_panel.setMinimumHeight(header_h)
                self.axis_view_panel.setMaximumHeight(header_h)
            else:
                self.axis_view_panel.setMinimumHeight(140)
                self.axis_view_panel.setMaximumHeight(16777215)

        docked_sections = (1 if sel_docked else 0) + (1 if axis_docked else 0)
        all_docked_collapsed = (not sel_docked or sel_col) and (not axis_docked or axis_col) and not drawer_open
        if all_docked_collapsed:
            collapsed_h = header_h * docked_sections + self._right_splitter.handleWidth() * max(0, docked_sections - 1)
            self._right_splitter.setMaximumHeight(max(0, collapsed_h))
            sizes_c = [
                (header_h if w in (self.selected_panel, self.axis_view_panel) else 0)
                for w in docked_widgets
            ]
            self._right_splitter.setSizes(sizes_c)
            self._right_bottom_fill.setVisible(True)
            self._right_pane_layout.setStretchFactor(self._right_splitter, 0)
            self._right_pane_layout.setStretchFactor(self._right_bottom_fill, 1)
            self._sync_drawer_buttons()
            return

        self._right_bottom_fill.setVisible(False)
        self._right_pane_layout.setStretchFactor(self._right_splitter, 1)
        self._right_pane_layout.setStretchFactor(self._right_bottom_fill, 0)
        self._right_splitter.setMaximumHeight(16777215)

        pane_h = self._right_pane.height() if self._right_pane.height() > 160 else 640
        used = (header_h if (sel_docked and sel_col) else 0) + (header_h if (axis_docked and axis_col) else 0)
        expanded_indices: list[tuple[int, int]] = []
        new_sizes = [0] * len(docked_widgets)
        for idx, w in enumerate(docked_widgets):
            if w is self.selected_panel:
                if sel_col:
                    new_sizes[idx] = header_h
                else:
                    expanded_indices.append((idx, max(160, self._right_saved_heights.get("selected", 360))))
            elif w is self.axis_view_panel:
                if axis_col:
                    new_sizes[idx] = header_h
                else:
                    expanded_indices.append((idx, max(160, self._right_saved_heights.get("axis", 260))))
            elif w is self.drawer and drawer_open:
                expanded_indices.append((idx, max(180, self._right_saved_heights.get("drawer", 240))))
        avail = max(len(expanded_indices) * 140, pane_h - used)
        weight_sum = max(1, sum(w for _, w in expanded_indices))
        for idx, weight in expanded_indices:
            new_sizes[idx] = max(140, int(round(avail * weight / weight_sum)))
        self._right_splitter.setSizes(new_sizes)
        self._sync_drawer_buttons()

    def _on_style_button_toggled(self, checked: bool) -> None:
        if self._drawer_guard:
            return
        if self.is_legend_visible():
            if checked:
                self.axis_view_panel.set_active_tab("view")
            self.axis_view_panel.set_collapsed(not bool(checked), emit=False)
            self._sync_right_pane_layout()
            return
        if checked:
            self._open_view_popover(self.btn_style, tab="view")
        elif self.view_popover.isVisible() and self.axis_view_panel.active_tab() == "view":
            self.view_popover.hide()

    def _on_legend_style_requested_at(self, key: str, global_pos: QPoint) -> None:
        """点击图例行内 ⚙：在行旁弹出轻量单曲线样式浮层并定位到该曲线。"""
        self._last_popover_pos = QPoint(global_pos)

    def _on_legend_style_requested(self, key: str) -> None:
        """点击图例/泳道调参入口：在就近位置弹出单曲线样式浮层并定位到该曲线。"""
        if key:
            self.canvas.set_selected_key(key)
        self._sync_style_drawer()
        if key:
            self.style_drawer.select_series(key)
            self.curve_popover.style_panel.select_series(key)
        anchor = getattr(self, "_last_popover_pos", None)
        self._last_popover_pos = None
        if anchor is None:
            if self.is_legend_visible():
                anchor = self.selected_panel.mapToGlobal(
                    QPoint(0, min(80, max(40, self.selected_panel.height() // 3)))
                )
            else:
                anchor = self.mapToGlobal(QPoint(max(200, self.width() // 2), 120))
        self.curve_popover.show_near(anchor)
        self._sync_drawer_buttons()

    def _on_legend_style_toggled(self) -> None:
        """点击图例头部 ⚙：展开或折叠下方平级「坐标轴与视图」栏。"""
        if self.is_legend_visible():
            self._on_style_button_toggled(self.axis_view_panel.is_collapsed())
        else:
            self.axis_view_panel.set_collapsed(not self.axis_view_panel.is_collapsed(), emit=False)

    def _on_show_units_toggled(self, checked: bool) -> None:
        flag = bool(checked)
        self._show_units = flag
        self.selected_panel.set_show_units(flag, emit=False)
        self.axis_view_panel.set_state(show_units=flag)
        self._emit_settings()

    def _on_drawer_visibility_changed(self, visible: bool) -> None:  # noqa: ARG002
        self._on_drawer_width_changed(0)
        self._sync_right_pane_layout()

    def _on_drawer_page_changed(self, page: str) -> None:
        if page == "style":
            self._sync_style_drawer()
        self._sync_right_pane_layout()

    def _on_drawer_closed(self) -> None:
        self._on_drawer_width_changed(0)
        self._sync_right_pane_layout()

    def _sync_canvas_resize_deferred(self) -> None:
        self.canvas.set_resize_deferred(self._layout_animating or self._drawer_animating)

    def _on_drawer_width_changed(self, _width: int) -> None:
        is_anim = bool(self.drawer.is_animating()) if hasattr(self.drawer, "is_animating") else False
        if is_anim != self._drawer_animating:
            self._drawer_animating = is_anim
            self._sync_canvas_resize_deferred()

    def set_layout_animating(self, animating: bool) -> None:
        """供主窗口侧栏展开/折叠动画期间调用，暂缓画布 resize 精化并在动画结束后统一精化一次。"""
        flag = bool(animating)
        if flag != self._layout_animating:
            self._layout_animating = flag
            self._sync_canvas_resize_deferred()

    def _sync_drawer_buttons(self) -> None:
        self._drawer_guard = True
        try:
            axis_open = (
                bool(
                    self.is_legend_visible()
                    and self.axis_view_panel.parentWidget() is self._right_splitter
                    and not self.axis_view_panel.is_collapsed()
                )
                or self.view_popover.isVisible()
            )
            self.btn_single_cursor.setChecked(bool(self.canvas._single_cursor_enabled))  # noqa: SLF001
            self.btn_ab.setChecked(bool(self.canvas._ab_enabled))  # noqa: SLF001
            self.btn_style.setChecked(axis_open)
            if hasattr(self, "btn_hud_legend_popout"):
                self.btn_hud_legend_popout.setChecked(self.legend_popover.isVisible())
            self.selected_panel.set_style_open_state(axis_open)
        finally:
            self._drawer_guard = False

    # ----------------------------------------------------------- 样式抽屉回调 ----
    def _sync_style_drawer(self) -> None:
        items: list[dict] = []
        for key in self.canvas.visible_keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
                "line_style": style.line_style,
                "pen_style": getattr(style, "pen_style", "solid"),
                "custom_color": bool(getattr(style, "custom_color", False)),
                "line_width": float(style.line_width),
                "y_override": self.canvas.y_override(key),
                "y_auto": self.canvas._series_range(key),  # noqa: SLF001
                "outlier_filter": self.canvas.outlier_filter(key),
            })
        sel = self.canvas.selected_key()
        if sel not in {i["key"] for i in items}:
            sel = items[0]["key"] if items else None
            if sel is not None:
                self.canvas.set_selected_key(sel)
        drawer_sig = (
            tuple((i["key"], i["color"], i["unit"], i["line_style"], i["pen_style"], i["line_width"]) for i in items),
            sel,
        )
        if drawer_sig != self._last_drawer_sig:
            self._last_drawer_sig = drawer_sig
            self.style_drawer.set_series_list(items, selected_key=sel)
            self.curve_popover.style_panel.set_series_list(items, selected_key=sel)
        self.style_drawer.set_global_state(
            show_mean=bool(self.canvas._show_mean),  # noqa: SLF001
            time_format=self._time_format,
            minimap_visible=self.minimap.isVisible(),
        )
        self.axis_view_panel.set_state(
            show_mean=bool(self.canvas._show_mean),  # noqa: SLF001
            time_format=self._time_format,
            minimap_visible=self.minimap.isVisible(),
            show_units=self._show_units,
        )
        self._sync_xy_controls()
        self._sync_ref_lines_panel()
        self._sync_y_axes_panel()

    def _collect_y_axes_info(self) -> list[dict]:
        """收集当前视图所有可调 Y 轴元数据，供「坐标轴与视图」面板展示和编辑。"""
        entries: list[dict] = []
        if not self.has_data():
            return entries
        if self._x_mode == "xy":
            series = self.xy_canvas.series_data()
            y_label = (
                str(series[0].get("name") or "Y")
                if len(series) == 1
                else i18n.tr("X-Y 纵轴")
            )
            y_ovr = self.xy_canvas.y_override()
            lo, hi = y_ovr if y_ovr is not None else self.xy_canvas.y_range()
            col = str(series[0].get("color") or "") if series else ""
            entries.append({
                "id": "__xy_y__",
                "label": y_label,
                "keys": [str(s.get("key") or "") for s in series if s.get("key")],
                "lo": float(lo),
                "hi": float(hi),
                "locked": y_ovr is not None,
                "color": col,
            })
            return entries

        vis_keys = self.canvas.visible_keys()
        if not vis_keys:
            return entries
        mode = self.canvas.mode
        if mode == "single_axis":
            lo, hi = self.canvas.effective_y_range(vis_keys[0])
            locked = any(self.canvas.y_override(k) is not None for k in vis_keys)
            entries.append({
                "id": "__single__",
                "label": i18n.tr("共享 Y 轴"),
                "keys": list(vis_keys),
                "lo": float(lo),
                "hi": float(hi),
                "locked": locked,
                "color": self.canvas.style(vis_keys[0]).color,
            })
            return entries

        if mode == "unit_lanes":
            groups = self.canvas._unit_groups()  # noqa: SLF001
            for g_idx, (unit, g_keys) in enumerate(groups):
                if not g_keys:
                    continue
                lo, hi = self.canvas.effective_y_range(g_keys[0])
                locked = any(self.canvas.y_override(k) is not None for k in g_keys)
                lbl = f"[{unit}]" if unit else i18n.tr("无单位")
                if len(g_keys) == 1:
                    meta = self.canvas._signal_meta.get(g_keys[0]) or {}  # noqa: SLF001
                    sname = str(meta.get("signal") or g_keys[0])
                    lbl = f"{sname} [{unit}]" if unit else sname
                entries.append({
                    "id": f"unit:{g_idx}:{unit}",
                    "label": lbl,
                    "keys": list(g_keys),
                    "lo": float(lo),
                    "hi": float(hi),
                    "locked": locked,
                    "color": self.canvas.style(g_keys[0]).color,
                })
            return entries

        if mode == "multi_axis":
            axes, _mapping = self.canvas._multi_axes()  # noqa: SLF001
            for a_idx, ax in enumerate(axes):
                a_keys = list(ax.get("keys") or [])
                if not a_keys:
                    continue
                lo, hi = self.canvas.effective_y_range(a_keys[0])
                locked = any(self.canvas.y_override(k) is not None for k in a_keys)
                lbl = str(ax.get("label") or "")
                if not lbl:
                    meta = self.canvas._signal_meta.get(a_keys[0]) or {}  # noqa: SLF001
                    lbl = str(meta.get("signal") or a_keys[0])
                aid = f"key:{a_keys[0]}" if len(a_keys) == 1 else f"grp:{a_idx}:{a_keys[0]}"
                entries.append({
                    "id": aid,
                    "label": lbl,
                    "keys": a_keys,
                    "lo": float(lo),
                    "hi": float(hi),
                    "locked": locked,
                    "color": self.canvas.style(a_keys[0]).color,
                })
            return entries

        # lanes 模式：每条可见信号一条独立 Y 轴
        for k in vis_keys:
            meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
            sname = str(meta.get("signal") or k)
            unit = self.canvas.effective_unit(k)
            lbl = f"{sname} [{unit}]" if unit else sname
            lo, hi = self.canvas.effective_y_range(k)
            entries.append({
                "id": f"key:{k}",
                "label": lbl,
                "keys": [k],
                "lo": float(lo),
                "hi": float(hi),
                "locked": self.canvas.y_override(k) is not None,
                "color": self.canvas.style(k).color,
            })
        return entries

    def _axis_id_for_keys(self, target_keys: list[str], entries: list[dict] | None = None) -> str:
        axes = entries if entries is not None else self._collect_y_axes_info()
        if not axes:
            return ""
        t_set = {str(k) for k in target_keys if k}
        for a in axes:
            if t_set and set(a.get("keys") or []) == t_set:
                return str(a["id"])
        for a in axes:
            if t_set & set(a.get("keys") or []):
                return str(a["id"])
        return str(axes[0]["id"])

    def _sync_y_axes_panel(self, *, selected_axis_id: str | None = None) -> list[dict]:
        entries = self._collect_y_axes_info()
        self._y_axes_cache = entries
        self.axis_view_panel.set_y_axes(entries, selected_axis_id=selected_axis_id)
        return entries

    def _focus_y_range_in_axis_panel(
        self,
        axis_id: str,
        *,
        expand_panel: bool = True,
        focus_input: bool = True,
    ) -> None:
        """展开「坐标轴与视图」并跳到指定 Y 轴的范围编辑框。"""
        entries = self._sync_y_axes_panel(selected_axis_id=axis_id)
        if not entries:
            return
        if expand_panel:
            if self.view_popover.isVisible():
                self.view_popover.raise_()
                self.view_popover.activateWindow()
            else:
                if not self.is_legend_visible():
                    self.set_legend_visible(True)
                self.axis_view_panel.set_collapsed(False, emit=False)
                self._sync_right_pane_layout()
        elif self.is_legend_visible() and self.axis_view_panel.is_collapsed():
            self.axis_view_panel.set_collapsed(False, emit=False)
            self._sync_right_pane_layout()
        self.axis_view_panel.select_y_axis(axis_id, focus_input=focus_input)
        self._sync_drawer_buttons()

    def _open_y_range_for_key(self, key: str) -> None:
        entries = self._sync_y_axes_panel()
        aid = self._axis_id_for_keys([key], entries)
        if aid:
            self._focus_y_range_in_axis_panel(aid, expand_panel=True, focus_input=True)

    def _on_canvas_y_axis_clicked(self, y_hit) -> None:
        if not y_hit:
            return
        _axis_label, y_keys, _rng, _locked = y_hit
        entries = self._sync_y_axes_panel()
        aid = self._axis_id_for_keys(list(y_keys or []), entries)
        if aid:
            self._focus_y_range_in_axis_panel(aid, expand_panel=False, focus_input=False)

    def _on_xy_y_axis_clicked(self) -> None:
        self._sync_y_axes_panel(selected_axis_id="__xy_y__")
        self._focus_y_range_in_axis_panel("__xy_y__", expand_panel=False, focus_input=False)

    def _on_axis_y_selected(self, axis_id: str) -> None:
        entries = getattr(self, "_y_axes_cache", None) or self._collect_y_axes_info()
        entry = next((a for a in entries if a["id"] == axis_id), None)
        if entry and entry.get("keys"):
            self.canvas.set_selected_key(entry["keys"][0])

    def _on_axis_y_range_applied(self, axis_id: str, lo, hi) -> None:
        entries = getattr(self, "_y_axes_cache", None) or self._collect_y_axes_info()
        entry = next((a for a in entries if a["id"] == axis_id), None)
        if entry is None:
            return
        if axis_id == "__xy_y__":
            if lo is None or hi is None:
                self.xy_canvas.set_y_override(None, None)
            else:
                self.xy_canvas.set_y_override(float(lo), float(hi))
            self._sync_y_axes_panel(selected_axis_id="__xy_y__")
            return
        y_keys = list(entry.get("keys") or [])
        if not y_keys:
            return
        if lo is None or hi is None:
            self.canvas.set_y_override_keys(y_keys, None, None)
        else:
            self.canvas.set_y_override_keys(y_keys, float(lo), float(hi))
        self._sync_style_drawer()
        self._sync_y_axes_panel(selected_axis_id=axis_id)
        self._emit_settings()
        for popup in list(self._lane_popups):
            if hasattr(popup, "refresh_shared_data"):
                popup.refresh_shared_data()

    def _xy_candidate_items(self) -> list[dict]:
        """X-Y 轴可选信号列表：覆盖当前标签页全部已载入信号（含计算信号，不受 T-Y 隐藏状态限制）。"""
        items: list[dict] = []
        for key in self.canvas.keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
            })
        return items

    def _resolve_xy_selection(self) -> tuple[str | None, list[str]]:
        """解析合法的 (x_key, y_keys)：默认 1 对 1 干净展示，绝不把所有信号一股脑全画上去。"""
        all_keys = list(self.canvas.keys())
        if not all_keys:
            self._xy_x_key = None
            self._xy_y_keys = []
            return None, []
        if self._xy_x_key not in all_keys:
            vis = self.canvas.visible_keys()
            self._xy_x_key = vis[0] if (vis and vis[0] in all_keys) else all_keys[0]
        x_key = self._xy_x_key
        valid_y = [k for k in self._xy_y_keys if k in all_keys and k != x_key]
        if not valid_y:
            others = [k for k in all_keys if k != x_key]
            if others:
                vis_others = [k for k in self.canvas.visible_keys() if k in others]
                valid_y = [vis_others[0] if vis_others else others[0]]
        self._xy_y_keys = list(dict.fromkeys(valid_y))
        return x_key, list(self._xy_y_keys)

    def _sync_xy_controls(self) -> None:
        """同步顶置 X-Y 轴选择条与右侧「坐标轴与视图」面板中的 X/Y 选项、对齐与样式。"""
        in_xy = self._x_mode == "xy"
        self._xy_bar.setVisible(in_xy and self.has_data())
        self.axis_view_panel.set_state(
            x_mode=self._x_mode, xy_align=self._xy_align, xy_style=self._xy_style,
        )
        if not in_xy:
            # T-Y 模式下 X-Y 选择条与右侧 X-Y 区域均隐藏，延迟到真正切入 X-Y 时再重建下拉项，切页零开销
            self._sync_mode_buttons()
            return
        items = self._xy_candidate_items()
        x_key, y_keys = self._resolve_xy_selection()
        primary_y = y_keys[0] if y_keys else None
        extra_y = y_keys[1:] if len(y_keys) > 1 else []

        self.axis_view_panel.set_x_signal_options(
            items, selected_x_key=x_key, selected_y_key=primary_y,
        )
        self._xy_bar_guard = True
        try:
            self.combo_xy_bar_x.clear()
            self.combo_xy_bar_y.clear()
            if not items:
                self.combo_xy_bar_x.addItem("暂无信号", "")
                self.combo_xy_bar_y.addItem("暂无信号", "")
                self.combo_xy_bar_x.setEnabled(False)
                self.combo_xy_bar_y.setEnabled(False)
                self.btn_xy_bar_swap.setEnabled(False)
                self.btn_xy_bar_extra_y.setEnabled(False)
                self.btn_xy_bar_plot.setEnabled(False)
            else:
                self.combo_xy_bar_x.setEnabled(True)
                has_two = len(items) >= 2
                self.combo_xy_bar_y.setEnabled(has_two)
                self.btn_xy_bar_swap.setEnabled(has_two)
                self.btn_xy_bar_extra_y.setEnabled(len(items) >= 3)
                self.btn_xy_bar_plot.setEnabled(has_two)
                if not has_two:
                    self.combo_xy_bar_y.addItem("请再添加 1 个信号", "")
                x_idx = 0
                y_idx = -1
                for idx, it in enumerate(items):
                    k = it["key"]
                    lbl = f"{it['name']} [{it['unit']}]" if it["unit"] else it["name"]
                    ico = _color_dot_icon(it["color"], 10)
                    self.combo_xy_bar_x.addItem(ico, lbl, k)
                    if x_key and k == x_key:
                        x_idx = idx
                    if has_two:
                        self.combo_xy_bar_y.addItem(ico, lbl, k)
                        if primary_y and k == primary_y:
                            y_idx = idx
                self.combo_xy_bar_x.setCurrentIndex(x_idx)
                if has_two:
                    if y_idx < 0:
                        y_idx = 1 if x_idx == 0 else 0
                    self.combo_xy_bar_y.setCurrentIndex(y_idx)

            # 叠加 Y 菜单
            self._xy_extra_menu.clear()
            extra_set = set(extra_y)
            candidates_for_extra = [it for it in items if it["key"] not in (x_key, primary_y)]
            if not candidates_for_extra:
                act_none = self._xy_extra_menu.addAction("无其他可叠加信号")
                act_none.setEnabled(False)
            else:
                for it in candidates_for_extra:
                    k = it["key"]
                    lbl = f"{it['name']} [{it['unit']}]" if it["unit"] else it["name"]
                    act = self._xy_extra_menu.addAction(_color_dot_icon(it["color"], 10), lbl)
                    act.setCheckable(True)
                    act.setChecked(k in extra_set)
                    act.toggled.connect(
                        lambda checked, key=k: self.toggle_xy_extra_y(key, bool(checked))
                    )
                if extra_y:
                    self._xy_extra_menu.addSeparator()
                    act_clear = self._xy_extra_menu.addAction("仅保留主 Y 信号")
                    act_clear.triggered.connect(self.clear_xy_extra_y)
            self.btn_xy_bar_extra_y.setText(
                f"叠加 +{len(extra_y)} ▾" if extra_y else "+ 叠加 Y ▾"
            )

            for idx in range(self.combo_xy_bar_style.count()):
                if self.combo_xy_bar_style.itemData(idx) == self._xy_style:
                    self.combo_xy_bar_style.setCurrentIndex(idx)
                    break
            for idx in range(self.combo_xy_bar_align.count()):
                if self.combo_xy_bar_align.itemData(idx) == self._xy_align:
                    self.combo_xy_bar_align.setCurrentIndex(idx)
                    break
            if self._xy_dirty and self._xy_has_plotted:
                self.btn_xy_bar_plot.setText("绘制 ●")
                self.axis_view_panel.btn_xy_plot.setText("重新绘制 X-Y 图 ●")
            else:
                self.btn_xy_bar_plot.setText("绘制")
                self.axis_view_panel.btn_xy_plot.setText("绘制 X-Y 图")
        finally:
            self._xy_bar_guard = False
        self._sync_mode_buttons()

    def _series_picker_items(self) -> list[dict]:
        items: list[dict] = []
        for key in self.canvas.visible_keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            style = self.canvas.style(key)
            items.append({
                "key": key,
                "name": str(meta.get("signal") or key),
                "unit": self.canvas.effective_unit(key),
                "color": style.color,
            })
        return items

    def _sync_ref_lines_panel(self) -> None:
        rows: list[dict] = []
        for ln in self.canvas.reference_lines():
            meta = self.canvas._signal_meta.get(ln.target_key) or {}  # noqa: SLF001
            t_lbl = str(meta.get("signal") or ln.target_key) if ln.target_key else "全局"
            unit = self.canvas.effective_unit(ln.target_key) if ln.target_key else ""
            rows.append({
                "id": ln.id,
                "target_key": ln.target_key,
                "target_label": t_lbl,
                "value": ln.value,
                "unit": unit,
                "label": ln.label,
                "color": ln.color,
                "pen_style": ln.pen_style,
                "width": ln.width,
                "visible": ln.visible,
                "axis": ln.axis,
            })
        self.axis_view_panel.set_reference_lines(rows)
        if hasattr(self, "btn_ref_lines"):
            n_ref = len(rows)
            pal = theme_tokens.current()
            self.btn_ref_lines.setText(i18n.tr("参考线"))
            self.btn_ref_lines.setProperty("hasRefLines", "true" if n_ref > 0 else "false")
            self.btn_ref_lines.setIcon(
                ui_icons.icon("ref-line", size=14, color=pal.accent_soft_text if n_ref > 0 else None)
            )
            self.btn_ref_lines.setToolTip(
                f"{i18n.tr('水平参考线管理')} ({n_ref})" if n_ref > 0 else i18n.tr("水平参考线管理")
            )
            self.btn_ref_lines.style().unpolish(self.btn_ref_lines)
            self.btn_ref_lines.style().polish(self.btn_ref_lines)
            self._position_floating_overlays()
        if self._x_mode == "xy":
            self.xy_canvas.set_reference_lines(self.canvas.reference_lines())

    def add_reference_line(self, line: ReferenceLine) -> None:
        self.canvas.add_reference_line(line)
        self._sync_ref_lines_panel()
        self._emit_settings()

    def _on_add_ref_line_requested(self, *, default_target: str | None = None,
                                   default_value: float | None = None) -> None:
        items = self._series_picker_items()
        if not items:
            return
        dlg = ReferenceLineDialog(
            items,
            default_target=default_target or self.canvas.selected_key() or items[0]["key"],
            default_value=default_value,
            allow_x_axis=(getattr(self, "_x_mode", "time") == "xy"),
            parent=self,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.add_reference_line(dlg.result_line())
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    def _on_ref_line_toggled(self, line_id: str, visible: bool) -> None:
        self.canvas.set_reference_line_visible(line_id, visible)
        self._emit_settings()

    def _on_edit_ref_line_requested(self, line_id: str) -> None:
        existing = next((ln for ln in self.canvas.reference_lines() if ln.id == line_id), None)
        if existing is None:
            return
        items = self._series_picker_items()
        dlg = ReferenceLineDialog(
            items,
            existing=existing,
            allow_x_axis=(getattr(self, "_x_mode", "time") == "xy"),
            parent=self,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.canvas.update_reference_line(dlg.result_line())
                self._sync_ref_lines_panel()
                self._emit_settings()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    def _on_delete_ref_line_requested(self, line_id: str) -> None:
        existing = next((ln for ln in self.canvas.reference_lines() if ln.id == line_id), None)
        if self.canvas.remove_reference_line(line_id):
            self._sync_ref_lines_panel()
            self._emit_settings()
            if existing is not None:
                self.ref_line_deleted.emit(existing)

    def set_signal_display_override(
        self,
        key: str,
        *,
        unit_override: object = ...,
        decimals_override: object = ...,
    ) -> None:
        """按信号覆盖显示单位与小数位数，并刷新画布、图例、参考线与 X-Y 视图。"""
        self.canvas.set_signal_display_override(
            key,
            unit_override=unit_override,
            decimals_override=decimals_override,
        )
        self._sync_style_drawer()
        self._update_inline_notice()
        if self._x_mode == "xy" and self.has_data():
            self._refresh_xy_view(reset_view=False)
        self._emit_plot_state()
        self._emit_settings()
        self._refresh_lane_popup_metadata()

    def _on_display_settings_requested(self, key: str) -> None:
        if not key:
            return
        meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
        li = self.selected_panel._items_by_key.get(key)  # noqa: SLF001
        sig_name = str(meta.get("signal") or (li.data(_SEL_NAME_ROLE) if li is not None else "") or key)
        orig_unit = self.canvas.original_unit(key)
        if not orig_unit and li is not None and key not in self.canvas._unit_overrides:  # noqa: SLF001
            orig_unit = str(li.data(_SEL_UNIT_ROLE) or "").strip()
        cur_unit_ov = self.canvas._unit_overrides.get(key)  # noqa: SLF001
        cur_dec = self.canvas.effective_decimals(key)
        dlg = SignalDisplayDialog(
            signal_name=sig_name,
            original_unit=orig_unit,
            current_unit_override=cur_unit_ov,
            current_decimals=cur_dec,
            parent=self,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                unit_ov, dec_ov = dlg.result_overrides()
                self.set_signal_display_override(
                    key, unit_override=unit_ov, decimals_override=dec_ov
                )
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    # ------------------------------------------------- Common Axis 分组共轴 ----
    def group_map_for_legend(self) -> dict[str, tuple[str, str]]:
        return self.canvas.group_map_for_legend()

    def create_axis_group(self, name: str, keys: list[str]) -> str | None:
        created = self.canvas.create_axis_group(name, keys)
        if created:
            self._sync_style_drawer()
            self._update_inline_notice()
            self._emit_plot_state()
            self._emit_settings()
        return created

    def remove_from_axis_groups(self, keys: list[str]) -> bool:
        if self.canvas.remove_from_axis_groups(keys):
            self._sync_style_drawer()
            self._update_inline_notice()
            self._emit_plot_state()
            self._emit_settings()
            return True
        return False

    def rename_axis_group(self, old_name: str, new_name: str) -> bool:
        if self.canvas.rename_axis_group(old_name, new_name):
            self._emit_plot_state()
            self._emit_settings()
            return True
        return False

    def _on_group_create_requested(self, keys: list[str]) -> None:
        uniq = list(dict.fromkeys(str(k) for k in (keys or []) if k))
        if len(uniq) < 2:
            return
        default_name = f"组{len(self.canvas.axis_groups()) + 1}"
        name, ok = QInputDialog.getText(
            self, "合并为共轴组 (Common Axis)",
            f"为选中的 {len(uniq)} 条信号输入共轴组名称：",
            text=default_name,
        )
        if ok and name.strip():
            self.create_axis_group(name.strip(), uniq)

    def _on_group_ungroup_requested(self, keys: list[str]) -> None:
        self.remove_from_axis_groups(keys)

    def _on_group_rename_requested(self, old_name: str) -> None:
        new_name, ok = QInputDialog.getText(
            self, "重命名共轴组", "输入新的共轴组名称：", text=old_name
        )
        if ok and new_name.strip():
            self.rename_axis_group(old_name, new_name.strip())

    def _on_canvas_series_clicked(self, key: str) -> None:
        self.style_drawer.select_series(key)
        self.curve_popover.style_panel.select_series(key)
        if hasattr(self, "signal_chip_strip"):
            self.signal_chip_strip.set_selected_key(key)
        if hasattr(self, "selected_panel") and key in self.selected_panel._items_by_key:  # noqa: SLF001
            li = self.selected_panel._items_by_key[key]  # noqa: SLF001
            self.selected_panel.list.setCurrentItem(li)

    def set_annotation_menu_hook(self, hook) -> None:
        """主窗口注入：在画布右键菜单中插入事件标注管理/编辑/删除入口。"""
        self._annotation_menu_hook = hook

    def _on_canvas_context_menu(self, global_pos: QPoint) -> None:
        """画布右键单击快捷菜单（右键拖拽 >=4px 仍执行框选放大，互不冲突）。"""
        if not self.has_data():
            return
        menu = QMenu(self)
        y_axis_hit = (
            None
            if self._x_mode == "xy"
            else plot_y_range.hit_y_axis(self.canvas, self.canvas._last_context_pos)  # noqa: SLF001
        )
        xy_y_hit = (
            plot_y_range.hit_xy_y_axis(self.xy_canvas, self.xy_canvas._last_context_pos)  # noqa: SLF001
            if self._x_mode == "xy"
            else None
        )
        act_set_yrange = None
        act_auto_yrange = None
        if y_axis_hit is not None or xy_y_hit is not None:
            is_locked = y_axis_hit[3] if y_axis_hit is not None else xy_y_hit[2]
            act_set_yrange = menu.addAction(ui_icons.icon("fit-y", size=13), i18n.tr("设置 Y 轴范围…"))
            act_auto_yrange = menu.addAction(ui_icons.icon("undo", size=13), i18n.tr("恢复自动范围"))
            act_auto_yrange.setEnabled(bool(is_locked))
            menu.addSeparator()
        act_fit_all = menu.addAction(ui_icons.icon("fit-all", size=13), "全量复位 (R)")
        act_fit_x = menu.addAction(ui_icons.icon("fit-x", size=13), "适配时间轴 (X)")
        act_fit_y = menu.addAction(ui_icons.icon("fit-y", size=13), "适配当前窗口 Y 轴")
        act_equal_lanes = None
        if self._x_mode == "time" and self.canvas.mode in ("lanes", "unit_lanes"):
            act_equal_lanes = menu.addAction(ui_icons.icon("sliders-h", size=13), i18n.tr("恢复等高"))
            act_equal_lanes.setEnabled(self.canvas.has_custom_lane_heights())
        menu.addSeparator()
        act_undo = menu.addAction(ui_icons.icon("undo", size=13), "撤销缩放 (Ctrl+Z)")
        act_redo = menu.addAction(ui_icons.icon("redo", size=13), "重做缩放 (Ctrl+Y)")
        menu.addSeparator()
        single_on = bool(self.canvas._single_cursor_enabled)  # noqa: SLF001
        act_single = menu.addAction(
            ui_icons.icon("cursor-line", size=13),
            "关闭单游尺 C" if single_on else "开启单游尺 C",
        )
        ab_on = bool(self.canvas._ab_enabled)  # noqa: SLF001
        act_ab = menu.addAction(
            ui_icons.icon("ruler", size=13),
            "关闭 A/B 游标" if ab_on else "开启 A/B 游标测量",
        )
        act_style = menu.addAction(ui_icons.icon("sliders-h", size=14), "展开坐标轴与视图设置")
        if self._x_mode == "xy":
            xy_keys = [str(s.get("key") or "") for s in self.xy_canvas.series_data()]
            if self._xy_x_key:
                xy_keys.append(self._xy_x_key)
            color_targets = plot_color_actions.color_targets_for_keys(self.canvas, xy_keys)
            preferred_color_key = plot_color_actions.nearest_xy_series_key(
                self.xy_canvas, self.xy_canvas._last_context_pos  # noqa: SLF001
            )
        else:
            color_targets = plot_color_actions.color_targets_for_keys(self.canvas, self.canvas.visible_keys())
            if self.canvas.mode in ("lanes", "unit_lanes"):
                preferred_color_key = self.canvas._hit_lane_key(self.canvas._last_context_pos) if self.canvas._last_context_pos is not None else None  # noqa: SLF001
            else:
                preferred_color_key = plot_color_actions.nearest_overlay_key(
                    self.canvas, self.canvas._last_context_pos  # noqa: SLF001
                )
        color_actions = plot_color_actions.populate_color_menu(
            menu, targets=color_targets, preferred_key=preferred_color_key
        )
        # 计算信号编辑/删除公式入口（画布曲线 / 坐标轴右键均直达）
        comp_candidates: list[str] = []
        if y_axis_hit is not None:
            comp_candidates.extend(k for k in y_axis_hit[1] if plot_signal_menu.is_computed_key(k))
        if preferred_color_key and plot_signal_menu.is_computed_key(preferred_color_key):
            comp_candidates.insert(0, preferred_color_key)
        for k in (
            [str(s.get("key") or "") for s in self.xy_canvas.series_data()] + ([self._xy_x_key] if self._xy_x_key else [])
            if self._x_mode == "xy"
            else self.canvas.visible_keys()
        ):
            if plot_signal_menu.is_computed_key(k) and k not in comp_candidates:
                comp_candidates.append(k)
        comp_edit_actions: dict = {}
        comp_del_actions: dict = {}
        if comp_candidates:
            comp_pairs = [
                (k, str((self.canvas._signal_meta.get(k) or {}).get("signal") or k))  # noqa: SLF001
                for k in comp_candidates
            ]
            pref_comp = (
                comp_candidates[0]
                if (
                    (preferred_color_key and plot_signal_menu.is_computed_key(preferred_color_key))
                    or (y_axis_hit is not None and any(plot_signal_menu.is_computed_key(k) for k in y_axis_hit[1]))
                )
                else None
            )
            targets = (
                [pair for pair in comp_pairs if pair[0] == pref_comp]
                if pref_comp
                else comp_pairs
            )
            comp_edit_actions, comp_del_actions = plot_signal_menu.populate_computed_formula_actions(
                menu, computed_targets=targets
            )
        hit_key, hit_y = self.canvas.hit_y_at(self.canvas._last_context_pos)  # noqa: SLF001
        ref_label = (
            f"在此添加平行参考线 (Y={_fmt_num(hit_y, 5)})…"
            if (hit_key and hit_y is not None and math.isfinite(hit_y))
            else "添加平行参考线…"
        )
        act_add_ref = menu.addAction(ui_icons.icon("ruler", size=14), ref_label)
        annotation_actions: dict = {}
        hook = getattr(self, "_annotation_menu_hook", None)
        if callable(hook):
            try:
                annotation_actions = hook(menu, self.canvas._last_context_pos) or {}  # noqa: SLF001
            except Exception:  # noqa: BLE001 - 标注入口失败不应影响右键菜单
                annotation_actions = {}
            if annotation_actions:
                menu.addSeparator()
        menu.addSeparator()
        act_copy_img = menu.addAction(ui_icons.icon("image", size=14), i18n.tr("复制截图") + " (Ctrl+Shift+C)")
        act_png = menu.addAction(ui_icons.icon("image", size=14), "保存波形截图 (PNG)…")
        act_csv = menu.addAction(ui_icons.icon("table", size=14), "导出当前时间窗口 (CSV)…")
        chosen = menu.exec(global_pos)
        if chosen is not None and chosen is act_set_yrange:
            if y_axis_hit is not None:
                entries = self._sync_y_axes_panel()
                aid = self._axis_id_for_keys(list(y_axis_hit[1] or []), entries)
                if aid:
                    self._focus_y_range_in_axis_panel(aid, expand_panel=True, focus_input=True)
            elif xy_y_hit is not None:
                self._focus_y_range_in_axis_panel("__xy_y__", expand_panel=True, focus_input=True)
        elif chosen is not None and chosen is act_auto_yrange:
            if y_axis_hit is not None:
                self.canvas.set_y_override_keys(y_axis_hit[1], None, None)
                self._sync_style_drawer()
                self._emit_settings()
            elif xy_y_hit is not None:
                self.xy_canvas.set_y_override(None, None)
                self._sync_y_axes_panel(selected_axis_id="__xy_y__")
        elif chosen in comp_edit_actions:
            self.computed_edit_requested.emit(comp_edit_actions[chosen])
        elif chosen in comp_del_actions:
            self.computed_delete_requested.emit(comp_del_actions[chosen])
        elif chosen in color_actions:
            self._on_lane_color_requested(color_actions[chosen])
        elif chosen in annotation_actions:
            callback = annotation_actions[chosen]
            if callable(callback):
                callback()
        elif chosen is act_fit_all:
            self.canvas.fit_all()
        elif chosen is act_fit_x:
            self.canvas.fit_x()
        elif chosen is act_fit_y:
            self.canvas.fit_y()
        elif chosen is not None and chosen is act_equal_lanes:
            self._on_reset_lane_heights()
        elif chosen is act_undo:
            self.canvas.undo_view()
        elif chosen is act_redo:
            self.canvas.redo_view()
        elif chosen is act_single:
            self.btn_single_cursor.setChecked(not single_on)
        elif chosen is act_ab:
            self.btn_ab.setChecked(not ab_on)
        elif chosen is act_style:
            self.btn_style.setChecked(True)
        elif chosen is act_add_ref:
            self._on_add_ref_line_requested(default_target=hit_key, default_value=hit_y)
        elif chosen is act_copy_img:
            self.copy_waveform_screenshot()
        elif chosen is act_png:
            self.export_view_png()
        elif chosen is act_csv:
            self.export_window_csv()

    def _on_fit_all_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_all()
        else:
            self.canvas.fit_all()

    def _on_fit_x_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_x()
        else:
            self.canvas.fit_x()

    def _on_fit_y_clicked(self) -> None:
        if self._x_mode == "xy":
            self.xy_canvas.fit_y()
        else:
            self.canvas.fit_y()

    # ------------------------------------------------- X-Y 自定义信号轴模式 ----
    def x_mode(self) -> str:
        return self._x_mode

    def set_x_mode(self, mode: str) -> None:
        target = "xy" if str(mode) == "xy" else "time"
        if target != self._x_mode:
            self.canvas.reset_pointer_readout()
            self.xy_canvas.reset_readout_hover()
        if target == "time":
            self._set_xy_readout_keys([])
        self._x_mode = target
        self.axis_view_panel.set_state(x_mode=target)
        self._sync_mode_buttons()
        if self.has_data():
            if target == "xy":
                self._resolve_xy_selection()
                self._stage_stack.setCurrentWidget(self.xy_canvas)
                self._sync_xy_controls()
                # 不在切入 X-Y 时自动触发重算；等待用户确认 X/Y 后点击「绘制」
                if not self._xy_has_plotted:
                    msg = (
                        "当前仅加载了 1 个信号 · 请至少勾选 2 个信号，再分别选择 X 轴与 Y 轴信号"
                        if len(self.canvas.keys()) < 2
                        else "请在上方选择 X 轴与 Y 轴信号，然后点击「绘制」生成 X-Y 图"
                    )
                    self.xy_canvas.set_xy_data(
                        x_label="", x_unit="", series=[],
                        draw_style=self._xy_style, align_mode=self._xy_align,
                        ref_lines=self.canvas.reference_lines(), reset_view=True,
                        empty_message=msg,
                    )
            else:
                self._xy_bar.setVisible(False)
                self._stage_stack.setCurrentWidget(self.scroll)
                self.canvas.update()
        else:
            self._xy_bar.setVisible(False)
        self._sync_signal_chips()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._position_floating_overlays()

    def plot_xy_now(self) -> None:
        """显式触发 X-Y 关系图计算与绘制（由「绘制」按钮调用）。"""
        if not self.has_data():
            return
        if self._x_mode != "xy":
            self.set_x_mode("xy")
        self._xy_dirty = False
        self._xy_has_plotted = True
        self._refresh_xy_view(reset_view=True)
        self._sync_xy_controls()

    def set_xy_signal(self, x_key: str) -> None:
        """设置 X-Y 模式的 X 轴信号；仅更新选项并标记待绘制，不自动重算。"""
        key = str(x_key or "").strip()
        if not key:
            return
        prev_x = self._xy_x_key
        if self._xy_y_keys and self._xy_y_keys[0] == key and prev_x and prev_x != key:
            self._xy_y_keys[0] = prev_x
        else:
            self._xy_y_keys = [k for k in self._xy_y_keys if k != key]
        self._xy_x_key = key
        self._xy_dirty = True
        self._sync_xy_controls()

    def set_xy_y_signal(self, y_key: str) -> None:
        """直接设置 X-Y 模式的主 Y 轴信号；仅更新选项并标记待绘制，不自动重算。"""
        key = str(y_key or "").strip()
        if not key:
            return
        prev_primary_y = self._xy_y_keys[0] if self._xy_y_keys else None
        extras = [k for k in self._xy_y_keys[1:] if k != key]
        if self._xy_x_key == key and prev_primary_y and prev_primary_y != key:
            self._xy_x_key = prev_primary_y
            extras = [k for k in extras if k != prev_primary_y]
        self._xy_y_keys = [key, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def toggle_xy_extra_y(self, y_key: str, enabled: bool) -> None:
        """在当前主 Y 基础上叠加/移除额外 Y 轴信号（等待点击「绘制」更新）。"""
        key = str(y_key or "").strip()
        if not key or key == self._xy_x_key:
            return
        if not self._xy_y_keys:
            if enabled:
                self._xy_y_keys = [key]
        else:
            primary = self._xy_y_keys[0]
            extras = [k for k in self._xy_y_keys[1:] if k != key]
            if enabled and key != primary:
                extras.append(key)
            self._xy_y_keys = [primary, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def clear_xy_extra_y(self) -> None:
        if len(self._xy_y_keys) > 1:
            self._xy_y_keys = [self._xy_y_keys[0]]
            self._xy_dirty = True
            self._sync_xy_controls()

    def swap_xy_signals(self) -> None:
        """一键互换 X 轴与主 Y 轴信号（等待点击「绘制」更新）。"""
        x_key, y_keys = self._resolve_xy_selection()
        if not x_key or not y_keys:
            return
        primary_y = y_keys[0]
        extras = [k for k in y_keys[1:] if k != x_key]
        self._xy_x_key = primary_y
        self._xy_y_keys = [x_key, *extras]
        self._xy_dirty = True
        self._sync_xy_controls()

    def _on_xy_bar_x_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_x.itemData(index) or "")
        if val:
            self.set_xy_signal(val)

    def _on_xy_bar_y_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_y.itemData(index) or "")
        if val:
            self.set_xy_y_signal(val)

    def _on_xy_bar_style_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_style.itemData(index) or "scatter")
        self.set_xy_style(val)

    def _on_xy_bar_align_changed(self, index: int) -> None:
        if self._xy_bar_guard:
            return
        val = str(self.combo_xy_bar_align.itemData(index) or "zoh")
        self.set_xy_align(val)

    def _on_set_xy_x_from_menu(self, key: str) -> None:
        self.set_xy_signal(key)
        self.set_x_mode("xy")

    def _on_set_xy_y_from_menu(self, key: str) -> None:
        self.set_xy_y_signal(key)
        self.set_x_mode("xy")

    def set_xy_align(self, align_mode: str) -> None:
        self._xy_align = "linear" if str(align_mode) == "linear" else "zoh"
        self._xy_dirty = True
        self._sync_xy_controls()

    def set_xy_style(self, style: str) -> None:
        self._xy_style = "line" if str(style) == "line" else "scatter"
        self.xy_canvas.set_draw_style(self._xy_style)
        self._sync_xy_controls()

    def _set_xy_readout_keys(self, keys: list[str]) -> None:
        visible = set(self.canvas.visible_keys())
        previous = set(self.canvas.readout_keys()) - visible
        self.canvas.set_readout_extras(keys)
        required = [key for key in self.canvas.readout_keys() if key not in visible]
        self._activate_keys(required)
        self._deactivate_keys([key for key in previous if key not in required])

    def _refresh_xy_view(self, *, reset_view: bool = False) -> None:
        """从 Rust 帧缓存（或静态数据）读取对齐后的 X-Y 数据并更新 XyPlotCanvas。"""
        if not self.has_data():
            return
        x_key, y_keys = self._resolve_xy_selection()
        if not x_key or not y_keys:
            self._set_xy_readout_keys([])
            self.canvas.reset_pointer_readout()
            msg = (
                "当前仅加载了 1 个信号 · 请至少勾选 2 个信号，再分别选择 X 轴与 Y 轴信号"
                if len(self.canvas.keys()) == 1
                else "请在上方分别选择 X 轴信号与 Y 轴信号"
            )
            self.xy_canvas.set_xy_data(
                x_label="", x_unit="", series=[],
                draw_style=self._xy_style, align_mode=self._xy_align,
                ref_lines=self.canvas.reference_lines(), reset_view=reset_view,
                empty_message=msg,
            )
            return
        self._set_xy_readout_keys([x_key, *y_keys])
        self.canvas.reset_pointer_readout()
        x_meta = self.canvas._signal_meta.get(x_key) or {}  # noqa: SLF001
        x_label = str(x_meta.get("signal") or x_key)
        x_unit = self.canvas.effective_unit(x_key)

        t0, t1 = self.canvas._display_range()  # noqa: SLF001 - shared time window
        time_offset = self.canvas.display_time_offset()
        raw_series: list[dict] = []
        if self._session is not None and hasattr(self._session, "xy_series"):
            try:
                gw = max(300, int(self.xy_canvas.width() or 800))
                gh = max(240, int(self.xy_canvas.height() or 500))
                resp = self._session.xy_series(
                    x_key, y_keys, t0, t1, self._xy_align, 8000, gw, gh,
                )
                for item in (resp.get("series") or []):
                    yk = str(item.get("key") or "")
                    ym = self.canvas._signal_meta.get(yk) or {}  # noqa: SLF001
                    st = self.canvas.style(yk)
                    raw_series.append({
                        "key": yk,
                        "name": str(ym.get("signal") or yk),
                        "unit": self.canvas.effective_unit(yk),
                        "color": st.color,
                        "width": float(st.line_width),
                        "x": list(item.get("x") or []),
                        "y": list(item.get("y") or []),
                        "t": [float(t) - time_offset for t in (item.get("t") or [])],
                        "raw_count": int(item.get("raw_count") or len(item.get("x") or [])),
                    })
            except Exception as exc:  # noqa: BLE001
                self._inline_notice.setText(f"X-Y 取数失败：{exc}")
                self._inline_notice.setVisible(True)
        else:
            # 降级静态数据：使用当前画布缓存的 mean 序列按相同时间索引配对
            xc = self.canvas.cache_for(x_key)
            if xc is not None and xc.times:
                for yk in y_keys:
                    yc = self.canvas.cache_for(yk)
                    if yc is None or not yc.times:
                        continue
                    xs_out: list[float] = []
                    ys_out: list[float] = []
                    ts_out: list[float] = []
                    n = min(len(xc.means), len(yc.means), len(xc.times))
                    for i in range(n):
                        xv, yv = xc.means[i], yc.means[i]
                        if _finite(xv) and _finite(yv):
                            xs_out.append(float(xv))
                            ys_out.append(float(yv))
                            ts_out.append(float(xc.times[i]))
                    ym = self.canvas._signal_meta.get(yk) or {}  # noqa: SLF001
                    st = self.canvas.style(yk)
                    raw_series.append({
                        "key": yk,
                        "name": str(ym.get("signal") or yk),
                        "unit": self.canvas.effective_unit(yk),
                        "color": st.color,
                        "width": float(st.line_width),
                        "x": xs_out,
                        "y": ys_out,
                        "t": ts_out,
                        "raw_count": len(xs_out),
                    })

        self.xy_canvas.set_xy_data(
            x_label=x_label,
            x_unit=x_unit,
            series=raw_series,
            draw_style=self._xy_style,
            align_mode=self._xy_align,
            ref_lines=self.canvas.reference_lines(),
            reset_view=reset_view,
        )

    def _on_selected_panel_color_changed(self, key: str, color: str) -> None:
        if self.has_data():
            self._on_style_color_changed(key, color)

    def _on_style_color_changed(self, key: str, color: str) -> None:
        self.canvas.set_series_color(key, color)
        self.selected_panel.set_item_color(key, color)
        self._sync_signal_chips()
        self.style_drawer.sync_series_state(key, color=color)
        self.curve_popover.style_panel.sync_series_state(key, color=color)
        if self._overview_populated and self.canvas.is_full_view():
            self.minimap.set_overview(self.canvas.overview_series(3))
        if self._x_mode == "xy":
            if not self.xy_canvas.update_series_color(key, color):
                self._refresh_xy_view(reset_view=False)
        self._emit_plot_state()
        self._emit_settings()
        self._refresh_lane_popup_metadata()

    def _on_style_line_style_changed(self, key: str, style: str) -> None:
        self.canvas.set_series_line_style(key, style)
        self.style_drawer.sync_series_state(key, line_style=style)
        self.curve_popover.style_panel.sync_series_state(key, line_style=style)
        self._emit_plot_state()
        self._emit_settings()
        self._refresh_lane_popup_metadata()

    def _on_style_pen_style_changed(self, key: str, pen_style: str) -> None:
        self.canvas.set_series_pen_style(key, pen_style)
        self.style_drawer.sync_series_state(key, pen_style=pen_style)
        self.curve_popover.style_panel.sync_series_state(key, pen_style=pen_style)
        self._emit_settings()
        self._refresh_lane_popup_metadata()

    def palette_id(self) -> str:
        return self._palette_id

    def apply_palette(self, palette_id: str, *, recolor_all: bool = False) -> str:
        """切换曲线配色方案；``recolor_all=True`` 时重新着色全部曲线。"""
        pid = self.canvas.set_palette(palette_id, recolor_all=recolor_all)
        self._palette_id = pid
        self.axis_view_panel.set_palette_id(pid)
        self.style_drawer.set_palette_id(pid)
        self.curve_popover.style_panel.set_palette_id(pid)
        self.selected_panel.set_palette_id(pid)
        self._sync_style_drawer()
        if recolor_all:
            if self._overview_populated and self.canvas.is_full_view():
                self.minimap.set_overview(self.canvas.overview_series(3))
            if self._x_mode == "xy":
                self._refresh_xy_view(reset_view=False)
            self._emit_plot_state()
        self._emit_settings()
        self._refresh_lane_popup_metadata()
        return pid

    def _on_palette_changed(self, palette_id: str, recolor_all: bool) -> None:
        self.apply_palette(palette_id, recolor_all=bool(recolor_all))

    def _on_style_line_width_changed(self, key: str, width: float) -> None:
        self.canvas.set_series_line_width(key, width)
        self.style_drawer.sync_series_state(key, line_width=width)
        self.curve_popover.style_panel.sync_series_state(key, line_width=width)
        self._emit_settings()
        self._refresh_lane_popup_metadata()

    def _on_style_mean_toggled(self, checked: bool) -> None:
        self.canvas._show_mean = bool(checked)  # noqa: SLF001
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.axis_view_panel.set_state(show_mean=bool(checked))
        self.style_drawer.set_global_state(show_mean=bool(checked))
        self.canvas.update()

    def _on_style_y_range_changed(self, key: str, lo, hi) -> None:
        self.canvas.set_y_override(key, lo, hi)
        ov = None if (lo is None or hi is None) else (float(lo), float(hi))
        self.style_drawer.sync_series_state(key, y_override=ov, update_override=True)
        self.curve_popover.style_panel.sync_series_state(key, y_override=ov, update_override=True)

    def _on_style_outlier_filter_changed(self, key: str, spec) -> None:
        res = self.canvas.set_signal_outlier_filter(key, spec if isinstance(spec, dict) else None)
        if not res.get("ok"):
            return
        flt = self.canvas.outlier_filter(key)
        y_auto = self.canvas._series_range(key)  # noqa: SLF001
        self.style_drawer.sync_series_state(
            key, y_auto=y_auto, outlier_filter=flt, update_outlier=True,
        )
        self.curve_popover.style_panel.sync_series_state(
            key, y_auto=y_auto, outlier_filter=flt, update_outlier=True,
        )
        if self._overview_populated and self.canvas.is_full_view():
            self.minimap.set_overview(self.canvas.overview_series(3))
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)
        self._emit_settings()

    def _on_style_time_format_changed(self, fmt: str) -> None:
        self.apply_time_format(fmt, emit=True)

    def _on_style_minimap_toggled(self, checked: bool) -> None:
        self._minimap_user_pref = bool(checked)
        self._update_minimap_visibility()
        self._sync_y_axes_panel()

    def is_minimap_visible(self) -> bool:
        return bool(self.minimap.isVisible())

    def set_minimap_visible(self, visible: bool) -> None:
        self._on_style_minimap_toggled(bool(visible))

    def is_live_readouts_expanded(self) -> bool:
        return bool(self.live_readouts.isVisible() and self.live_readouts.is_expanded())

    def set_live_readouts_expanded(self, expanded: bool) -> None:
        if not self.has_data():
            return
        self.live_readouts.setVisible(True)
        self.live_readouts.set_expanded(bool(expanded))
        self._position_floating_overlays()

    def has_active_cursors(self) -> bool:
        return bool(
            self.canvas._single_cursor_enabled  # noqa: SLF001
            or self.canvas._cursor_c is not None  # noqa: SLF001
            or self.canvas._ab_enabled  # noqa: SLF001
            or self.canvas._cursor_a is not None  # noqa: SLF001
            or self.canvas._cursor_b is not None  # noqa: SLF001
        )

    def clear_all_cursors(self) -> None:
        if self.canvas._ab_enabled or self.canvas._cursor_a is not None or self.canvas._cursor_b is not None:  # noqa: SLF001
            self.canvas.set_ab_mode(False)
        if self.canvas._single_cursor_enabled or self.canvas._cursor_c is not None:  # noqa: SLF001
            self.canvas.set_single_cursor_mode(False)
        if hasattr(self, "btn_ab_cursor"):
            self.btn_ab_cursor.blockSignals(True)
            self.btn_ab_cursor.setChecked(False)
            self.btn_ab_cursor.blockSignals(False)
        if hasattr(self, "btn_single_cursor"):
            self.btn_single_cursor.blockSignals(True)
            self.btn_single_cursor.setChecked(False)
            self.btn_single_cursor.blockSignals(False)
        self._sync_drawer_buttons()

    def clear_all_ref_lines(self) -> None:
        if not self.canvas.reference_lines():
            return
        self.canvas.set_reference_lines([])
        self._sync_ref_lines_panel()
        self._emit_settings()

    def current_view_window(self) -> tuple[float, float] | None:
        if not self.has_data():
            return None
        t0, t1 = self.canvas._view  # noqa: SLF001
        if t1 > t0:
            return (float(t0), float(t1))
        f0, f1 = self.canvas._full  # noqa: SLF001
        return (float(f0), float(f1)) if f1 > f0 else None

    def signal_stats_rows(self) -> list[dict]:
        rows: list[dict] = []
        for key in self.canvas.keys():
            meta = self.canvas._signal_meta.get(key) or {}  # noqa: SLF001
            st = self.canvas.stats(key) or {}
            style = self.canvas.style(key)
            mn = st.get("vmin") if st.get("vmin") is not None else st.get("min")
            mx = st.get("vmax") if st.get("vmax") is not None else st.get("max")
            span = None
            try:
                if mn is not None and mx is not None:
                    span = float(mx) - float(mn)
            except (TypeError, ValueError):
                span = None
            ch = meta.get("channel")
            msg = str(meta.get("message") or "")
            is_comp = bool(meta.get("is_computed"))
            if is_comp:
                source = "ƒ"
            elif ch is not None and msg:
                source = f"Ch{ch} · {msg}"
            elif ch is not None:
                source = f"Ch{ch}"
            else:
                source = msg or "—"
            unit = str(meta.get("unit") or "")
            rows.append({
                "key": key,
                "label": str(meta.get("label") or meta.get("signal") or key),
                "source": source,
                "unit": unit,
                "count": st.get("count"),
                "min": mn,
                "mean": st.get("mean"),
                "max": mx,
                "span": span,
                "decimals": None,
                "color": style.color,
                "is_computed": is_comp,
            })
        return rows

    # ----------------------------------------------------------- Minimap 联动 ----
    def _on_canvas_viewport_changed(self, full_t0: float, full_t1: float,
                                    view_t0: float, view_t1: float) -> None:
        self.minimap.set_range(full_t0, full_t1, view_t0, view_t1)
        self._update_minimap_visibility()
        self._sync_y_axes_panel()

    def _on_canvas_view_refreshed(self) -> None:
        if self.has_data():
            overview = self.canvas.overview_series(3) if self.canvas.is_full_view() else []
            if overview:
                self.minimap.set_overview(overview)
                self._overview_populated = True
            elif not self._overview_populated and self._session is not None:
                # 首次加载默认处于局部视口时，主动拉一次轻量 240px 全跨度概览填满缩略图，避免空白。
                try:
                    full_t0, full_t1 = self.canvas._full  # noqa: SLF001
                    if full_t1 > full_t0 and self.canvas.visible_keys():
                        ov = plot_viewport.query_view(self._session, float(full_t0), float(full_t1), 240,
                                                      self.canvas.visible_keys()[:3])
                        times = plot_transport.numeric_column(ov.get("t"))
                        series_map = {
                            str(s.get("key")): s
                            for s in (ov.get("series") or [])
                            if s.get("key")
                        }
                        items = []
                        for key in self.canvas.visible_keys()[:3]:
                            s = series_map.get(key)
                            if not s or not times:
                                continue
                            lo, hi = _safe_range(*self.canvas._y_range(key))  # noqa: SLF001
                            items.append({
                                "key": key,
                                "color": self.canvas.style(key).color,
                                "times": times,
                                "mins": plot_transport.numeric_column(s.get("min")),
                                "maxs": plot_transport.numeric_column(s.get("max")),
                                "means": plot_transport.numeric_column(s.get("mean")),
                                "lo": lo,
                                "hi": hi,
                            })
                        if items:
                            self.minimap.set_overview(items)
                            self._overview_populated = True
                except Exception:
                    pass
        self._update_minimap_visibility()
        self._sync_y_axes_panel()

    def _update_minimap_visibility(self) -> None:
        if not self.has_data() or not self.canvas.any_visible():
            should_show = False
        elif self._x_mode == "xy":
            # X-Y 模式下始终显示时间概览缩略条，便于框选任意工况时间段
            should_show = True
        elif self._minimap_user_pref is not None:
            should_show = bool(self._minimap_user_pref)
        else:
            should_show = not self.canvas.is_full_view()
        if self.minimap.isVisible() != should_show:
            self.minimap.setVisible(should_show)
            self.style_drawer.set_global_state(minimap_visible=should_show)
            self.axis_view_panel.set_state(minimap_visible=should_show)

    def _on_minimap_window_requested(self, t0: float, t1: float, coarse: bool) -> None:
        self.canvas.set_view_window(t0, t1, coarse=coarse or self._x_mode != "xy", push_undo=(not coarse))
        if self._x_mode == "xy" and not coarse:
            self._refresh_xy_view(reset_view=False)

    def _on_minimap_fit_requested(self) -> None:
        self.canvas.fit_x()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)

    # ----------------------------------------------------------- 会话生命周期 ----
    def has_data(self) -> bool:
        return self._session is not None or self._static_data is not None

    def _allowed_keys(self) -> list[str]:
        return _allowed_keys_from_selection(self._config.get("selected"), self._info)

    def _reap_add_worker(self) -> None:
        worker = self._add_worker
        self._add_worker = None
        self._pending_keys.clear()
        self._loading_keys.clear()
        self._cancelled_loading_keys.clear()
        if worker is not None:
            for sig in (worker.done, worker.failed, worker.finished):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if worker.isRunning():
                worker.setParent(None)
                _ORPHAN_WORKERS.add(worker)

                def _reap(w=worker) -> None:
                    _ORPHAN_WORKERS.discard(w)
                    try:
                        w.deleteLater()
                    except RuntimeError:
                        pass

                worker.finished.connect(_reap)
                if not worker.isRunning():
                    _reap()
            else:
                try:
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def _release_previous_session(self) -> None:
        self._session_gen += 1
        self._prefetch_timer.stop()
        self._prefetch_seen_busy = False
        self._prefetch_pending_refresh = False
        self._uncached_keys.clear()
        self._pending_computed_keys.clear()
        self._warm_pyramid_keys.clear()
        self._materialized_computed_json.clear()
        self._last_drawer_sig = None
        self._reap_add_worker()
        old_session = self._session
        self._session = None
        self.canvas.close_session()
        if old_session is not None:
            try:
                old_session.close()
            except Exception:  # noqa: BLE001
                pass

    def set_session(self, session, info: dict, stats: list[dict] | None = None,
                    config: dict | None = None,
                    initial_keys: list[str] | None = None, *,
                    active_tab_keys: list[str] | None = None,
                    format_meta: dict | None = None,
                    settings: dict | None = None,
                    time_format: str | None = None,
                    cache_budget_mb: int | None = None) -> None:
        self._release_previous_session()
        self._closed = False
        self._error_code = None
        self._static_data = None
        self._streaming_preview_active = False
        self._session = session
        self._info = dict(info or {})
        self._stats = list(stats or [])
        if config is not None:
            self._config = dict(config)
        if time_format:
            self._time_format = str(time_format)
            self.canvas._time_format = self._time_format  # noqa: SLF001
        if cache_budget_mb is not None:
            self._cache_budget_mb = int(cache_budget_mb)
        self._cache_bytes = int(self._info.get("cache_bytes") or 0)
        self._cache_hit = bool(self._info.get("cache_hit"))
        self._format_meta = dict(format_meta or self._format_meta)
        self._initial_keys = list(initial_keys or [])
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self.minimap.clear_overview()
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)

        allowed = self._allowed_keys()
        if active_tab_keys is not None:
            info_keys = {str(s.get("key") or "") for s in (self._info.get("signals") or [])}
            tab_filtered = [k for k in active_tab_keys if k in info_keys]
            if tab_filtered:
                allowed = tab_filtered
        first = [key for key in self._initial_keys if key in set(allowed)]
        external_only_bootstrap = bool((self._config or {}).get("external_only"))
        if not first and not external_only_bootstrap:
            first = allowed[:WORKSPACE_DEFAULT_MAX_VISIBLE]
        # 仅外部数据且用户尚未勾选任何信号：画布保持空选择（不自动把全部 allowed 当作已选）。
        # 之后用户在图例/树里勾选时由 sync_selected_keys_incremental 增量载入。
        canvas_allowed = allowed if (first or not external_only_bootstrap) else []
        self.canvas.set_session(
            session, self._info, self._stats, allowed_keys=canvas_allowed,
            initial_keys=first, format_meta=self._format_meta,
            settings=settings or self._view_settings,
            max_initial=None)
        # canvas.set_session 会把 initial_keys 视为“已激活”，但 Rust 会话的 active 集
        # 只有真正调用过 add_signals 才有（外部数据空会话 / 合并重载就是没调用的场景）。
        # 这里幂等补一次，避免出现“画布列着信号却取不到任何曲线”的空画布。
        if first:
            try:
                session.add_signals(list(first))
            except Exception:  # noqa: BLE001 - 激活失败不影响后续手动勾选重试
                pass
        self._initial_keys = first
        # 记录尚在后台预取的未缓存信号（如 ch1 已命中缓存、ch2 正后台补采），消除 250ms 轮询竞态
        uncached: set[str] = set()
        for row in (self._stats or []):
            if row.get("pending") and row.get("key"):
                uncached.add(str(row["key"]))
        for item in (self._info.get("signals") or []):
            k = str(item.get("key") or "")
            if k in set(first) and not item.get("cached", True):
                uncached.add(k)
        self._uncached_keys = uncached
        self._prefetch_pending_refresh = bool(uncached or self._info.get("prefetch_busy"))
        self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        self._sync_style_drawer()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._schedule_prefetch_poll()
        self._warm_pyramid_keys.update(self.canvas.active_keys())
        self._activate_keys(self.canvas.visible_keys())
        self.materialize_computed_signals()
        self._emit_plot_state()
        self._emit_settings()
        self.session_changed.emit()

    def set_static_data(self, data: dict | None, *, time_format: str | None = None,
                        settings: dict | None = None, on_refetch=None) -> None:
        self._release_previous_session()
        self._closed = False
        self._error_code = None
        self._streaming_preview_active = False
        self._static_data = dict(data or {})
        self._on_refetch = on_refetch
        if time_format:
            self._time_format = str(time_format)
        self._info = {}
        self._cache_bytes = 0
        self._cache_hit = False
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)

        self.canvas.set_static_data(self._static_data, self._time_format,
                                    settings=settings or self._view_settings,
                                    max_initial=None)
        self.minimap.set_overview(self.canvas.overview_series(3))
        self._overview_populated = True
        self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        self._sync_style_drawer()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=True)
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._emit_plot_state()
        self._emit_settings()

    def update_streaming_preview(self, partial: dict, notice_text: str = "") -> None:
        """大容量 BLF 后台建缓存期间，提前将已扫描部分的降采样曲线渲染到画布并持续生长。"""
        if not isinstance(partial, dict) or not (partial.get("series") or []):
            return
        self._streaming_preview_active = True
        self._static_data = dict(partial)
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)
        self.canvas.update_streaming_data(
            partial,
            time_format=self._time_format,
            settings=self._view_settings,
        )
        self._stage_stack.setCurrentIndex(1)
        self._set_toolbar_enabled(True)
        self._sync_mode_buttons()
        if notice_text:
            self._inline_notice.setText(notice_text)
            self._inline_notice.setVisible(True)
        self._emit_plot_state()

    def show_cache_error(self, message: str, code: str | None = "CACHE_BUDGET_EXCEEDED",
                         *, cache_budget_mb: int | None = None) -> None:
        self._error_code = code
        if cache_budget_mb is not None:
            self._cache_budget_mb = int(cache_budget_mb)
        self.banner_label.setText(f"<b>预览会话未创建</b><br>{message}")
        self.banner.setVisible(True)
        cache_error = (code == "CACHE_BUDGET_EXCEEDED"
                       or "CACHE_BUDGET_EXCEEDED" in str(message))
        self.btn_raise.setVisible(cache_error)
        self.btn_reduce.setText("只预览更少报文" if cache_error else "重新选择信号")
        self.btn_reduce.setVisible(True)
        self.btn_nocache.setVisible(cache_error)
        if not self.has_data():
            self._stage_stack.setCurrentIndex(0)
            self._set_toolbar_enabled(False)

    def clear_session(self) -> None:
        self._close_all_lane_popups()
        self._release_previous_session()
        self._static_data = None
        self._info = {}
        self._stats = []
        self._solo_backup = None
        self._solo_key = None
        self._overview_populated = False
        self._error_code = None
        self.canvas.clear_data()
        self.minimap.clear_overview()
        self.minimap.setVisible(False)
        self._xy_dirty = True
        self._xy_has_plotted = False
        self._xy_bar.setVisible(False)
        self.banner.setVisible(False)
        self._stale_bar.setVisible(False)
        self._inline_notice.setVisible(False)
        self._stage_stack.setCurrentIndex(0)
        self._set_toolbar_enabled(False)
        self._sync_style_drawer()
        self._emit_plot_state()
        self.session_changed.emit()

    def shutdown(self) -> None:
        """安全释放所有会话与后台线程（主窗口关闭时调用，幂等）。"""
        if self._closed:
            return
        self._closed = True
        self._close_all_lane_popups()
        self._session_gen += 1
        self._prefetch_timer.stop()
        self._settings_timer.stop()
        self._save_view_settings_now()
        self.canvas._refine_timer.stop()  # noqa: SLF001
        self.canvas._pan_timer.stop()  # noqa: SLF001
        self._release_previous_session()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.shutdown()
        super().closeEvent(event)

    # ------------------------------------------------ Option A 可见性接口 ----
    def set_signal_visible(self, key: str, visible: bool) -> None:
        if key not in self.canvas._visible:  # noqa: SLF001
            return
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible(key, bool(visible))
        if visible:
            self._activate_keys([key])
        else:
            self._deactivate_hidden_keys([key])
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._emit_plot_state()
        self._emit_settings()

    def set_signals_visible(self, keys: list[str], visible: bool) -> None:
        """批量切换一组信号的可见性（用于左侧报文/通道节点一键勾选）。"""
        valid = [str(k) for k in keys if str(k) in self.canvas._visible]  # noqa: SLF001
        if not valid:
            return
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_series_visible_bulk({k: bool(visible) for k in valid})
        if visible:
            self._activate_keys(valid)
        else:
            self._deactivate_hidden_keys(valid)
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._emit_plot_state()
        self._emit_settings()

    def set_all_visible(self, visible: bool) -> None:
        self._solo_backup = None
        self._solo_key = None
        self.canvas.set_all_visible(bool(visible))
        if visible:
            self._activate_keys(self.canvas.keys())
        else:
            self._deactivate_hidden_keys(self.canvas.keys())
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._emit_plot_state()
        self._emit_settings()

    def solo_signal(self, key: str) -> None:
        """独奏某条信号；再次调用恢复独奏前状态。"""
        if key not in self.canvas._visible:  # noqa: SLF001
            return
        if self._solo_key == key and self._solo_backup is not None:
            backup = dict(self._solo_backup)
            self._solo_backup = None
            self._solo_key = None
            self.canvas.set_series_visible_bulk(backup)
            to_activate = [k for k, vis in backup.items() if vis]
            to_deactivate = [k for k, vis in backup.items() if not vis]
            if to_activate:
                self._activate_keys(to_activate)
            if to_deactivate:
                self._deactivate_hidden_keys(to_deactivate)
        else:
            self._solo_backup = {k: bool(self.canvas._visible.get(k))  # noqa: SLF001
                                 for k in self.canvas.keys()}
            self._solo_key = key
            self.canvas.set_series_visible_bulk({k: (k == key) for k in self.canvas.keys()})
            self.canvas.set_selected_key(key)
            self._activate_keys([key])
            self._deactivate_hidden_keys([k for k in self.canvas.keys() if k != key])
        self._sync_style_drawer()
        self._update_inline_notice()
        self._update_minimap_visibility()
        self._sync_y_axes_panel()
        self._emit_plot_state()
        self._emit_settings()

    def set_highlight_key(self, key: str) -> None:
        self.canvas.set_highlight_key(key)

    def select_signal(self, key: str | None) -> None:
        self.canvas.set_selected_key(key)
        self.style_drawer.select_series(key)

    def is_signal_visible(self, key: str) -> bool:
        return bool(self.canvas._visible.get(key, False))  # noqa: SLF001

    def series_color(self, key: str) -> str:
        if key in self.canvas._styles:  # noqa: SLF001
            return self.canvas._styles[key].color  # noqa: SLF001
        return ""

    def set_signal_color(self, key: str, color: str) -> None:
        if key not in self.canvas._styles or not QColor(color).isValid():  # noqa: SLF001
            return
        self._on_style_color_changed(key, color)
        self._sync_style_drawer()

    def visible_keys(self) -> set[str]:
        return set(self.canvas.visible_keys())

    def colors_by_key(self) -> dict[str, str]:
        return {k: s.color for k, s in self.canvas._styles.items()}  # noqa: SLF001

    def line_styles_by_key(self) -> dict[str, str]:
        return {k: s.line_style for k, s in self.canvas._styles.items()}  # noqa: SLF001

    def loading_keys(self) -> set[str]:
        return set(self._loading_keys) | set(self._uncached_keys)

    def _clear_selected_keys(self, selected: dict, *, defer_ui: bool = False) -> None:
        """清空当前视图的已选信号，但保留已加载会话与缓存（以便快速重新添加）。"""
        old_keys = list(self.canvas.keys())
        if old_keys:
            self._deactivate_keys(old_keys)
        self._config["selected"] = dict(selected or {})
        self.canvas._keys = []  # noqa: SLF001
        self.canvas._visible = {}  # noqa: SLF001
        self.canvas._selected_key = None  # noqa: SLF001
        self.canvas._highlight_key = ""  # noqa: SLF001
        self.canvas._readout_t = None  # noqa: SLF001
        self.canvas._readout_extras = ()  # noqa: SLF001
        self.canvas._hover_t = None  # noqa: SLF001
        self.canvas._hover_pos = None  # noqa: SLF001
        self.canvas._geometry.clear()  # noqa: SLF001
        self._uncached_keys.clear()
        self._prefetch_pending_refresh = False
        self._empty_tab_picker.set_candidates([], other_tabs=[])
        if self._stage_stack.currentWidget() is not self._empty_tab_picker:
            self._stage_stack.setCurrentWidget(self.scroll)
        self._xy_bar.setVisible(False)
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        if not defer_ui:
            self.canvas.refresh_view()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self._sync_y_axes_panel()
            self.clear_stale_notice()
            self.canvas._publish_readout()  # noqa: SLF001
            self._emit_plot_state()
            self._emit_settings()

    @staticmethod
    def _static_series_stats(key: str, item: dict) -> dict:
        vmin = item.get("vmin")
        vmax = item.get("vmax")
        mean_val = item.get("mean_all")
        if not (_finite(vmin) and _finite(vmax)):
            vals = [
                float(v)
                for arr in (item.get("min") or [], item.get("max") or [], item.get("v") or [])
                for v in arr
                if _finite(v)
            ]
            if vals:
                vmin, vmax = min(vals), max(vals)
                if not _finite(mean_val):
                    mean_val = sum(vals) / len(vals)
        cnt = int(item.get("count") or 0)
        if cnt <= 0 and (item.get("t") or []):
            cnt = len(item.get("t") or [])
        return {
            "key": key, "count": cnt,
            "vmin": vmin, "vmax": vmax,
            "mean": mean_val, "first": item.get("first"),
            "last": item.get("last"),
        }

    def _sync_static_selected_keys(
        self,
        ordered: list[str],
        selected: dict,
        preferred_visible: list[str] | None,
        *,
        defer_ui: bool = False,
    ) -> bool:
        """静态回退数据（无会话）下的选择同步：只切当前视图的信号子集，保留完整原始快照与全局时间范围。"""
        raw = self.canvas._static_data_raw or {}  # noqa: SLF001
        raw_by_key = {_series_key(item): item for item in (raw.get("series") or [])}
        valid_ordered = [k for k in ordered if k in raw_by_key]
        if ordered and not valid_ordered:
            return False
        cur_by_key = {
            _series_key(item): item
            for item in ((self.canvas._static_data or {}).get("series") or [])  # noqa: SLF001
        }
        old_keys = list(self.canvas.keys())
        old_set = set(old_keys)
        old_vis = dict(self.canvas._visible)  # noqa: SLF001
        new_set = set(valid_ordered)
        for k in old_keys:
            if k not in new_set:
                self.canvas._y_override.pop(k, None)  # noqa: SLF001
        selected_series = [cur_by_key.get(k) or raw_by_key[k] for k in valid_ordered]
        self.canvas._static_data = {**raw, "series": selected_series}  # noqa: SLF001
        self.canvas._static_data_raw = {**raw, "series": [dict(raw_by_key[k]) for k in raw_by_key]}  # noqa: SLF001
        vis_pref = set(preferred_visible) if preferred_visible is not None else None
        new_vis: dict[str, bool] = {}
        for idx, k in enumerate(valid_ordered):
            item = raw_by_key[k]
            if k not in self.canvas._signal_meta:  # noqa: SLF001
                self.canvas._signal_meta[k] = plot_enum.series_metadata(k, item)  # noqa: SLF001
            if k not in self.canvas._stats:  # noqa: SLF001
                self.canvas._stats[k] = self._static_series_stats(k, item)  # noqa: SLF001
            if k not in self.canvas._styles:  # noqa: SLF001
                col, pen = series_color_and_pen(len(self.canvas._styles) + idx, self._palette_id)  # noqa: SLF001
                self.canvas._styles[k] = SeriesStyle(col, pen_style=pen)  # noqa: SLF001
            if vis_pref is not None:
                new_vis[k] = k in vis_pref
            elif k in old_set:
                new_vis[k] = bool(old_vis.get(k, True))
            else:
                new_vis[k] = True
        self._config["selected"] = dict(selected or {})
        self.canvas._keys = list(valid_ordered)  # noqa: SLF001
        self.canvas._visible = new_vis  # noqa: SLF001
        self.canvas._active_keys = set(valid_ordered)  # noqa: SLF001
        self._refresh_lane_popup_metadata()
        if not valid_ordered:
            self.canvas._selected_key = None  # noqa: SLF001
            self.canvas._highlight_key = ""  # noqa: SLF001
            self.canvas._readout_t = None  # noqa: SLF001
            self.canvas._readout_extras = ()  # noqa: SLF001
            self.canvas._hover_t = None  # noqa: SLF001
            self.canvas._hover_pos = None  # noqa: SLF001
        self.canvas._geometry.clear()  # noqa: SLF001
        self.canvas._cache.clear()  # noqa: SLF001
        if self.canvas.selected_key() not in new_set:
            self.canvas._selected_key = None  # noqa: SLF001
        if valid_ordered:
            self.minimap.set_overview(self.canvas.overview_series(3))
        else:
            self.minimap.clear_overview()
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        if not defer_ui:
            self.canvas.refresh_view()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self._sync_y_axes_panel()
            self.clear_stale_notice()
            self._emit_plot_state()
            self._emit_settings()
        return True

    def sync_selected_keys_incremental(
        self,
        selected: dict,
        ordered_keys: list[str],
        preferred_visible: list[str] | None = None,
        *,
        defer_ui: bool = False,
    ) -> bool:
        """智能增量刷新：数据源未变时直接复用现有 PlotSession，仅对新增/移除信号增量加载。"""
        ordered = list(dict.fromkeys(str(k) for k in ordered_keys if k))
        if self._session is None:
            if self.canvas._static_data_raw is not None:  # noqa: SLF001
                return self._sync_static_selected_keys(
                    ordered, selected, preferred_visible, defer_ui=defer_ui)
            return False
        if not ordered:
            # 取消全部勾选 = 从当前视图移除全部信号；保留会话缓存以便重新添加
            self._clear_selected_keys(selected, defer_ui=defer_ui)
            return True
        # 若所需 key 的元数据已全部在 canvas._signal_meta 中且均已缓存，免去跨 FFI 重建整个 info_for_keys dict
        meta_map = self.canvas._signal_meta  # noqa: SLF001
        if all(k in meta_map and meta_map[k].get("cached", True) for k in ordered):
            sig_by_key = {k: meta_map[k] for k in ordered}
        else:
            try:
                if hasattr(self._session, "info_for_keys"):
                    fresh_info = self._session.info_for_keys(ordered)
                else:
                    fresh_info = self._session.info()
            except Exception:  # noqa: BLE001
                return False
            self._info = dict(fresh_info)
            sig_by_key = {
                str(item.get("key")): dict(item)
                for item in (fresh_info.get("signals") or [])
                if item.get("key")
            }
        valid_ordered = [k for k in ordered if k in sig_by_key]
        if not valid_ordered:
            return False
        self._config["selected"] = dict(selected or {})
        old_set = set(self.canvas.keys())
        new_set = set(valid_ordered)
        removed = [k for k in self.canvas.keys() if k not in new_set]
        if removed:
            self._deactivate_keys(removed)
        new_vis_map: dict[str, bool] = {}
        vis_pref = set(preferred_visible) if preferred_visible is not None else None
        for idx, k in enumerate(valid_ordered):
            self.canvas._signal_meta[k] = sig_by_key[k]  # noqa: SLF001
            if k not in self.canvas._styles:  # noqa: SLF001
                col, pen = series_color_and_pen(len(self.canvas._styles) + idx, self._palette_id)
                self.canvas._styles[k] = SeriesStyle(col, pen_style=pen)  # noqa: SLF001
            if vis_pref is not None:
                new_vis_map[k] = k in vis_pref
            elif k in old_set:
                new_vis_map[k] = bool(self.canvas._visible.get(k, True))  # noqa: SLF001
            else:
                new_vis_map[k] = True
        self.canvas._keys = list(valid_ordered)  # noqa: SLF001
        self.canvas._visible = new_vis_map  # noqa: SLF001
        self._refresh_lane_popup_metadata()
        for k in removed:
            self.canvas._y_override.pop(k, None)  # noqa: SLF001
        # 保留 canvas._cache 供切回旧标签页秒显，仅超 512 条时按非当前页淘汰，防止内存无限增长
        if len(self.canvas._cache) > 512:  # noqa: SLF001
            for k in list(self.canvas._cache.keys()):  # noqa: SLF001
                if k not in new_set:
                    self.canvas._cache.pop(k, None)  # noqa: SLF001
                    if len(self.canvas._cache) <= 384:  # noqa: SLF001
                        break
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        to_activate = [k for k in valid_ordered if new_vis_map.get(k, False)]
        for k in to_activate:
            if not sig_by_key[k].get("cached", True):
                self._uncached_keys.add(k)
                self._prefetch_pending_refresh = True
        # 热金字塔快路径：已在 Rust 内存建好金字塔且已有统计的信号直接同步激活（<0.5ms），避免切回多信号视图时起后台线程再刷一遍
        active_now = set(self.canvas.active_keys())
        warm_keys: list[str] = []
        cold_keys: list[str] = []
        can_fast = len(self._warm_pyramid_keys) <= 512
        for k in to_activate:
            if k in active_now:
                continue
            if can_fast and k in self._warm_pyramid_keys:  # noqa: SLF001
                warm_keys.append(k)
            else:
                cold_keys.append(k)
        if warm_keys and self._session is not None:
            try:
                self._session.add_signals(warm_keys)
                self.canvas.set_active_keys(self.canvas.active_keys() + warm_keys)
            except Exception:  # noqa: BLE001
                cold_keys = warm_keys + cold_keys
        if cold_keys:
            self._activate_keys(cold_keys)
        if self._stage_stack.currentWidget() is self._empty_tab_picker:
            self._stage_stack.setCurrentWidget(self.xy_canvas if self._x_mode == "xy" else self.scroll)
        if not defer_ui:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self._sync_y_axes_panel()
            self.clear_stale_notice()
            self._emit_plot_state()
            self._emit_settings()
        else:
            if cold_keys or self._uncached_keys:
                self._schedule_prefetch_poll()
            self.clear_stale_notice()
        return True

    def reorder_keys(self, new_order: list[str]) -> None:
        self.canvas.reorder_keys(new_order)
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_settings()

    def show_empty_tab_picker(
        self,
        loaded_items: list[dict],
        *,
        other_tabs: list[tuple[int, str, int]] | None = None,
    ) -> None:
        """当共享会话已打开但当前标签页尚无信号时，在画布中央显示「从已加载信号快速添加」面板。"""
        if not self.has_data():
            return
        if loaded_items or (other_tabs and any(t[2] > 0 for t in other_tabs)):
            self._empty_tab_picker.set_candidates(loaded_items, other_tabs=other_tabs)
            self._xy_bar.setVisible(False)
            self._stage_stack.setCurrentWidget(self._empty_tab_picker)
        else:
            self._stage_stack.setCurrentWidget(self.scroll)

    def loaded_session_signal_items(
        self,
        *,
        exclude_keys: set[str] | None = None,
        other_tab_keys: set[str] | None = None,
    ) -> list[dict]:
        """收集当前 PlotSession 中已缓存/已加载的可选信号列表（其他标签页用到的置顶）。"""
        excl = set(exclude_keys or set())
        other = set(other_tab_keys or set())
        raw_sigs: list[dict] = []
        cached_info_sigs = list((self._info or {}).get("signals") or [])
        if cached_info_sigs and not self._prefetch_pending_refresh:
            raw_sigs = cached_info_sigs
        elif self._session is not None:
            try:
                info = self._session.info()
                self._info = dict(info)
                raw_sigs = list(info.get("signals") or [])
            except Exception:  # noqa: BLE001
                raw_sigs = cached_info_sigs
        else:
            raw_sigs = cached_info_sigs
        warm = self._warm_pyramid_keys
        items: list[dict] = []
        seen: set[str] = set()
        for s in raw_sigs:
            key = str(s.get("key") or "")
            if not key or key in excl or key in seen:
                continue
            cached = bool(s.get("cached", False)) or (key in warm)
            if not cached and key not in other:
                continue
            seen.add(key)
            items.append({
                "key": key,
                "signal": str(s.get("signal") or key),
                "message": str(s.get("message") or ""),
                "unit": self.canvas.effective_unit(key) or str(s.get("unit") or ""),
                "cached": cached,
                "in_other_tabs": key in other,
            })
        items.sort(key=lambda it: (0 if it["in_other_tabs"] else 1, it["signal"].lower(), it["key"]))
        return items

    def capture_tab_snapshot(
        self,
        tab: view_tabs.ViewTabState,
        *,
        selected_keys: list[str],
        pre_load_visible: dict[str, bool],
    ) -> None:
        """将当前画布与视图设置快照写入指定标签页对象。"""
        tab.selected_keys = list(selected_keys)
        tab.pre_load_visible = {str(k): bool(v) for k, v in pre_load_visible.items()}
        tab.plot_settings = self.plot_settings()
        tab.x_mode = self._x_mode
        tab.xy_x_key = self._xy_x_key
        tab.xy_y_keys = list(self._xy_y_keys)
        tab.xy_align = self._xy_align
        tab.xy_style = self._xy_style
        if self.has_data():
            tab.viewport = [float(self.canvas._view[0]), float(self.canvas._view[1])]  # noqa: SLF001
            tab.y_overrides = {
                k: [float(lo), float(hi)]
                for k, (lo, hi) in self.canvas._y_override.items()  # noqa: SLF001
            }

    def apply_tab_state(
        self,
        tab: view_tabs.ViewTabState,
        *,
        link_time_axis: bool = False,
        linked_viewport: list[float] | None = None,
    ) -> None:
        """切换到指定标签页（共享 PlotSession，仅对当前标签页可见信号懒加载金字塔）。"""
        self.canvas.reset_enum_tab()
        ps = dict(tab.plot_settings or {})
        self._solo_backup = None
        self._solo_key = None

        # 先批量清空属于上一个标签页的参考线、共轴组与单位覆盖，避免 4 次冗余重排与重绘
        self.canvas._ref_lines.clear()  # noqa: SLF001
        self.canvas._axis_groups.clear()  # noqa: SLF001
        self.canvas._unit_overrides.clear()  # noqa: SLF001
        self.canvas._decimals_overrides.clear()  # noqa: SLF001
        self.canvas._y_override.clear()  # noqa: SLF001
        self._computed_specs.clear()
        self._computed_errors.clear()
        self._xy_dirty = True
        self._xy_has_plotted = False
        self._set_xy_readout_keys([])
        self.canvas.reset_pointer_readout()

        if self._session is not None:
            keys = list(tab.selected_keys or [])
            if not keys:
                # 保持共享 PlotSession 存活，仅清空画布可见信号
                old_keys = list(self.canvas.keys())
                if old_keys:
                    self._deactivate_keys(old_keys)
                self.canvas._keys = []  # noqa: SLF001
                self.canvas._visible = {}  # noqa: SLF001
                self.canvas._geometry.clear()  # noqa: SLF001
                self.canvas._backing_pixmap = None  # noqa: SLF001
                self.canvas._invalidate_layout()  # noqa: SLF001
                self.canvas.set_empty_message("当前标签页暂无信号 · 请在左侧 DBC 树勾选或拖入信号")
                self._xy_bar.setVisible(False)
                self.apply_plot_settings(ps, defer_ui=True)
                self._sync_mode_buttons()
                self._sync_style_drawer()
                self._update_inline_notice()
                self.canvas._publish_readout()  # noqa: SLF001
                self.canvas.update()
                self._emit_plot_state()
                return

            if self._stage_stack.currentWidget() is self._empty_tab_picker:
                self._stage_stack.setCurrentWidget(self.scroll)

            pref_vis = ps.get("visible")
            if not isinstance(pref_vis, list):
                pref_vis = [k for k in keys if tab.pre_load_visible.get(k, True)]
                if not pref_vis:
                    pref_vis = keys[:WORKSPACE_DEFAULT_MAX_VISIBLE]
            sel_dict = view_tabs.selection_dict_from_keys(keys)
            self.sync_selected_keys_incremental(
                sel_dict, keys, preferred_visible=pref_vis, defer_ui=True,
            )
            self.apply_plot_settings(ps, defer_ui=True)
            # 恢复 Y 覆盖
            for k, lohi in (tab.y_overrides or {}).items():
                if isinstance(lohi, (list, tuple)) and len(lohi) == 2 and k in self.canvas._signal_meta:  # noqa: SLF001
                    self.canvas._y_override[k] = (float(lohi[0]), float(lohi[1]))  # noqa: SLF001
            # 恢复或联动时间视窗
            target_vp = linked_viewport if (link_time_axis and linked_viewport) else tab.viewport
            if target_vp and len(target_vp) == 2:
                f0, f1 = self.canvas._full  # noqa: SLF001
                t0 = max(f0, min(f1, float(target_vp[0])))
                t1 = max(f0, min(f1, float(target_vp[1])))
                if t1 > t0:
                    self.canvas._view = [t0, t1]  # noqa: SLF001
                    self.canvas._emit_viewport()  # noqa: SLF001
            self.canvas._invalidate_layout()  # noqa: SLF001
            self.canvas._update_min_height()  # noqa: SLF001
            self._xy_x_key = tab.xy_x_key
            self._xy_y_keys = list(tab.xy_y_keys or [])
            self._xy_align = tab.xy_align
            self._xy_style = tab.xy_style
            if self._computed_specs:
                self.materialize_computed_signals(defer_view=True)
            self.set_x_mode(tab.x_mode)
            if self._x_mode == "time":
                self.canvas.restore_or_request_view()
            self._sync_mode_buttons()
            self._sync_style_drawer()
            self._update_inline_notice()
            self._update_minimap_visibility()
            self._sync_y_axes_panel()
            self._emit_plot_state()
        else:
            # 尚未打开会话：仅应用模式/配色/参考线/单位覆盖等视图配置
            self.apply_plot_settings(ps)
            self._xy_x_key = tab.xy_x_key
            self._xy_y_keys = list(tab.xy_y_keys or [])
            self._xy_align = tab.xy_align
            self._xy_style = tab.xy_style
            self._x_mode = "xy" if tab.x_mode == "xy" else "time"
            self._sync_xy_controls()

    def set_sidebar_open(self, is_open: bool) -> None:
        self.btn_sidebar.blockSignals(True)
        try:
            self.btn_sidebar.setChecked(bool(is_open))
        finally:
            self.btn_sidebar.blockSignals(False)

    def set_maximized(self, maximized: bool) -> None:
        """同步工具栏「最大化 / 还原画布」按钮状态与图标。"""
        self._maximized = bool(maximized)
        self.btn_maximize.blockSignals(True)
        try:
            self.btn_maximize.setChecked(self._maximized)
        finally:
            self.btn_maximize.blockSignals(False)
        self.btn_maximize.setIcon(
            ui_icons.icon("minimize" if self._maximized else "maximize", size=16)
        )
        self.btn_maximize.setToolTip(
            "还原两侧面板（快捷键 M）" if self._maximized
            else "最大化曲线画布：一键收起 / 还原两侧栏（快捷键 M）"
        )

    # --------------------------------------------------- 模式 / 时间口径 ----
    def _sync_mode_buttons(self) -> None:
        current = self.canvas.mode
        is_xy = self._x_mode == "xy"
        for mode_val, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            try:
                btn.setChecked((not is_xy) and mode_val == current)
            finally:
                btn.blockSignals(False)
        if hasattr(self, "_btn_xy_mode"):
            self._btn_xy_mode.blockSignals(True)
            try:
                self._btn_xy_mode.setChecked(is_xy)
            finally:
                self._btn_xy_mode.blockSignals(False)
        self._sync_equal_lanes_button()

    def apply_mode(self, mode: str) -> None:
        """纯布局切换模式（0 次 view() 取数）；若当前在 X-Y 模式则同步切回时间轴模式。"""
        self.canvas.set_mode(mode)
        if self._x_mode == "xy":
            self.set_x_mode("time")
        self._sync_mode_buttons()
        self._sync_signal_chips()
        self._update_inline_notice()
        self._emit_settings()

    def apply_time_format(self, value: str, *, emit: bool = True) -> None:
        value = str(value or "relative_s")
        if value == self._time_format:
            return
        if self._session is not None:
            self._last_time_format_ms = self.canvas.set_time_format(value)
            self._time_format = self.canvas.time_format
        else:
            self.canvas.set_time_format(value)
            self._time_format = value
            if callable(self._on_refetch):
                self._inline_notice.setText("正在按新时间口径重新取数…")
                self._inline_notice.setVisible(True)
                self._on_refetch(value)
        self.style_drawer.set_global_state(time_format=self._time_format)
        self.axis_view_panel.set_state(time_format=self._time_format)
        if self._session is not None:
            # 口径切换会改变显示坐标（unix_s 减去 raw_min）与适配范围，必须同步刷新画布范围。
            self.refresh_session_range(format_changed=True)
        if emit:
            self.time_format_changed.emit(self._time_format)

    def refresh_session_range(self, *, format_changed: bool = False) -> bool:
        """外部数据增删/偏移/合并/删除或时间口径切换后，把会话真实时间范围同步到画布。"""
        if self._session is None:
            return False
        snapshot = plot_session_range.snapshot_session_range(
            self._session, self._time_format, self._format_meta)
        if snapshot is None:
            return False
        self._format_meta = dict(snapshot.get("format_meta") or {})
        info = snapshot.get("info") or {}
        if isinstance(self._info, dict):
            for name in ("t_min", "t_max", "t_min_str", "t_max_str"):
                if name in info:
                    self._info[name] = info.get(name)
        # 范围变化后缩略图的旧概览已失效，由下一次 view_refreshed 重新填充。
        self._overview_populated = False
        try:
            self.minimap.clear_overview()
        except Exception:  # noqa: BLE001
            pass
        ok = self.canvas.refresh_session_range(snapshot, format_changed=format_changed)
        if ok:
            if self._x_mode == "xy":
                self._refresh_xy_view(reset_view=False)
            self._update_minimap_visibility()
            self._sync_y_axes_panel()
            self._emit_settings()
            self._emit_plot_state()
        return ok

    def mark_inputs_stale(self, message: str = "输入文件或 DBC 已变更，当前波形可能已过期") -> None:
        if self._error_code is not None or not self.has_data():
            return
        self._stale_label.setText(f"⚠ {message}")
        self._stale_bar.setVisible(True)

    def clear_stale_notice(self) -> None:
        self._stale_bar.setVisible(False)

    # --------------------------------------------------- 后台信号加载 ----
    def _deactivate_hidden_keys(self, keys: list[str]) -> None:
        required = set(self.canvas.readout_keys())
        self._deactivate_keys([key for key in keys if key not in required])

    def _deactivate_keys(self, keys: list[str]) -> None:
        if self._session is None or not keys:
            return
        remove_set = {str(k) for k in keys}
        in_flight = (
            set(self._add_worker._keys)  # noqa: SLF001
            if (self._add_worker is not None and self._add_worker.isRunning())
            else set()
        )
        loading_changed = False
        if self._pending_keys:
            removed_pending = [k for k in self._pending_keys if k in remove_set]
            if removed_pending:
                self._pending_keys = [k for k in self._pending_keys if k not in remove_set]
                for k in removed_pending:
                    if k not in in_flight:
                        self._loading_keys.discard(k)
                loading_changed = True
        for k in remove_set:
            if k in self._loading_keys:
                self._cancelled_loading_keys.add(k)
        active = set(self.canvas.active_keys())
        to_remove = [k for k in keys if k in active]
        if to_remove:
            try:
                self._session.remove_signals(to_remove)
            except Exception:  # noqa: BLE001
                pass
            remaining = [k for k in self.canvas.active_keys() if k not in set(to_remove)]
            self.canvas.set_active_keys(remaining)
        if loading_changed:
            self._update_inline_notice()

    def _activate_keys(self, keys: list[str]) -> None:
        if self._session is None:
            return
        for key in keys:
            self._cancelled_loading_keys.discard(str(key))
        active = set(self.canvas.active_keys())
        wanted = [key for key in keys if key not in active and key not in self._loading_keys]
        if not wanted:
            return
        self._loading_keys.update(wanted)
        self._pending_keys.extend(wanted)
        self._update_inline_notice()
        self._start_add_worker()

    def _start_add_worker(self) -> None:
        if self._add_worker is not None and self._add_worker.isRunning():
            return
        if not self._pending_keys or self._session is None:
            return
        keys = list(dict.fromkeys(self._pending_keys))
        self._pending_keys.clear()
        gen = self._session_gen
        worker = AddSignalsWorker(self._session, keys, self)
        self._add_worker = worker
        worker.done.connect(
            lambda payload, g=gen, w=worker: self._on_add_done(payload, gen=g, worker=w)
        )
        worker.failed.connect(
            lambda message, g=gen, w=worker: self._on_add_failed(message, gen=g, worker=w)
        )
        worker.finished.connect(
            lambda g=gen, w=worker: self._on_add_finished(gen=g, worker=w)
        )
        worker.start()
        self._update_inline_notice()

    def _on_add_done(self, payload: dict, *, gen: int | None = None,
                     worker: AddSignalsWorker | None = None) -> None:
        del worker
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        keys = [str(key) for key in (payload.get("keys") or [])]
        for key in keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        required = set(self.canvas.readout_keys())
        kept = [k for k in keys if k in required]
        stale = [k for k in keys if k not in required]
        if stale and self._session is not None:
            try:
                self._session.remove_signals(stale)
            except Exception:  # noqa: BLE001
                pass
        if kept:
            self.canvas.set_active_keys(self.canvas.active_keys() + kept)
        stats_rows = payload.get("stats") or []
        self.canvas.set_stats(stats_rows)
        pending_now = {str(r.get("key")) for r in stats_rows if r.get("pending") and r.get("key")}
        for k in kept:
            if k in pending_now:
                self._uncached_keys.add(k)
                self._prefetch_pending_refresh = True
            else:
                self._uncached_keys.discard(k)
                self._warm_pyramid_keys.add(k)
        info = payload.get("info") or {}
        if info:
            self._info = dict(info)
            self._cache_bytes = int(info.get("cache_bytes") or self._cache_bytes)
            self._cache_hit = bool(info.get("cache_hit", self._cache_hit))
            if info.get("prefetch_busy"):
                self._prefetch_pending_refresh = True
            for item in (info.get("signals") or []):
                key = str(item.get("key"))
                if key in self.canvas._signal_meta:  # noqa: SLF001
                    self.canvas._signal_meta[key] = dict(item)  # noqa: SLF001
            self._refresh_lane_popup_metadata()
        if kept:
            self.canvas.refresh_view()
            self._schedule_prefetch_poll()
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_plot_state()
        if self._pending_keys:
            self._start_add_worker()

    def _on_add_failed(self, message: str, *, gen: int | None = None,
                       worker: AddSignalsWorker | None = None) -> None:
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        failed_keys = (
            [str(k) for k in worker._keys]  # noqa: SLF001
            if worker is not None
            else list(self._loading_keys)
        )
        for key in failed_keys:
            self._loading_keys.discard(key)
            self._cancelled_loading_keys.discard(key)
        self._inline_notice.setText(f"加载新信号失败：{message}")
        self._inline_notice.setVisible(True)
        print(f"[preview] 加载新信号失败：{message}", file=sys.stderr)

    def _on_add_finished(self, *, gen: int | None = None,
                         worker: AddSignalsWorker | None = None) -> None:
        worker_ref = worker if worker is not None else self._add_worker
        if self._add_worker is worker_ref:
            self._add_worker = None
        if worker_ref is not None:
            try:
                worker_ref.deleteLater()
            except RuntimeError:
                pass
        if self._closed or (gen is not None and gen != self._session_gen):
            return
        if self._pending_keys:
            self._start_add_worker()
        else:
            self._update_inline_notice()

    def _schedule_prefetch_poll(self) -> None:
        if self._session is None or self._closed:
            return
        self._prefetch_idle_ticks = 0
        if not self._prefetch_timer.isActive():
            self._prefetch_timer.start()

    def _poll_prefetch(self) -> None:
        if self._closed or self._session is None:
            self._prefetch_timer.stop()
            return
        try:
            status = self._session.prefetch_status()
        except Exception:  # noqa: BLE001
            self._prefetch_timer.stop()
            return
        busy = bool(status.get("busy"))
        done = int(status.get("done") or 0)
        total = int(status.get("total") or 0)
        bytes_done = int(status.get("bytes_done") or 0)
        bytes_total = int(status.get("bytes_total") or 0)
        msg = str(status.get("message") or "").strip()
        if busy:
            self._prefetch_seen_busy = True
            self._prefetch_pending_refresh = True
            self._prefetch_idle_ticks = 0
            if bytes_total > 0:
                pct = min(99, int(round(100.0 * bytes_done / bytes_total)))
                self._inline_notice.setText(
                    f"后台补采缺失报文… {pct}%（{_fmt_byte_size(bytes_done)}/{_fmt_byte_size(bytes_total)}）"
                    f"· 已完成通道可先行查看"
                )
            elif msg:
                self._inline_notice.setText(f"后台补采缺失报文：{msg}（{done}/{total}）")
            else:
                self._inline_notice.setText(f"后台补采缺失报文… {done}/{total}")
            self._inline_notice.setVisible(True)
            return
        if self._add_worker is not None and self._add_worker.isRunning():
            self._prefetch_idle_ticks = 0
            return
        self._prefetch_idle_ticks += 1
        if self._prefetch_idle_ticks >= 2:
            self._prefetch_timer.stop()
            self._loading_keys.clear()
            need_refresh = bool(self._prefetch_seen_busy or self._prefetch_pending_refresh)
            self._prefetch_seen_busy = False
            self._prefetch_pending_refresh = False
            if need_refresh:
                self._refresh_after_prefetch()
            self._update_inline_notice()

    def _refresh_after_prefetch(self) -> None:
        if self._session is None:
            return
        active_keys = self.canvas.active_keys() or self.canvas.visible_keys()
        try:
            if hasattr(self._session, "info_for_keys"):
                info = self._session.info_for_keys(active_keys)
            else:
                info = self._session.info()
            stats = self._session.stats(active_keys)
        except Exception:  # noqa: BLE001
            return
        self._info = dict(info)
        self._cache_bytes = int(info.get("cache_bytes") or 0)
        self._cache_hit = bool(info.get("cache_hit"))
        self.canvas.set_stats(stats)
        pending_still = {str(r.get("key")) for r in stats if r.get("pending") and r.get("key")}
        self._uncached_keys = pending_still
        resolved_computed = [k for k in list(self._pending_computed_keys) if k not in pending_still]
        for ck in resolved_computed:
            self._pending_computed_keys.discard(ck)
            self._warm_pyramid_keys.add(ck)
            meta = self.canvas._signal_meta.get(ck)  # noqa: SLF001
            if isinstance(meta, dict):
                meta["cached"] = True
            self.canvas._cache.pop(ck, None)  # noqa: SLF001
            self.canvas._geometry.pop(ck, None)  # noqa: SLF001
        for item in (info.get("signals") or []):
            key = str(item.get("key"))
            if key in self.canvas._signal_meta:  # noqa: SLF001
                self.canvas._signal_meta[key] = dict(item)  # noqa: SLF001
        self._refresh_lane_popup_metadata()
        self.canvas.refresh_view()
        self._sync_style_drawer()
        self._emit_plot_state()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)

    def _update_inline_notice(self) -> None:
        pending = len(self._loading_keys)
        if self._add_worker is not None and self._add_worker.isRunning():
            batch_keys = set(self._add_worker._keys)  # noqa: SLF001
            total = len(batch_keys)
            batch_pending = len(batch_keys & self._loading_keys)
            done = max(0, total - batch_pending)
            queued = max(0, pending - batch_pending)
            extra = f"（队列 +{queued}）" if queued else ""
            self._inline_notice.setText(f"正在加载新信号… {done}/{total}{extra}")
            self._inline_notice.setVisible(True)
            return
        if pending:
            self._inline_notice.setText(f"正在加载新信号… 0/{pending}")
            self._inline_notice.setVisible(True)
            return
        if self.canvas.mode == "single_axis" and self.canvas.mixed_units():
            self._inline_notice.setText("⚠ 当前单轴模式包含不同量纲信号")
            self._inline_notice.setVisible(True)
            return
        if self.canvas.normalized_keys():
            self._inline_notice.setText("⚠ 超出 4 个量纲，其余信号已归一化到 0–100%")
            self._inline_notice.setVisible(True)
            return
        self._inline_notice.setVisible(False)

    def _on_raise_budget(self) -> None:
        suggested = max(self._cache_budget_mb * 2, self._cache_budget_mb + 64)
        value, accepted = QInputDialog.getInt(
            self, "提高缓存上限", "设置新的缓存上限（MiB，32–8192）：",
            int(min(8192, suggested)), 32, 8192, 16)
        if accepted:
            self._cache_budget_mb = int(value)
            self.budget_retry_requested.emit(int(value))

    # --------------------------------------------------- 导出 & 预设 ----
    def copy_waveform_screenshot(self, *, scale: float | None = None):
        """一键渲染主波形高分辨率图至剪贴板并展示非阻断 1.5s 轻量提示。"""
        img = plot_clipboard.copy_waveform_to_clipboard(self, scale=scale)
        if img is not None and not img.isNull():
            self._clipboard_toast.show_message(i18n.tr("已复制到剪贴板"), duration_ms=1500)
        return img

    def export_view_png(self, target: str | None = None) -> None:
        if not target:
            target, _flt = QFileDialog.getSaveFileName(
                self, "保存波形截图 PNG", "waveform_view.png", "PNG 图片 (*.png)")
        if not target:
            return
        if not target.lower().endswith(".png"):
            target += ".png"
        headless = QApplication.platformName() == "offscreen"
        dlg = ExportProgressDialog("导出波形截图 (PNG)", parent=self)
        if not headless:
            dlg.show()
        dlg.set_progress(35, "正在渲染画布截图…", target)
        QApplication.processEvents()
        active_widget = self.xy_canvas if self._x_mode == "xy" else self.canvas
        pm = active_widget.grab() if active_widget is self.xy_canvas else self.canvas.grab_full_waveform()
        dlg.set_progress(75, "正在写入 PNG 文件…", target)
        QApplication.processEvents()
        ok = pm.save(target, "PNG")
        if ok:
            dlg.mark_done(target, f"波形截图已保存（{pm.width()}×{pm.height()} px）")
        else:
            dlg.mark_failed("写入 PNG 文件失败，请检查目录权限")
        if headless:
            dlg.close()

    def export_window_csv(self, target: str | None = None) -> None:
        if self._x_mode == "xy":
            xy_series = self.xy_canvas.series_data()
            if not xy_series:
                return
            if not target:
                target, _flt = QFileDialog.getSaveFileName(
                    self, "导出当前 X-Y 数据 CSV", "waveform_xy.csv", "CSV 表格 (*.csv)")
            if not target:
                return
            if not target.lower().endswith(".csv"):
                target += ".csv"
            tf = self._time_format
            raw_min = self.canvas._raw_min  # noqa: SLF001
            t_min_str = self.canvas._t_min_str  # noqa: SLF001
            headless = QApplication.platformName() == "offscreen"
            dlg = ExportProgressDialog("导出 X-Y 数据 (CSV)", parent=self)
            if not headless:
                dlg.show()
            total_rows = sum(len(s.get("x") or []) for s in xy_series)
            dlg.set_progress(10, f"正在导出 X-Y CSV（共 {total_rows:,} 点）…", target)
            QApplication.processEvents()
            try:
                with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.writer(fh)
                    x_col = str(self._xy_x_key or "x")
                    writer.writerow([_csv_timestamp_header(tf, t_min_str), "y_signal", x_col, "y_value"])
                    written = 0
                    for s in xy_series:
                        yk = str(s.get("key") or "")
                        xs = s.get("x") or []
                        ys = s.get("y") or []
                        ts = s.get("t") or []
                        for i in range(min(len(xs), len(ys))):
                            tv = ts[i] if i < len(ts) else 0.0
                            writer.writerow([_format_csv_timestamp(tv, tf, raw_min, t_min_str), yk, xs[i], ys[i]])
                            written += 1
                dlg.mark_done(target, f"X-Y CSV 导出完成（{written:,} 点）")
            except OSError as exc:
                dlg.mark_failed(str(exc))
            if headless:
                dlg.close()
            return
        vis_keys = self.canvas.visible_keys()
        if not vis_keys:
            return
        if not target:
            target, _flt = QFileDialog.getSaveFileName(
                self, "导出当前时间窗口 CSV", "waveform_window.csv", "CSV 表格 (*.csv)")
        if not target:
            return
        if not target.lower().endswith(".csv"):
            target += ".csv"
        full_caches = self.canvas.full_window_caches()
        caches = [(k, full_caches.get(k)) for k in vis_keys]
        caches = [(k, c) for k, c in caches if c is not None and c.times]
        if not caches:
            return
        base_times = caches[0][1].times
        total_rows = len(base_times)
        tf = self._time_format
        raw_min = self.canvas._raw_min  # noqa: SLF001
        t_min_str = self.canvas._t_min_str  # noqa: SLF001
        headers = [_csv_timestamp_header(tf, t_min_str)]
        enum_meta: dict[str, dict] = {}
        for k, _c in caches:
            headers.extend([f"{k}_min", f"{k}_max", f"{k}_mean"])
            meta = self.canvas._signal_meta.get(k) or {}  # noqa: SLF001
            if meta.get("enum_values"):
                enum_meta[k] = meta
                headers.append(f"{k}_text")
        headless = QApplication.platformName() == "offscreen"
        dlg = ExportProgressDialog("导出当前时间窗口 (CSV)", parent=self)
        if not headless:
            dlg.show()
        dlg.set_progress(5, f"正在导出 CSV（共 {total_rows:,} 行）…", target)
        QApplication.processEvents()
        try:
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                step = max(200, total_rows // 20)
                for idx, t in enumerate(base_times):
                    if idx % step == 0:
                        if dlg.is_cancelled():
                            fh.close()
                            try:
                                os.remove(target)
                            except OSError:
                                pass
                            dlg.mark_failed("用户已取消导出")
                            if headless:
                                dlg.close()
                            return
                        pct = int(5 + 92 * (idx / max(1, total_rows)))
                        dlg.set_progress(pct, f"正在写入 CSV（{idx:,}/{total_rows:,} 行）…")
                        QApplication.processEvents()
                    t_out = _format_csv_timestamp(t, tf, raw_min, t_min_str)
                    row: list = [t_out]
                    for _k, c in caches:
                        dec_k = self.canvas.effective_decimals(_k)
                        for arr in (c.mins, c.maxs, c.means):
                            v = arr[idx] if idx < len(arr) else ""
                            if dec_k is not None and isinstance(v, (int, float)) and _finite(v):
                                row.append(f"{float(v):.{dec_k}f}")
                            else:
                                row.append(v)
                        if _k in enum_meta:
                            lo = c.mins[idx] if idx < len(c.mins) else None
                            hi = c.maxs[idx] if idx < len(c.maxs) else None
                            label = ""
                            if _finite(lo) and _finite(hi) and float(lo) == float(hi):
                                label = _lookup_enum_label(float(lo), enum_meta[_k]) or ""
                            row.append(label)
                    writer.writerow(row)
            tf_label = dict((v, lbl) for lbl, v in TIME_FORMAT_CHOICES).get(tf, tf)
            dlg.mark_done(target, f"CSV 导出完成（{total_rows:,} 行 · 时间口径：{tf_label}）")
        except OSError as exc:
            dlg.mark_failed(str(exc))
        if headless:
            dlg.close()

    # ------------------------------------------------- 计算信号 (Rust 原始样本) ----
    def computed_specs(self) -> list[computed_expr.ComputedSignalSpec]:
        return list(self._computed_specs.values())

    def computed_spec(self, key: str) -> computed_expr.ComputedSignalSpec | None:
        return self._computed_specs.get(str(key or ""))

    def computed_error(self, key: str) -> str:
        return self._computed_errors.get(str(key or ""), "")

    def computed_dependency_keys(self, *, catalog_keys: list[str] | None = None) -> list[str]:
        """收集全部已注册计算信号引用的原始输入信号 key（确保建帧缓存时全部落盘）。"""
        deps: list[str] = []
        seen: set[str] = set()
        for spec in self._computed_specs.values():
            try:
                _js, refs, _miss = computed_expr.build_rust_spec_json(spec, catalog_keys=catalog_keys)
            except computed_expr.ExprCompileError:
                refs = list(spec.vars.values())
            for r in refs:
                if r and not r.startswith("calc/") and r not in seen:
                    seen.add(r)
                    deps.append(r)
        return deps

    def register_computed_signal(
        self,
        spec: computed_expr.ComputedSignalSpec,
        *,
        catalog_keys: list[str] | None = None,
        emit_change: bool = True,
        defer_view: bool = False,
    ) -> tuple[bool, str]:
        """注册或更新计算信号；若已有活跃 PlotSession 则立刻在 Rust 侧求值并绘出曲线。"""
        self._computed_specs[spec.key] = spec
        self._computed_errors.pop(spec.key, None)
        if self._session is None or not hasattr(self._session, "add_computed_signal"):
            if emit_change:
                self._emit_settings()
            return True, ""

        cat_keys = list(catalog_keys or [])
        if not cat_keys:
            cat_keys = [
                str(s.get("key") or "")
                for s in (self._info.get("signals") or [])
                if s.get("key")
            ]
        for k in self._computed_specs:
            if k not in cat_keys:
                cat_keys.append(k)
        try:
            spec_json, _refs, missing = computed_expr.build_rust_spec_json(
                spec, catalog_keys=cat_keys
            )
            if missing:
                reason = f"缺少输入信号：{', '.join(missing)}"
                self._computed_errors[spec.key] = reason
                if emit_change:
                    self._emit_settings()
                return False, reason
            already_same = self._materialized_computed_json.get(spec.key) == spec_json
            if already_same:
                self._session.add_signals([spec.key])
                res = self.canvas._stats.get(spec.key) or {}  # noqa: SLF001
            else:
                res = self._session.add_computed_signal(spec_json)
                self._materialized_computed_json[spec.key] = spec_json
                self.canvas._tab_cache_store.pop(spec.key, None)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
            self._computed_errors[spec.key] = reason
            if emit_change:
                self._emit_settings()
            return False, reason

        is_pending = bool(res.get("pending")) if isinstance(res, dict) else False
        self._computed_errors.pop(spec.key, None)
        if is_pending:
            self._pending_computed_keys.add(spec.key)
            self._loading_keys.add(spec.key)
            self._uncached_keys.add(spec.key)
            self._warm_pyramid_keys.discard(spec.key)
            self._prefetch_pending_refresh = True
            self._prefetch_idle_ticks = 0
            if not self._prefetch_timer.isActive():
                self._prefetch_timer.start()
        else:
            self._pending_computed_keys.discard(spec.key)
            self._loading_keys.discard(spec.key)
            self._uncached_keys.discard(spec.key)
            self._warm_pyramid_keys.add(spec.key)
        self.canvas._signal_meta[spec.key] = {  # noqa: SLF001
            "key": spec.key,
            "channel": 0,
            "message": "计算信号",
            "signal": spec.name,
            "unit": spec.unit,
            "cached": not is_pending,
            "computed": True,
            "expr": spec.expr,
        }
        self._refresh_lane_popup_metadata()
        if not already_same or spec.key not in self.canvas._stats:  # noqa: SLF001
            self.canvas._stats[spec.key] = {  # noqa: SLF001
                "key": spec.key,
                "count": int(res.get("count") or 0),
                "vmin": res.get("vmin"),
                "vmax": res.get("vmax"),
                "mean": res.get("mean"),
                "first": res.get("first"),
                "last": res.get("last"),
                "pending": is_pending,
            }
        if spec.key not in self.canvas._keys:  # noqa: SLF001
            self.canvas._keys.append(spec.key)  # noqa: SLF001
        if spec.key not in self.canvas._styles:  # noqa: SLF001
            col, pen = series_color_and_pen(len(self.canvas._styles), self._palette_id)  # noqa: SLF001
            self.canvas._styles[spec.key] = SeriesStyle(col, pen_style=pen)  # noqa: SLF001
        self.canvas._visible[spec.key] = True  # noqa: SLF001
        self.canvas._active_keys.add(spec.key)  # noqa: SLF001
        if not already_same:
            self.canvas._cache.pop(spec.key, None)  # noqa: SLF001
        self.canvas._geometry.pop(spec.key, None)  # noqa: SLF001
        if defer_view:
            return True, ""
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        self.canvas.request_view(coarse=False)
        self._sync_style_drawer()
        self._update_inline_notice()
        if self._x_mode == "xy":
            self._refresh_xy_view(reset_view=False)
        if emit_change:
            self._emit_plot_state()
            self._emit_settings()
        return True, ""

    def remove_computed_signal(self, key: str) -> bool:
        existed = self._computed_specs.pop(str(key or ""), None) is not None
        self._computed_errors.pop(str(key or ""), None)
        self._materialized_computed_json.pop(str(key or ""), None)
        self._warm_pyramid_keys.discard(str(key or ""))
        self._pending_computed_keys.discard(str(key or ""))
        self.canvas._tab_cache_store.pop(str(key or ""), None)  # noqa: SLF001
        if self._session is not None and hasattr(self._session, "remove_computed_signal"):
            try:
                self._session.remove_computed_signal(str(key))
            except Exception:  # noqa: BLE001
                pass
        if key in self.canvas._keys:  # noqa: SLF001
            self.canvas._keys = [k for k in self.canvas._keys if k != key]  # noqa: SLF001
        self.canvas._visible.pop(key, None)  # noqa: SLF001
        self.canvas._active_keys.discard(key)  # noqa: SLF001
        self.canvas._signal_meta.pop(key, None)  # noqa: SLF001
        self.canvas._stats.pop(key, None)  # noqa: SLF001
        self.canvas._cache.pop(key, None)  # noqa: SLF001
        self.canvas._geometry.pop(key, None)  # noqa: SLF001
        self.canvas._y_override.pop(key, None)  # noqa: SLF001
        self.canvas.remove_from_axis_groups([str(key)])  # noqa: SLF001
        self.canvas._invalidate_layout()  # noqa: SLF001
        self.canvas._update_min_height()  # noqa: SLF001
        self.canvas.update()
        self._sync_style_drawer()
        self._update_inline_notice()
        self._emit_plot_state()
        self._emit_settings()
        return existed

    def materialize_computed_signals(
        self,
        *,
        catalog_keys: list[str] | None = None,
        defer_view: bool = False,
    ) -> None:
        """在会话建立或切换标签页后，将全部已定义的计算信号物化到 Rust 会话中（相同公式自动复用）。"""
        if not self._computed_specs or self._session is None:
            return
        for spec in list(self._computed_specs.values()):
            self.register_computed_signal(
                spec, catalog_keys=catalog_keys, emit_change=False, defer_view=defer_view,
            )

    def plot_settings(self) -> dict:
        styles: dict[str, dict] = {}
        for key, style in self.canvas._styles.items():  # noqa: SLF001
            entry: dict = {"color": style.color, "line": style.line_style}
            if getattr(style, "pen_style", "solid") != "solid":
                entry["pen"] = style.pen_style
            if getattr(style, "custom_color", False):
                entry["custom"] = True
            styles[key] = entry
        line_widths = {key: round(float(style.line_width), 2)
                       for key, style in self.canvas._styles.items()  # noqa: SLF001
                       if abs(float(style.line_width) - 1.5) > 1e-3}
        result = {
            "mode": self.canvas.mode,
            "palette_id": self.canvas.palette_id(),
            "styles": styles,
            "visible": self.canvas.visible_keys(),
            "order": self.canvas.keys(),
            "show_units": bool(self._show_units),
        }
        if line_widths:
            result["line_widths"] = line_widths
        ref_lines = [ln.to_dict() for ln in self.canvas.reference_lines()]
        if ref_lines:
            result["reference_lines"] = ref_lines
        axis_groups = self.canvas.axis_groups()
        if axis_groups:
            result["axis_groups"] = axis_groups
        outlier_filters = {
            k: {fk: fv for fk, fv in flt.items() if fk in ("mode", "min", "max", "threshold")}
            for k, flt in self.canvas.outlier_filters().items()
        }
        if outlier_filters:
            result["outlier_filters"] = outlier_filters
        unit_ov = self.canvas.unit_overrides()
        if unit_ov:
            result["unit_overrides"] = unit_ov
        dec_ov = self.canvas.decimals_overrides()
        if dec_ov:
            result["decimals_overrides"] = dec_ov
        if self._computed_specs:
            result["computed_signals"] = [s.to_dict() for s in self._computed_specs.values()]
        if getattr(self, "_hud_optional_tools", None):
            result["hud_tools"] = sorted(self._hud_optional_tools)
        return result

    def apply_plot_settings(self, settings: dict | None, *, defer_ui: bool = False) -> None:
        if not isinstance(settings, dict):
            return
        pal_id = settings.get("palette_id")
        if isinstance(pal_id, str) and pal_id.strip():
            new_pid = color_palettes.get_palette(pal_id).id
            if new_pid != self._palette_id:
                self._palette_id = new_pid
                self.canvas._palette_id = self._palette_id  # noqa: SLF001
                self.axis_view_panel.set_palette_id(self._palette_id)
                self.style_drawer.set_palette_id(self._palette_id)
                self.curve_popover.style_panel.set_palette_id(self._palette_id)
                self.selected_panel.set_palette_id(self._palette_id)
        mode = settings.get("mode")
        if mode in {value for _label, value in DISPLAY_MODES} and str(mode) != self.canvas.mode:
            self.canvas.set_mode(str(mode))
        if "show_units" in settings:
            new_su = bool(settings.get("show_units", True))
            if new_su != self._show_units:
                self._show_units = new_su
                self.selected_panel.set_show_units(self._show_units, emit=False)
                self.axis_view_panel.set_state(show_units=self._show_units)
        if "reference_lines" in settings and isinstance(settings.get("reference_lines"), list):
            parsed = [ReferenceLine.from_dict(r) for r in settings["reference_lines"]]
            valid_refs = [ln for ln in parsed if ln is not None]
            if defer_ui:
                self.canvas._ref_lines = valid_refs  # noqa: SLF001
            else:
                self.canvas.set_reference_lines(valid_refs)
        if "axis_groups" in settings and isinstance(settings.get("axis_groups"), dict):
            if defer_ui:
                self.canvas._axis_groups = {  # noqa: SLF001
                    str(g): [str(m) for m in ms if m]
                    for g, ms in settings["axis_groups"].items()
                    if g and isinstance(ms, list)
                }
            else:
                self.canvas.set_axis_groups(settings["axis_groups"])
        if "outlier_filters" in settings and isinstance(settings.get("outlier_filters"), dict):
            for k, spec in settings["outlier_filters"].items():
                if k in self.canvas._signal_meta and isinstance(spec, dict):  # noqa: SLF001
                    if self.canvas.outlier_filter(str(k)) != spec:
                        self.canvas.set_signal_outlier_filter(str(k), spec)
        if "unit_overrides" in settings and isinstance(settings.get("unit_overrides"), dict):
            if defer_ui:
                self.canvas._unit_overrides = {  # noqa: SLF001
                    str(k): str(v).strip()
                    for k, v in settings["unit_overrides"].items()
                    if isinstance(k, str) and k and v is not None
                }
            else:
                self.canvas.set_unit_overrides(settings["unit_overrides"])
        if "decimals_overrides" in settings and isinstance(settings.get("decimals_overrides"), dict):
            if defer_ui:
                self.canvas._decimals_overrides = {  # noqa: SLF001
                    str(k): int(v)
                    for k, v in settings["decimals_overrides"].items()
                    if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= int(v) <= 6
                }
            else:
                self.canvas.set_decimals_overrides(settings["decimals_overrides"])
        if "computed_signals" in settings and isinstance(settings.get("computed_signals"), list):
            self._computed_specs.clear()
            self._computed_errors.clear()
            for raw_cs in settings["computed_signals"]:
                parsed_cs = computed_expr.ComputedSignalSpec.from_dict(raw_cs)
                if parsed_cs is not None:
                    self._computed_specs[parsed_cs.key] = parsed_cs
            if not defer_ui and self._session is not None:
                self.materialize_computed_signals()
        if "hud_tools" in settings and isinstance(settings.get("hud_tools"), list):
            self._hud_optional_tools = {str(t) for t in settings["hud_tools"] if isinstance(t, str)}
            if not defer_ui:
                self._apply_hud_tool_visibility()
        self.canvas._apply_settings_to_style(settings)  # noqa: SLF001
        if defer_ui:
            return
        self._sync_mode_buttons()
        self._sync_style_drawer()
        self._update_inline_notice()
        if self.has_data():
            self._activate_keys(self.canvas.visible_keys())
        self.canvas.update()
        self._emit_plot_state()

    def _emit_plot_state(self) -> None:
        try:
            self._sync_signal_chips()
            self.plot_state_changed.emit(self.visible_keys(), self.colors_by_key())
        except RuntimeError:
            return

    def _emit_settings(self) -> None:
        try:
            settings = self.plot_settings()
        except RuntimeError:
            return
        self._view_settings = settings
        self.settings_changed.emit(settings)
        self._settings_timer.start()

    def _save_view_settings_now(self) -> None:
        try:
            save_view_settings(self._view_settings)
        except Exception:  # noqa: BLE001
            pass

    def set_preview_ready_state(
        self,
        blf_count: int,
        selected_count: int,
        *,
        kernel_ready: bool = True,
        busy: bool = False,
        loading_preview: bool = False,
    ) -> None:
        """同步工具栏「开始预览」按钮、取消按钮与空态引导文案。"""
        can_start = bool(kernel_ready and blf_count > 0 and selected_count > 0 and not busy)
        has_data = self.has_data()
        label = i18n.tr("刷新预览" if has_data else "开始预览")
        if hasattr(self.btn_start_preview, "set_idle"):
            if not loading_preview:
                self.btn_start_preview.set_idle(label)
        else:
            if not loading_preview:
                self.btn_start_preview.setText(label)
        self.btn_start_preview.setEnabled(loading_preview or can_start)
        self.btn_cancel_preview.setVisible(loading_preview)
        self.btn_cancel_preview.setEnabled(loading_preview)

        if not kernel_ready:
            tip = "Rust 内核未就绪"
        elif loading_preview:
            tip = "正在加载 BLF 预览数据…"
        elif blf_count <= 0:
            tip = "请先在左侧添加至少一个 .blf 文件"
        elif selected_count <= 0:
            tip = "请在左侧 DBC 信号栏勾选、双击或拖拽至少一个信号"
        else:
            tip = f"加载 {blf_count} 个 BLF 中已选的 {selected_count} 个信号波形"
        self.btn_start_preview.setToolTip(tip)

        # 同步空态引导区
        self.btn_empty_start.setEnabled(can_start)
        if loading_preview:
            self._empty_text.setText("正在加载预览数据，请稍候…")
            self._empty_sub.setText("可随时点击上方 × 按钮中止加载")
            self.btn_empty_start.setText("正在加载…")
        elif blf_count <= 0:
            self._empty_text.setText("请先在左侧「BLF 文件」栏添加 .blf 日志文件")
            self._empty_sub.setText("支持直接将 .blf 文件或文件夹拖入窗口，再为对应通道绑定 DBC")
            self.btn_empty_start.setText("开始预览")
        elif selected_count <= 0:
            self._empty_text.setText(f"已添加 {blf_count} 个 BLF，请选择需要查看的信号")
            self._empty_sub.setText("在左侧 DBC 信号栏勾选、双击或拖拽信号至「已选信号」栏 / 此画布")
            self.btn_empty_start.setText("开始预览")
        else:
            self._empty_text.setText(
                f"已就绪：{blf_count} 个 BLF · 已选 {selected_count} 个信号"
            )
            self._empty_sub.setText(
                "点击下方「开始预览」按需加载波形（支持在右侧「图例 · 已选信号」栏查看 Y 值、改色与按需调样式）"
            )
            self.btn_empty_start.setText(f"开始预览（{selected_count} 个信号）")

        self.btn_empty_start.setText(i18n.tr(self.btn_empty_start.text()))
        self._empty_text.setText(i18n.tr(self._empty_text.text()))
        self._empty_sub.setText(i18n.tr(self._empty_sub.text()))

    def apply_language(self) -> None:
        """按当前语言实时刷新工作区所有控件文案、画布文字与悬浮条定位。"""
        i18n.translate_widget_tree(self)
        if hasattr(self, "view_popover"):
            i18n.translate_widget_tree(self.view_popover)
        if hasattr(self, "curve_popover"):
            i18n.translate_widget_tree(self.curve_popover)
        self.tab_strip.tab_bar.updateGeometry()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        self.xy_canvas.update()
        self._position_floating_overlays()

    def set_preview_loading_progress(self, fraction: float, text: str = "") -> None:
        if hasattr(self.btn_start_preview, "set_progress"):
            self.btn_start_preview.set_progress(fraction, text)
        elif text:
            self.btn_start_preview.setText(text)
        self.btn_cancel_preview.setVisible(True)
        self.btn_cancel_preview.setEnabled(True)

    # --------------------------------------------------- 拖入信号至画布 ----
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasFormat(SIGNAL_DRAG_MIME):
            keys = _SelectedSignalList._decode_signal_mime(event.mimeData())  # noqa: SLF001
            if keys:
                self.signals_dropped.emit(keys)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    # --------------------------------------------------- 主题刷新 ----
    def apply_theme(self) -> None:
        pal = theme_tokens.current()
        self.canvas.remap_palette_for_theme()

        # 刷新图标（统一放大至 15–16px，纯图标按钮零横向 padding 避免被挤扁）
        self.btn_sidebar.setIcon(ui_icons.icon("panel-left", size=16))
        self.btn_cancel_preview.setIcon(ui_icons.icon("x", size=15, color=pal.error))
        if hasattr(self.btn_start_preview, "apply_theme"):
            self.btn_start_preview.apply_theme()
        self.btn_fit_all.setIcon(ui_icons.icon("fit-all", size=15))
        self.btn_fit_x.setIcon(ui_icons.icon("fit-x", size=15))
        self.btn_fit_y.setIcon(ui_icons.icon("fit-y", size=15))
        self.btn_undo.setIcon(ui_icons.icon("undo", size=16))
        self.btn_redo.setIcon(ui_icons.icon("redo", size=16))
        self.btn_single_cursor.setIcon(ui_icons.icon("cursor-line", size=15))
        self.btn_ab.setIcon(ui_icons.icon("ruler", size=15))
        if hasattr(self, "btn_ref_lines"):
            has_ref = bool(self.canvas.reference_lines())
            self.btn_ref_lines.setIcon(
                ui_icons.icon("ref-line", size=14, color=pal.accent_soft_text if has_ref else None)
            )
        self.btn_style.setIcon(ui_icons.icon("sliders-h", size=15))
        self.btn_export.setIcon(ui_icons.icon("export-up", size=14))
        self._sync_legend_toggle_icon()
        if hasattr(self, "btn_hud_legend_popout"):
            self.btn_hud_legend_popout.setIcon(ui_icons.icon("popout", size=14))
            self.btn_hud_legend_popout.setToolTip(i18n.tr("弹出独立图例浮窗"))
        if hasattr(self, "btn_hud_copy_img"):
            self.btn_hud_copy_img.setIcon(ui_icons.icon("image", size=14))
            self.btn_hud_copy_img.setToolTip(i18n.tr("复制截图") + " (Ctrl+Shift+C)")
        if hasattr(self, "btn_hud_customize"):
            self.btn_hud_customize.setIcon(ui_icons.icon("more-v", size=14))
            self.btn_hud_customize.setToolTip(i18n.tr("自定义底部工具栏图标"))
        if hasattr(self, "legend_popover"):
            self.legend_popover.apply_theme()
        if hasattr(self, "readout_popover"):
            self.readout_popover.apply_theme()
        self.btn_maximize.setIcon(
            ui_icons.icon("minimize" if self._maximized else "maximize", size=15)
        )
        if hasattr(self, "btn_hud_hidden_sigs"):
            self.btn_hud_hidden_sigs.setIcon(ui_icons.icon("eye-off", size=13))
        self._act_copy_img.setIcon(ui_icons.icon("image", size=14))
        self._act_png.setIcon(ui_icons.icon("image", size=14))
        self._act_csv.setIcon(ui_icons.icon("table", size=14))
        self._act_html.setIcon(ui_icons.icon("file-chart", size=14))
        self._act_fit_all_m.setIcon(ui_icons.icon("fit-all", size=14))
        self._act_fit_x_m.setIcon(ui_icons.icon("fit-x", size=14))
        self._act_fit_y_m.setIcon(ui_icons.icon("fit-y", size=14))
        self._empty_icon.setPixmap(ui_icons.icon("waveform", size=38, color=pal.icon_empty).pixmap(38, 38))

        is_dark = pal.mode == theme_tokens.DARK_MODE
        shadow_col = QColor(0, 0, 0, 120) if is_dark else QColor(28, 27, 25, 26)
        for ov in (getattr(self, "floating_hud", None),
                   getattr(self, "floating_quick_pill", None),
                   getattr(self, "cursor_float_strip", None)):
            if ov is not None and isinstance(ov.graphicsEffect(), QGraphicsDropShadowEffect):
                ov.graphicsEffect().setColor(shadow_col)

        # PreviewWorkspace 区域样式已合入 theme_loader 缓存并随顶层主窗一次性应用；
        # 仅在独立无主窗（例如单测直接创建 PreviewWorkspace）时回落到局部 setStyleSheet，避免切主题双次整子树 repolish。
        top_win = self.window()
        managed_by_theme = (
            top_win is not None
            and top_win is not self
            and (
                bool(top_win.property("_fblf_theme_qss_owned"))
                or top_win.inherits("QMainWindow")
            )
        )
        if managed_by_theme:
            if self.styleSheet():
                self.setStyleSheet("")
        else:
            self.setStyleSheet(theme_loader.preview_workspace_qss(pal.mode))

        self.tab_strip.apply_theme()
        self.minimap.apply_theme()
        if hasattr(self, "signal_chip_strip"):
            self.signal_chip_strip.apply_theme()
        if hasattr(self, "cursor_float_strip"):
            self.cursor_float_strip.apply_theme()
        self.selected_panel.apply_theme()
        self.axis_view_panel.apply_theme()
        self.view_popover.apply_theme()
        self.style_drawer.apply_theme()
        self.cursor_drawer.apply_theme()
        self.live_readouts.apply_theme()
        if hasattr(self, "_clipboard_toast"):
            self._clipboard_toast.apply_theme()
        for popup in list(self._lane_popups):
            try:
                popup.apply_theme()
            except RuntimeError:
                pass
        if self.curve_popover.isVisible():
            self.curve_popover.apply_theme()
        else:
            def _apply_curve_popover_theme() -> None:
                if self._closed:
                    return
                try:
                    self.curve_popover.apply_theme()
                except RuntimeError:
                    pass
            QTimer.singleShot(40, self, _apply_curve_popover_theme)
        if hasattr(self.drawer, "apply_theme") and self.drawer.isVisible():
            self.drawer.apply_theme()
        self.canvas._backing_pixmap = None  # noqa: SLF001
        self.canvas.update()
        if self.xy_canvas.isVisible():
            self.xy_canvas.update()
        self._position_floating_overlays()
        if self.has_data():
            self._emit_plot_state()
            self._emit_settings()
