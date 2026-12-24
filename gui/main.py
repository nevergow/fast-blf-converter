#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast BLF Converter —— PySide6 图形界面（Step 3 + Step 6a）。

* 内核延迟导入：``fast_blf_core`` 未编译时 GUI 仍可构造与自检，只禁用转换按钮。
* 线程安全：``scan``/``convert`` 的 ``progress_cb`` 由 Rust 工作线程调用，
  统一经 ``Worker.progress``（``Signal(dict)``）转发到主线程，绝不在工作线程碰控件。
* 接口对齐：全部字段严格遵循 ``docs/INTERFACE.md`` §1 / §1.1 / §1.2 / §2。
* Step 6a：信号树改为``通道 → DBC 节点 → 报文 → 信号``四级；DBC 通过通道节点右键
  「📄 添加 DBC…」逐个绑定，再点工具栏「🔍 解析信号」统一扫描；DBC 解析失败只在
  通道 / DBC 节点上用红字 + tooltip 展示，绝不弹窗（用户明确要求）。
* Step 6c：工具栏新增「💾 保存配置 / 📂 加载配置 / 🗑 删除配置」，把 DBC 映射 + 选中
  信号 + 导出策略存成 ``configs/<名称>.json``（目录解析与读写见 :mod:`gui.presets`）。
* Step 7c：进度条从状态栏右侧的 260px 小控件改为「底部控制面板与状态栏之间」的通栏
  进度区（始终占一行高度），解码期间按 ``frames_done`` 显示确定性进度 / 速率 / 字节
  估算；底部控制面板新增「时间列格式」下拉，写入 config 的 ``time_format``（见
  ``INTERFACE.md`` §1.1）。
"""

from __future__ import annotations

import bisect
import csv
import json
import logging
import math
import os
import platform
import re
import shutil
import struct
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import (
    QDateTime, QEasingCurve, QEvent, QMimeData, QModelIndex, QObject, QPoint, QPropertyAnimation, QRect, QSize,
    QSortFilterProxyModel, QThread, QTimeZone, QTimer, Qt, QUrl, Signal,
)
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QDesktopServices, QDrag, QFont, QFontDatabase, QIcon, QKeySequence, QPainter,
    QPixmap, QShortcut, QStandardItem, QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStackedWidget,
    QToolButton, QTreeView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

try:  # 以脚本方式运行（python gui/main.py）时 gui/ 已在 sys.path 首位
    from blf_widgets import (
        BLF_SORT_MODES,
        LOG_FILE_EXTS,
        MDF_VIRTUAL_CHANNEL,
        STATUS_DONE,
        STATUS_FAILED,
        STATUS_MERGING,
        STATUS_PARSING,
        STATUS_PENDING,
        BlfFileEntry,
        BlfFileTree,
        _ClickScrim,
        _ElidedLabel,
        _PreviewBlfList,
        _is_log_file,
        _natural_sort_key,
        _read_log_start_epoch,
        _read_log_time_bounds,
        _status_color,
        _unpack_blf_systemtime,
        fmt_duration,
        fmt_float,
        human_size,
    )
    from check_delegate import (
        CheckStateDelegate, PLOT_COLOR_ROLE, PLOT_VIS_ROLE, RIGHT_FRAMES_ROLE, RIGHT_META_ROLE,
    )
    import computed_expr
    import export_defaults
    import export_formula_panel
    import external_align_dialog
    import external_data_panel
    import external_drop_routing
    import external_import_dialog
    import external_source_preflight
    import external_merge
    import external_signal_tree
    import external_recipes
    import sidebar_tree_toggle
    import project_session
    import i18n
    import icons as ui_icons
    import palettes as color_palettes
    import presets as preset_store
    import signal_history
    import theme_tokens
    from theme_loader import (
        APP_ICON_SIZES,
        ICON_PATH,
        MONO_FONT_FAMILIES,
        THEME_FONT_DECL,
        THEME_MONO_DECL,
        THEME_PATH,
        UI_FONT_FAMILIES,
        WINDOWS_APP_USER_MODEL_ID,
        _APP_ICON_CACHE,
        _THEME_QSS_CACHE,
        _cached_font_families,
        _mono_font,
        _resolve_font_family,
        _resolve_mono_family,
        _resolve_ui_assets_dir,
        _resource_roots,
        _runtime_font_decl,
        _runtime_mono_decl,
        _set_windows_app_user_model_id,
        _ui_font,
        apply_app_icon,
        load_theme,
        resolve_icon_path,
        resolve_theme_path,
    )
    import platform_polish
    import ui_kit
    import updater as app_updater
    import view_tabs
    import plot_session_range
    from plot_view import (
        ExportProgressDialog, LoadedSignalsPickerDialog, PreviewWindow, PreviewWorkspace,
        ReferenceLine, SIGNAL_DRAG_MIME, SelectedSignalsPanel, TriStateCheckBox,
        WORKSPACE_DEFAULT_MAX_VISIBLE,
    )
    import report_html as report_builder
    import event_annotations
    import event_search_dock
    import event_search_logic
    import event_search_panel
    from selftest_convert import (
        _csv_first_cells,
        _linear_expected,
        _read_fill_csv,
        _run_gui_convert,
        _setup_scan_tree,
        run_selftest_fill,
        run_selftest_progress,
        run_selftest_progress_monotonic,
    )
    from selftest_core import (
        _destroy_window,
        _dump_target,
        _pump_convert,
        _pump_scan,
        run_dump_check_states,
        run_selftest_config,
        run_selftest_deep,
        run_selftest_parse,
    )
    from selftest_plot import (
        _destroy_widget,
        _percentile,
        _render_canvas_ms,
        _write_bulk_dbc,
        run_selftest_plot,
        run_selftest_plot_perf,
    )
    from dbc_filter import DbcFilterButton, DbcFilterControls, DbcFilterMode
    from signal_tree import (
        CH_ROLE,
        DBC_PATH_ROLE,
        MSG_FRAMES_ROLE,
        MSG_ROLE,
        KEY_ROLE,
        NODE_CHANNEL,
        NODE_DBC,
        NODE_MESSAGE,
        NODE_ROLE,
        NODE_SIGNAL,
        SIG_ROLE,
        TEXT_ROLE,
        SignalFilterProxy,
        SignalTreeView,
    )
    from log_setup import LOGGER_NAME, log_dir, log_path, setup_logging, shutdown_logging
    from main_dialogs import (
        AboutDialog,
        CacheSettingsDialog,
        PresetPickerDialog,
        ShortcutsDialog,
        SignalStatsDialog,
    )
    from main_worker import (
        Worker,
        _ORPHAN_MAIN_WORKERS,
        _close_orphan_session,
        _reap_or_orphan_worker,
    )
except ImportError:  # 作为包导入（gui.main）时
    from gui.blf_widgets import (
        BLF_SORT_MODES,
        LOG_FILE_EXTS,
        MDF_VIRTUAL_CHANNEL,
        STATUS_DONE,
        STATUS_FAILED,
        STATUS_MERGING,
        STATUS_PARSING,
        STATUS_PENDING,
        BlfFileEntry,
        BlfFileTree,
        _ClickScrim,
        _ElidedLabel,
        _PreviewBlfList,
        _is_log_file,
        _natural_sort_key,
        _read_log_start_epoch,
        _read_log_time_bounds,
        _status_color,
        _unpack_blf_systemtime,
        fmt_duration,
        fmt_float,
        human_size,
    )
    from gui.check_delegate import (
        CheckStateDelegate, PLOT_COLOR_ROLE, PLOT_VIS_ROLE, RIGHT_FRAMES_ROLE, RIGHT_META_ROLE,
    )
    from gui import computed_expr
    from gui import export_defaults
    from gui import export_formula_panel
    from gui import external_align_dialog
    from gui import external_data_panel, external_source_preflight, external_merge
    from gui import external_drop_routing
    from gui import external_signal_tree
    from gui import sidebar_tree_toggle
    from gui import external_import_dialog
    from gui import external_recipes
    from gui import project_session
    from gui import i18n
    from gui import icons as ui_icons
    from gui import palettes as color_palettes
    from gui import presets as preset_store
    from gui import signal_history
    from gui import theme_tokens
    from gui.theme_loader import (
        APP_ICON_SIZES,
        ICON_PATH,
        MONO_FONT_FAMILIES,
        THEME_FONT_DECL,
        THEME_MONO_DECL,
        THEME_PATH,
        UI_FONT_FAMILIES,
        WINDOWS_APP_USER_MODEL_ID,
        _APP_ICON_CACHE,
        _THEME_QSS_CACHE,
        _cached_font_families,
        _mono_font,
        _resolve_font_family,
        _resolve_mono_family,
        _resolve_ui_assets_dir,
        _resource_roots,
        _runtime_font_decl,
        _runtime_mono_decl,
        _set_windows_app_user_model_id,
        _ui_font,
        apply_app_icon,
        load_theme,
        resolve_icon_path,
        resolve_theme_path,
    )
    from gui import platform_polish
    from gui import ui_kit
    from gui import updater as app_updater
    from gui import view_tabs
    from gui import plot_session_range
    from gui.plot_view import (
        ExportProgressDialog, LoadedSignalsPickerDialog, PreviewWindow, PreviewWorkspace,
        ReferenceLine, SIGNAL_DRAG_MIME, SelectedSignalsPanel, TriStateCheckBox,
        WORKSPACE_DEFAULT_MAX_VISIBLE,
    )
    from gui import report_html as report_builder
    from gui import event_annotations
    from gui import event_search_dock
    from gui import event_search_logic
    from gui import event_search_panel
    from gui.selftest_convert import (
        _csv_first_cells,
        _linear_expected,
        _read_fill_csv,
        _run_gui_convert,
        _setup_scan_tree,
        run_selftest_fill,
        run_selftest_progress,
        run_selftest_progress_monotonic,
    )
    from gui.selftest_core import (
        _destroy_window,
        _dump_target,
        _pump_convert,
        _pump_scan,
        run_dump_check_states,
        run_selftest_config,
        run_selftest_deep,
        run_selftest_parse,
    )
    from gui.selftest_plot import (
        _destroy_widget,
        _percentile,
        _render_canvas_ms,
        _write_bulk_dbc,
        run_selftest_plot,
        run_selftest_plot_perf,
    )
    from gui.dbc_filter import DbcFilterButton, DbcFilterControls, DbcFilterMode
    from gui.signal_tree import (
        CH_ROLE,
        DBC_PATH_ROLE,
        MSG_FRAMES_ROLE,
        MSG_ROLE,
        KEY_ROLE,
        NODE_CHANNEL,
        NODE_DBC,
        NODE_MESSAGE,
        NODE_ROLE,
        NODE_SIGNAL,
        SIG_ROLE,
        TEXT_ROLE,
        SignalFilterProxy,
        SignalTreeView,
    )
    from gui.log_setup import LOGGER_NAME, log_dir, log_path, setup_logging, shutdown_logging
    from gui.main_dialogs import (
        AboutDialog,
        CacheSettingsDialog,
        PresetPickerDialog,
        ShortcutsDialog,
        SignalStatsDialog,
    )
    from gui.main_worker import (
        Worker,
        _ORPHAN_MAIN_WORKERS,
        _close_orphan_session,
        _reap_or_orphan_worker,
    )

#: Step 22：全应用唯一 logger。窗口化 exe 下 stderr 不可用，一切诊断信息走日志文件。
logger = logging.getLogger(LOGGER_NAME)

# --------------------------------------------------------------- 内核延迟导入 --
try:  # pragma: no cover - 取决于是否已 maturin develop
    import fast_blf_core as core  # type: ignore
except Exception as _import_error:  # noqa: BLE001 - 内核缺失原因不限
    core = None  # type: ignore
    CORE_IMPORT_ERROR: str | None = str(_import_error)
else:
    CORE_IMPORT_ERROR = None

KERNEL_READY: bool = core is not None

# ------------------------------------------------------------------- 常量 ----
APP_TITLE = "Fast BLF Converter"
GITHUB_REPO_URL = "https://github.com/nevergow/fast-blf-converter"
_CACHED_APP_VERSION: str | None = None


def app_version() -> str:
    """返回应用版本号（单一真相源：Cargo.toml → fast_blf_core.version()）。"""
    global _CACHED_APP_VERSION
    if _CACHED_APP_VERSION is not None:
        return _CACHED_APP_VERSION
    if KERNEL_READY and core is not None:
        try:
            ver = str(core.version() or "").strip()
            if ver:
                _CACHED_APP_VERSION = ver
                return ver
        except Exception:  # noqa: BLE001
            pass
    # 开发态内核未编译时兜底读 Cargo.toml
    try:
        cargo = Path(__file__).resolve().parent.parent / "Cargo.toml"
        if cargo.is_file():
            m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo.read_text(encoding="utf-8"))
            if m:
                _CACHED_APP_VERSION = m.group(1).strip()
                return _CACHED_APP_VERSION
    except OSError:
        pass
    _CACHED_APP_VERSION = "—"
    return _CACHED_APP_VERSION


def window_title_with_version() -> str:
    ver = app_version()
    return f"{APP_TITLE} v{ver}" if ver and ver != "—" else APP_TITLE
CHANNEL_CHOICES = ["Ch1", "Ch2", "Ch3", "Ch4", "Ch5", "Ch6", "Ch7", "Ch8"]
#: Step 13：手动添加通道的统一文案（工具栏按钮 + 信号树空白处右键菜单共用）。
ADD_CHANNEL_TEXT = "添加通道…"
ADD_CHANNEL_STATUS_TIP = ("手动添加一个通道节点（通道号 1~64，默认预填当前最大通道号 +1）；"
                          "添加后可在该节点上右键「添加 DBC…」")
KERNEL_MISSING_TEXT = "⚠ Rust 内核未就绪（请先 maturin develop）"
RESAMPLE_CHOICES: list[tuple[str, float | None]] = [
    ("保持原始时序", None),
    ("1 Hz", 1.0),
    ("10 Hz", 10.0),
    ("20 Hz", 20.0),
    ("50 Hz", 50.0),
    ("100 Hz", 100.0),
    ("200 Hz", 200.0),
    ("500 Hz", 500.0),
]
FORMAT_CHOICES: list[tuple[str, str]] = [
    ("CSV (通用表格)", "csv"), ("Parquet (极速列存)", "parquet"), ("Excel (.xlsx 多Sheet)", "xlsx"),
]
#: 时间列口径（Step 7c；取值与 ``INTERFACE.md`` §1.1 的 ``time_format`` 一一对应）。
TIME_FORMAT_CHOICES: list[tuple[str, str]] = [
    ("相对时间（秒）", "relative_s"),
    ("相对时间（毫秒）", "relative_ms"),
    ("绝对时间（日期 时间）", "absolute"),
    ("Unix 时间戳（秒）", "unix_s"),
]
TIME_FORMAT_TOOLTIP = (
    "绝对时间 = BLF 文件头记录的墙钟时间（与 CANalyzer 显示一致）；"
    "相对时间以全部输入文件中最早的时间戳为 0")
#: Step 14：填充方式（写入 config 的 ``fill_policy``，取值与 INTERFACE §1.1 一一对应）。
FILL_CHOICES: list[tuple[str, str]] = [
    ("阶梯保持", "hold"),
    ("线性插值", "linear"),
    ("不填充", "none"),
]
FILL_INDEX: dict[str, int] = {value: idx for idx, (_label, value) in enumerate(FILL_CHOICES)}
FILL_TOOLTIP = (
    "阶梯保持：把最近一次真实采样保持到下一拍，绝不造新值（状态 / 枚举 / 计数类信号必须用它）；"
    "线性插值：会在两个真实采样点之间造出从未采样过的中间值；"
    "不填充：原样留空")
FILL_SPLIT_TOOLTIP = "拆表模式下同一报文周期一致，不产生空值，无需填充"
FILL_GAP_TOOLTIP = (
    "向前保持超过该时长仍未收到新采样时，该点留空——避免通信中断/丢帧被旧值掩盖")
#: 进度区（Step 7c）文案。
PROGRESS_IDLE_TEXT = "待命"
PROGRESS_IDLE_META = "—"
PHASE_STAGE_LABELS = {"scan": "扫描中", "decode": "解码中", "merge": "合并中", "export": "导出中"}
#: Step 19 A1：单条进度条的加权份额。阶段 1 占 0..70%，阶段 2 占 70..100%。
#: 两个常量集中在这里，以后要调整阶段权重只改这一处（selftest 也按它推导）。
_PHASE1_SHARE = 0.70
_PHASE2_SHARE = 1.0 - _PHASE1_SHARE
#: 非终态进度条永远不超过该值，100 只由「成功终态」写入（A2）。
_PROGRESS_RUNNING_MAX = 99
#: 不确定态（busy）乒乓动画的上限：绝不能提前扫到 100（否则会被误读成"已完成"）。
_BUSY_SWEEP_MAX = 95
_PHASE_HEADINGS = {1: "阶段 1/2 · 解码", 2: "阶段 2/2 · 合并导出"}
#: 绝对时间输出的正则（用于 ``--selftest-progress`` 校验）。
ABSOLUTE_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6}$")
#: Step 18：预览设置写在预设 JSON 的一个附加字段里（不改变 presets.py 的 schema）。
PREVIEW_PRESET_KEY = "preview"
#: 节点携带的结构化数据（按名字恢复勾选 / 回读 DBC 绑定用）。

#: 支持的日志文件后缀（Vector BLF + ETAS INCA DAT / ASAM MDF 3.x）。
#: INCA / MDF 3.x 在统一信号树中的专属虚拟通道号（与 Rust `mdf3::MDF_VIRTUAL_CHANNEL` 一致）。




#: 节点类型（存于 NODE_ROLE）。

#: DBC 节点状态文案（对齐任务书 Step 6a 第 1 条）。
DBC_STATUS_OK, DBC_STATUS_FAIL, DBC_STATUS_PENDING, DBC_STATUS_PARSING = (
    "✓ 已解析", "✗ 解析失败", "未解析", "解析中…",
)
def _dbc_error_color() -> QColor:
    return QColor(theme_tokens.current().error)




DBC_ERROR_COLOR = QColor("#F06478")  # 向后兼容常量；运行期优先走 _dbc_error_color()
DBC_MISSING_SUFFIX = "（DBC 文件缺失）"

WARN_MERGE_HINT = "合并为单张宽表时建议选择重采样频率，否则会因周期不同产生空值"
PHASE_FALLBACK = {"scan": "正在扫描", "decode": "正在并行解码", "merge": "正在流式合并", "export": "正在导出"}
STATUS_COLORS = {
    STATUS_PENDING: QColor("#9B968D"), STATUS_PARSING: QColor("#C8472B"),
    STATUS_DONE: QColor("#3EB47E"), STATUS_FAILED: QColor("#F06478"),
}
#: `--dump-check-states` 默认落盘的视觉验收图（Step 6b）。
DUMP_CHECK_STATES_DEFAULT = (Path(__file__).resolve().parent.parent
                             / "docs" / "screenshots" / "check-states.png")
DUMP_CHECK_WIDTH = 420


# --------------------------------------------------------------- 资源路径 ----
# 主题等只读资源需要同时适配开发态与 PyInstaller 冻结态，定位逻辑统一收敛在此处。




















# ------------------------------------------------------------------- 小工具 --






if sys.version_info < (3, 10):  # PySide6 6.10 与 Rust 扩展都要求 3.10+
    raise SystemExit("Fast BLF Converter 需要 Python 3.10 或更高版本，当前为 "
                     f"{sys.version.split()[0]}")


def tune(widget, **props) -> None:
    """批量设置控件属性（setText / setObjectName / setRange …）；元组表示多参数。"""
    for name, value in props.items():
        setter = getattr(widget, "set" + name[0].upper() + name[1:])  # setUpX → setXxx
        setter(*value) if isinstance(value, tuple) else setter(value)












# ------------------------------------------------------- 左侧：文件列表条目 --




# ------------------------- 右侧：信号筛选代理（模糊过滤，保留匹配项的祖先与后代） --




# --------------------------- 工作线程：内核调用全部在此，UI 只通过信号接收 ---


#: 关闭主窗口时仍在运行的后台线程孤儿集合，防止父对象销毁触发 Qt 线程终止异常。






# ------------------------------------------------------- 缓存设置对话框（C2）




# ----------------------------------------------------------------- 主窗口 ----








class MainWindow(QMainWindow):
    """分类菜单、快捷工具栏、预览/转换双工作区与共享信号树。"""

    _TOP_BAR_HEIGHT = 46
    _PREVIEW_SIDEBAR_WIDTH = 316

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(window_title_with_version())
        self.resize(1280, 820)
        self.setMinimumSize(1000, 640)
        self.setAcceptDrops(True)
        self.entries: list[BlfFileEntry] = []
        self.entry_by_path: dict[str, BlfFileEntry] = {}
        self._blf_sort_mode: str = "time_asc"
        self._blf_sort_actions: list[tuple[QAction, str]] = []
        self.dbc_by_channel: dict[int, str] = {}
        self.channel_summary: dict[str, dict] = {}
        #: 独立存储 BLF 扫描与 DBC 解析结果，支持二者真正并行执行并按任意先后顺序合并。
        self._blf_scan_channels: dict[int, dict] = {}
        self._dbc_parse_channels: dict[int, dict] = {}
        self._dbc_parse_target_channels: list[int] | None = None
        self.scan_worker = self.dbc_worker = self.convert_worker = None
        #: Step 16/18：画图 / HTML 报告的取数线程 + 最近一次上下文。
        self.plot_worker = None
        self._plot_selection: dict | None = None
        self._plot_action: str | None = None
        self._plot_out_path: str | None = None
        self._plot_time_format: str | None = None
        self._plot_preferred_visible: list[str] | None = None
        self._pending_eye_key: str | None = None
        self._preview_saved_statuses: dict[str, str] = {}
        self._closing: bool = False
        #: Step 18/19：预览会话的缓存预算 / 缓存目录（来自 settings.json）/ 预览视图设置。
        self._cache_settings = preset_store.read_settings()
        i18n.set_language_pref(str(self._cache_settings.get("language") or "auto"))
        i18n.install_on_app(QApplication.instance())
        self.preview_cache_budget_mb: int = int(
            self._cache_settings.get("cache_budget_mb",
                                     preset_store.DEFAULT_CACHE_BUDGET_MB))
        self.preview_cache_dir: str | None = self._cache_settings.get("cache_dir")
        self._preview_view_settings: dict = {}
        self._preview_settings_from_preset: bool = False
        self._last_preview_config: dict | None = None
        self._checks_guard = False
        #: O(1) 信号树索引（key -> QStandardItem/元信息）与已着色/已勾选缓存集合，加速大 DBC 下的标签页切换与关闭。
        self._sig_item_by_key: dict[str, QStandardItem] = {}
        self._sig_meta_by_key: dict[str, tuple[int, str, str, str]] = {}
        self._sig_order_index: dict[str, int] = {}
        self._sig_checkable_keys: set[str] = set()
        self._catalog_by_sig_name: dict[str, list[str]] = {}
        self._checked_keys_cache: set[str] | None = None
        self._tree_plot_styled_keys: set[str] = set()
        #: 解析前的勾选快照（Step 6a §4：按名字恢复勾选）。
        self._check_snapshot: dict[str, set] | None = None
        #: Step 6c：当前配置名 / 缺失 DBC 的通道 / 加载后待恢复的勾选。
        self.current_preset_name: str | None = None
        self.missing_dbc_channels: set[int] = set()
        #: 通道节点粘性 —— 手动添加 / 已绑定 DBC / 扫描观测到的通道号；不再预置空通道。
        self.channel_slots: set[int] = set()
        #: 用户通过「添加通道…」显式创建的空/手动通道（随工程/工作区保存恢复）。
        self._manual_channels: set[int] = set()
        self._pending_restore: dict | None = None
        self._pending_scan_restore: dict | None = None
        self.last_restore: dict = {}
        #: Step 7c：进度区状态机 + 最后一次转换结果（供无人值守自检读取）。
        self._pv: dict = self._new_progress_state()
        self._busy_pos = 0
        self._busy_step = 8
        self.progress_hook = None      # 测试用：每个进度 payload 都会原样回调
        self.last_report: dict | None = None
        self.last_error: str | None = None
        self.quiet_dialogs = False     # 自检/无人值守：抑制所有模态弹窗
        #: Step 14：填充方式是否被用户/预设显式设置过（未设置时跟随路径默认）。
        self._fill_touched = False
        self._fill_guard = False       # 程序化改下拉时抑制 currentIndexChanged 递归
        self._ui_prefs: dict = theme_tokens.load_ui_prefs()
        self._restore_last_workspace_enabled: bool = bool(
            self._ui_prefs.get("restore_last_workspace", True)
        )
        self._show_frequent_signals_enabled: bool = bool(
            self._ui_prefs.get("show_frequent_signals", True)
        )
        self._auto_check_updates_enabled: bool = bool(
            self._ui_prefs.get("auto_check_updates", True)
        )
        self._update_worker = None
        self._available_release = None
        self._suppress_workspace_save: bool = False
        self._signal_history = signal_history.SignalHistoryStore()
        self._last_output_path: str | None = None
        self._last_output_is_file: bool = False

        #: v3 工作区 / 动效 / 双向同步状态。
        self._workspace_mode: str = theme_tokens.load_last_workspace()
        self._preview_sidebar_open: bool = True
        self._sidebar_pinned: bool = bool(self._ui_prefs.get("sidebar_pinned", True))
        self._right_sidebar_pinned: bool = bool(self._ui_prefs.get("right_sidebar_pinned", True))
        self._settings_drawer_pinned: bool = bool(self._ui_prefs.get("settings_drawer_pinned", False))
        self._preview_sidebar_width: int = self._PREVIEW_SIDEBAR_WIDTH
        self._plot_maximized: bool = False
        self._pre_max_state: tuple[bool, bool, str | None] = (True, True, None)
        self._blf_accordion_open: bool = True
        self._sidebar_collapsed: dict[str, bool] = {"blf": False, "other": False, "dbc": False}
        self._sidebar_saved_heights: dict[str, int] = {"blf": 160, "other": 150, "dbc": 520}
        self._sidebar_min_heights: dict[str, int] = {"blf": 92, "other": 80, "dbc": 160}
        self._selected_order: list[str] = []
        self._pre_load_visible: dict[str, bool] = {}
        self._view_tabs: list[view_tabs.ViewTabState] = [view_tabs.ViewTabState(title="视图 1")]
        self._active_tab_index: int = 0
        self._link_time_axis: bool = False
        self._tab_counter: int = 1
        self._tab_switch_guard: bool = False
        self._active_tab_keys_for_open: list[str] | None = None
        self._rescan_pending: bool = False
        self._magic_overlay: ui_kit.MagicMoveOverlay | None = None
        self._theme_wipe_overlay: ui_kit.ThemeWipeOverlay | None = None
        self._sidebar_anim: QPropertyAnimation | None = None
        self._filter_sync_guard: bool = False
        self._time_fmt_guard: bool = False
        self._slice_time_mode: str = "relative"
        self._slice_origin_epoch: float | None = None
        self._slice_duration_s: float = 0.0
        self._slice_sync_guard: bool = False
        self._scan_time_bounds: dict | None = None
        self._settings_sync_guard: bool = False
        self._switching_workspace: bool = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_search_filter)
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(200)
        self._progress_timer.timeout.connect(self._on_progress_tick)
        self._auto_parse_timer = QTimer(self)
        self._auto_parse_timer.setSingleShot(True)
        self._auto_parse_timer.setInterval(120)
        self._auto_parse_timer.timeout.connect(self._on_auto_parse_timeout)
        # 保留定时器属性作兼容，但预览模式改为显式点击「开始预览」，绝不自动导入 BLF 数据。
        self._auto_preview_timer = QTimer(self)
        self._auto_preview_timer.setSingleShot(True)
        self._auto_preview_timer.setInterval(160)
        self._auto_preview_timer.timeout.connect(self._on_auto_preview_timeout)

        self._build_actions()
        self._build_compat_mirrors()
        self._build_signal_tree_shared()
        self._build_central()
        self._init_event_annotations()
        self._build_settings_drawer()
        self._build_command_menus()
        self.toast = ui_kit.ToastBanner(self)
        self._connect_signals()
        self._setup_shortcuts()
        self._restore_window_prefs()
        # 不再预置 Ch1~Ch8 空通道：通道按需出现（已绑定 DBC / 扫描观测到帧 / 用户显式添加），
        # 空来源分类默认隐藏，只保留「添加通道」「添加 DBC」等清晰入口。
        self.channel_slots = set()
        self.switch_workspace(self._workspace_mode, animate=False, persist=False)
        self._load_saved_export_defaults()
        self._sync_resample_hint()
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self._sync_file_panel_meta()
        self._sync_convert_params_summary()
        self.refresh_export_formula_panel(sync_estimate=False)
        self._refresh_action_state()
        self._progress_idle()
        self._refresh_theme_visuals()
        self.apply_language()
        if not KERNEL_READY:
            detail = f"（{CORE_IMPORT_ERROR}）" if CORE_IMPORT_ERROR else ""
            self._notify(f"{KERNEL_MISSING_TEXT}{detail}", level="warning", toast=False)

    @property
    def preview_window(self) -> PreviewWorkspace | None:
        """向后兼容属性：返回嵌入的 PreviewWorkspace（仅在已有会话或错误态时非空）。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is not None and (ws.has_data() or getattr(ws, "_error_code", None) is not None):
            return ws
        return None

    @preview_window.setter
    def preview_window(self, _value) -> None:
        # 预览工作区已常驻嵌入主窗口，保留 setter 仅作兼容。
        pass

    # ----------------------------------------------------------- 构建 UI ----
    @staticmethod
    def _panel(parent: QWidget | None = None) -> tuple[QWidget, QVBoxLayout]:
        """分栏用的轻量面板：无外边距 + 6px 行距。"""
        panel = QWidget(parent)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        return panel, layout

    @staticmethod
    def _column(margins: tuple[int, int, int, int], spacing: int) -> QVBoxLayout:
        """带边距的纵向布局。"""
        layout = QVBoxLayout()
        layout.setContentsMargins(*margins)
        layout.setSpacing(spacing)
        return layout

    def _notify(
        self,
        text: str,
        *,
        level: str = "info",
        toast: bool = False,
        action_text: str = "",
        on_action=None,
        duration_ms: int = 4200,
    ) -> None:
        """统一反馈通道：更新隐藏兼容状态文案，并按需弹出右下角 ToastBanner（零底栏）。"""
        if hasattr(self, "lbl_status"):
            self.lbl_status.setText(text)
        if (toast and hasattr(self, "toast") and not self.quiet_dialogs
                and self.isVisible()):
            self.toast.show_message(
                text,
                level=level,
                action_text=action_text,
                on_action=on_action,
                duration_ms=duration_ms,
            )

    def _build_actions(self) -> None:
        """保留全部 QAction（供快捷键、右键菜单、配置下拉与向后兼容调用共用）。"""
        self.act_add_blf = QAction(ui_icons.icon("folder-plus"), "添加 BLF", self)
        tune(self.act_add_blf, shortcut="Ctrl+O",
             statusTip="选择多个 .blf 加入队列（也可直接拖拽到窗口）")

        self.act_preview = QAction(ui_icons.icon("waveform"), "预览曲线", self)
        tune(self.act_preview, statusTip="在波形预览工作区展示已勾选信号（min/max 包络不丢峰）")

        self.act_export_html = QAction(ui_icons.icon("export-html"), "导出报告", self)
        tune(self.act_export_html, statusTip="导出离线自包含交互 HTML 报告")

        self.act_add_channel = QAction(ui_icons.icon("plus-circle"), ADD_CHANNEL_TEXT, self)
        tune(self.act_add_channel, statusTip=ADD_CHANNEL_STATUS_TIP)

        self.act_clear_dbc = QAction(ui_icons.icon("trash"), "清除 DBC", self)
        tune(self.act_clear_dbc, statusTip="清空所有通道的 DBC 绑定与树里的 DBC 节点（需二次确认）")

        self.act_save_config = QAction(ui_icons.icon("save"), "保存配置", self)
        tune(self.act_save_config, shortcut="Ctrl+S",
             statusTip=f"把当前 DBC 映射 + 选中信号 + 导出策略保存为命名配置（目录：{preset_store.config_dir()}）")
        self.act_load_config = QAction(ui_icons.icon("folder-open"), "加载配置", self)
        tune(self.act_load_config, statusTip="加载配置并自动解析信号、恢复勾选与导出策略")
        self.act_delete_config = QAction(ui_icons.icon("trash"), "删除配置", self)
        tune(self.act_delete_config, statusTip="删除已保存的配置（需二次确认）")
        self.act_import_config = QAction(ui_icons.icon("folder-plus"), "导入配置 JSON…", self)
        tune(self.act_import_config, statusTip="从外部 .json 文件导入团队共享的配置预设")
        self.act_export_config = QAction(ui_icons.icon("download"), "导出配置 JSON…", self)
        tune(self.act_export_config, statusTip="把已保存的配置导出为独立 .json 文件以便分享")

        self.act_settings = QAction(ui_icons.icon("gear"), "全局设置…", self)
        tune(self.act_settings, shortcut="Ctrl+,",
             statusTip="打开外观、帧缓存上限与诊断设置抽屉")

        self.act_open_logs = QAction(ui_icons.icon("terminal"), "打开日志目录", self)
        tune(self.act_open_logs, statusTip="在文件管理器中打开日志目录（gui.log / crash.log）")

        self.act_preview.setShortcut(QKeySequence("Ctrl+Return"))
        self.act_preview.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)

        for action in (
            self.act_add_blf, self.act_export_html,
            self.act_add_channel, self.act_clear_dbc,
            self.act_save_config, self.act_load_config, self.act_delete_config,
            self.act_import_config, self.act_export_config,
            self.act_settings, self.act_open_logs,
        ):
            self.addAction(action)

        self._preset_menu = QMenu(self)
        self._preset_menu.setTitle("配置")
        self._preset_menu.addAction(self.act_save_config)
        self._preset_menu.addAction(self.act_load_config)
        self._menu_quick_presets = self._preset_menu.addMenu("快速加载预设")
        self._preset_menu.addSeparator()
        self._preset_menu.addAction(self.act_import_config)
        self._preset_menu.addAction(self.act_export_config)
        self._preset_menu.addSeparator()
        self._menu_manage_presets = self._preset_menu.addMenu("管理配置预设")
        self._menu_manage_presets.addAction(self.act_delete_config)
        self._menu_open_config_dir_preset = self._menu_manage_presets.addAction("打开配置目录")
        self._menu_open_config_dir_preset.triggered.connect(lambda _c=False: self.open_config_dir())

    # ----------------------------------------------- 事件标注 / 事件检索 ----
    def _init_event_annotations(self) -> None:
        """安装事件标注数据层与时间轴覆盖层（在预览工作区创建后调用）。"""
        self.annotation_store = event_annotations.AnnotationStore()
        self.annotation_overlay = event_annotations.AnnotationOverlay(
            self.preview_workspace.canvas, self.annotation_store
        )
        self.annotation_overlay.annotation_activated.connect(self._on_annotation_activated)
        self.preview_workspace.set_annotation_menu_hook(self._populate_annotation_menu)
        self._init_event_search()

    def _on_annotation_activated(self, annotation) -> None:
        self._focus_time_range(annotation.start, annotation.end, highlight=True)

    def _focus_time_range(
        self, start: float, end: float | None = None, *, highlight: bool = True,
        context_s: float | None = None,
    ) -> bool:
        """把时间窗缩放到可见范围，并可选地用覆盖层高亮该区间。"""
        ws = getattr(self, "preview_workspace", None)
        session = self._active_plot_session()
        if ws is None or session is None or not ws.has_data():
            return False
        try:
            a = float(start)
            b = float(end if end is not None else start)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(a) and math.isfinite(b)):
            return False
        if b < a:
            a, b = b, a
        try:
            bounds = session.time_bounds() or {}
            t_min = float(bounds.get("t_min", a))
            t_max = float(bounds.get("t_max", b))
        except Exception:  # noqa: BLE001
            t_min, t_max = a, b
        if not (math.isfinite(t_min) and math.isfinite(t_max)) or t_max <= t_min:
            t_min, t_max = a, max(b, a + 1e-9)
        span = max(t_max - t_min, 1e-12)
        margin = max((b - a) * 0.15, span * 0.003)
        if context_s is not None:  # 事件检索：事件前后各保留固定秒数的上下文
            margin = max(float(context_s), 0.0)
        lo = max(t_min, a - margin)
        hi = min(t_max, b + margin)
        if hi <= lo:
            lo, hi = t_min, t_max
        try:
            if self._workspace_mode != "preview":
                self.switch_workspace("preview", animate=False)
            ws.canvas.set_view_window(lo, hi, coarse=True)
        except Exception as exc:  # noqa: BLE001
            self._notify(
                i18n.tr("无法定位到所选区间：{exc}").format(exc=exc),
                level="warning",
            )
            return False
        overlay = getattr(self, "annotation_overlay", None)
        if overlay is not None:
            if highlight:
                overlay.set_highlight(a, b)
            else:
                overlay.clear_highlight()
        return True

    # ---- 事件检索：非模态工具窗口（停靠 / 浮窗），逻辑见 gui/event_search_*.py ----
    def _init_event_search(self) -> None:
        ws = self.preview_workspace

        def _session_info() -> dict:
            session = self._active_plot_session()
            try:
                info = session.info() if session is not None else {}
            except Exception:  # noqa: BLE001
                info = {}
            return info if isinstance(info, dict) else {}

        def _bounds():
            session = self._active_plot_session()
            try:
                raw = session.time_bounds() if session is not None else None
                a, b = float(raw["t_min"]), float(raw["t_max"])
            except Exception:  # noqa: BLE001
                return None
            return (a, b) if math.isfinite(a) and math.isfinite(b) and b >= a else None

        def _selected_signal():
            try:
                keys = list(ws.canvas.keys())
            except Exception:  # noqa: BLE001
                return None
            return str(keys[0]) if keys else None

        host = event_search_panel.EventSearchHost(
            session=self._active_plot_session,
            signals=lambda: list(_session_info().get("signals") or []),
            time_bounds=_bounds,
            view_window=ws.current_view_window,
            ab_range=ws.ab_range,
            selected_signal=_selected_signal,
            annotation_store=lambda: self.annotation_store,
            quiet_dialogs=lambda: bool(self.quiet_dialogs),
        )

        def _highlight(start, end) -> None:
            overlay = getattr(self, "annotation_overlay", None)
            if overlay is None:
                return
            if start is None or end is None:
                overlay.clear_highlight()
            else:
                overlay.set_highlight(start, end)

        def _locate(start: float, end: float, context_s: float) -> bool:
            return self._focus_time_range(start, end, highlight=True, context_s=context_s)

        self.event_search = event_search_dock.EventSearchController(
            host, ws, ws, locate=_locate, highlight=_highlight, parent=self
        )
        ws.session_changed.connect(self.event_search.on_session_changed)

    def open_event_search(self) -> None:
        """打开 / 聚焦事件检索（非模态，不阻塞主界面）；再次触发则收起。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data() or self._active_plot_session() is None:
            self._notify(
                i18n.tr("请先加载波形数据后再检索事件"),
                level="warning", toast=True,
            )
            return
        if self._workspace_mode != "preview":
            self.switch_workspace("preview", animate=False)
        self.event_search.open_from_menu()
        # 可勾选 QAction 在 trigger 时会自行翻转；置前（未隐藏）的浮窗必须保持勾选。
        action = getattr(self, "_menu_event_search", None)
        if action is not None:
            action.setChecked(self.event_search.is_visible())

    def _on_event_search_mode_changed(self, mode: str) -> None:
        action = getattr(self, "_menu_event_search", None)
        if action is not None:
            action.setChecked(mode != event_search_dock.MODE_HIDDEN)

    def navigate_event(self, step: int) -> None:
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data() or self._active_plot_session() is None:
            return
        panel = self.event_search.panel()
        if panel is None or panel.current_result() is None:
            self._notify(i18n.tr("请先在事件检索中执行一次检索"), level="info", toast=True)
            self.event_search.show_panel()
            return
        self.event_search.navigate(step)

    def _annotation_default_range(self) -> tuple[float, float]:
        """优先采用 A/B 游标区间，其次当前视口；没有数据时返回 (0, 0)。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return (0.0, 0.0)
        try:
            a = getattr(ws.canvas, "_cursor_a", None)
            b = getattr(ws.canvas, "_cursor_b", None)
            if a is not None and b is not None:
                a = float(a)
                b = float(b)
                if math.isfinite(a) and math.isfinite(b) and a != b:
                    return (min(a, b), max(a, b))
        except (TypeError, ValueError):
            pass
        try:
            window = ws.current_view_window()
            if window is not None and len(window) >= 2:
                a = float(window[0])
                b = float(window[1])
                if math.isfinite(a) and math.isfinite(b) and a != b:
                    return (min(a, b), max(a, b))
        except (TypeError, ValueError):
            pass
        return (0.0, 0.0)

    def build_annotations_dialog(self):
        return event_annotations.AnnotationManagerDialog(
            self.annotation_store,
            self,
            default_range=self._annotation_default_range(),
            quiet_dialogs=self.quiet_dialogs,
        )

    def open_annotations_dialog(self) -> None:
        if self.quiet_dialogs:
            return
        dlg = self.build_annotations_dialog()
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen_annotation:
                annotation = dlg.chosen_annotation
                self._focus_time_range(annotation.start, annotation.end, highlight=True)
        finally:
            dlg.deleteLater()

    def _populate_annotation_menu(self, menu, canvas_pos) -> dict:
        """画布右键菜单：靠近标注时提供编辑/删除，任何位置都可打开标注管理。"""
        actions: dict = {}
        overlay = getattr(self, "annotation_overlay", None)
        hit = None
        if overlay is not None and canvas_pos is not None:
            try:
                hit = overlay.annotation_near(canvas_pos)
            except Exception:  # noqa: BLE001
                hit = None
        if hit is not None:
            act_edit = menu.addAction(i18n.tr("编辑此标注…"))
            actions[act_edit] = lambda aid=hit.id: self.edit_annotation_by_id(aid)
            act_delete = menu.addAction(i18n.tr("删除此标注"))
            actions[act_delete] = lambda aid=hit.id: self.delete_annotation_by_id(aid)
            menu.addSeparator()
        act_manage = menu.addAction(i18n.tr("管理标注…"))
        actions[act_manage] = self.open_annotations_dialog
        act_add = menu.addAction(i18n.tr("添加事件标注…"))
        actions[act_add] = self.add_annotation_dialog
        return actions

    def edit_annotation_by_id(self, annotation_id: str) -> None:
        annotation = self.annotation_store.get(annotation_id)
        if annotation is None or self.quiet_dialogs:
            return
        dlg = event_annotations.AnnotationEditDialog(self, annotation=annotation)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            updated = dlg.annotation()
            if updated is not None and not self.annotation_store.replace(updated):
                self._notify(
                    i18n.tr("该事件标注已不存在（可能已被删除）"),
                    level="warning", toast=True,
                )
        finally:
            dlg.deleteLater()

    def delete_annotation_by_id(self, annotation_id: str) -> None:
        if self.annotation_store.get(annotation_id) is None:
            return
        if not self.quiet_dialogs:
            answer = QMessageBox.question(
                self,
                i18n.tr("删除事件标注"),
                i18n.tr("确定删除这条事件标注吗？"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        if self.annotation_store.remove(annotation_id):
            self._notify(i18n.tr("已删除事件标注"), level="info", toast=True)

    def add_annotation_dialog(self) -> None:
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            self._notify(
                i18n.tr("请先加载波形数据后再添加事件标注"),
                level="warning", toast=True,
            )
            return
        if self.quiet_dialogs:
            return
        start, end = self._annotation_default_range()
        dlg = event_annotations.AnnotationEditDialog(self, start=start, end=end)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        annotation = dlg.annotation()
        if annotation is None:
            return
        try:
            self.annotation_store.add(annotation)
        except ValueError as exc:
            self._notify(str(exc), level="error", toast=True)
            return
        overlay = getattr(self, "annotation_overlay", None)
        if overlay is not None:
            overlay.set_highlight(annotation.start, annotation.end)
        self._notify(
            i18n.tr("已添加事件标注：{label}").format(
                label=annotation.display_label
            ),
            level="success", toast=True,
        )

    # ------------------------------------------------ .fbc 工程最近列表 ----
    def open_fbc_project_dialog(self) -> None:
        start_dir = self._pref_dir("last_fbc_dir", self._pref_dir("last_blf_dir", ""))
        path, _filter = QFileDialog.getOpenFileName(
            self, i18n.tr("打开工程文件"), start_dir,
            i18n.tr("Fast BLF 工程 (*.fbc)"),
        )
        if path:
            self.open_fbc_project(path)

    def save_fbc_project_as(self) -> Path | None:
        return self.save_fbc_project(force_dialog=True)

    def _recent_fbc_paths(self) -> list[str]:
        raw = self._ui_prefs.get("recent_fbc_paths")
        if not isinstance(raw, list):
            return []
        paths: list[str] = []
        for item in raw:
            if isinstance(item, str) and item.strip() and item not in paths:
                paths.append(item)
        return paths[:8]

    def _remember_recent_fbc(self, path: str) -> None:
        try:
            resolved = str(Path(path).resolve())
        except (OSError, RuntimeError):
            resolved = str(path)
        items = [
            p for p in self._recent_fbc_paths()
            if os.path.normcase(p) != os.path.normcase(resolved)
        ]
        items.insert(0, resolved)
        items = items[:8]
        self._ui_prefs["recent_fbc_paths"] = items
        theme_tokens.save_ui_prefs({"recent_fbc_paths": items})
        self._rebuild_recent_fbc_menu()

    def _clear_recent_fbc(self) -> None:
        self._ui_prefs["recent_fbc_paths"] = []
        theme_tokens.save_ui_prefs({"recent_fbc_paths": []})
        self._rebuild_recent_fbc_menu()

    def _rebuild_recent_fbc_menu(self) -> None:
        menu = getattr(self, "_menu_recent_fbc", None)
        if menu is None:
            return
        menu.clear()
        paths = self._recent_fbc_paths()
        if not paths:
            empty = menu.addAction(i18n.tr("暂无最近工程"))
            empty.setEnabled(False)
            return
        for path in paths:
            action = menu.addAction(Path(path).name)
            action.setToolTip(path)
            action.setStatusTip(path)
            action.setProperty("i18nSkip", True)
            action.triggered.connect(
                lambda _checked=False, target=path: self.open_fbc_project(target)
            )
        menu.addSeparator()
        clear_action = menu.addAction(i18n.tr("清除最近工程"))
        clear_action.triggered.connect(self._clear_recent_fbc)

    def _build_command_menus(self) -> None:
        """顶部常驻商业化菜单栏：8 大任务分类，全面复用现有 QAction 与业务逻辑。"""
        bar = self.menuBar()
        bar.setObjectName("mainMenuBar")
        # macOS 也使用窗口内菜单，跨平台保持一致的工作台导航。
        bar.setNativeMenuBar(False)

        self._menu_icon_bindings: list[tuple[QAction, str]] = []

        def command(menu, title, callback, shortcuts=(), *, icon_name: str | None = None,
                    display_only_shortcut: str | None = None):
            action = menu.addAction(title)
            action.triggered.connect(lambda _checked=False: callback())
            if icon_name:
                action.setIcon(ui_icons.icon(icon_name, size=14))
                self._menu_icon_bindings.append((action, icon_name))
            if shortcuts:
                action.setShortcuts([QKeySequence(key) for key in shortcuts])
                self.addAction(action)
            elif display_only_shortcut:
                action.setShortcut(QKeySequence(display_only_shortcut))
                action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            return action

        def choice(menu, group, title, callback, shortcuts=(), *, icon_name: str | None = None,
                   i18n_skip: bool = False):
            action = command(menu, title, callback, shortcuts, icon_name=icon_name)
            action.setCheckable(True)
            if i18n_skip:
                action.setProperty("i18nSkip", True)
            group.addAction(action)
            return action

        ws = self.preview_workspace

        # ---- 1. 文件 ----
        file_menu = bar.addMenu("文件")
        self._top_menu_file = file_menu
        file_menu.addAction(self.act_add_blf)
        file_menu.addSeparator()
        self._menu_open_fbc = command(
            file_menu, "打开工程…", self.open_fbc_project_dialog, ("Ctrl+Shift+O",),
            icon_name="folder-open",
        )
        self._menu_save_fbc = command(
            file_menu, "保存工程", self.save_fbc_project, ("Ctrl+Shift+S",), icon_name="save"
        )
        self._menu_save_fbc_as = command(
            file_menu, "工程另存为…", self.save_fbc_project_as, icon_name="file"
        )
        self._menu_recent_fbc = file_menu.addMenu("最近工程")
        self._menu_recent_fbc.aboutToShow.connect(self._rebuild_recent_fbc_menu)
        self._rebuild_recent_fbc_menu()
        file_menu.addSeparator()
        file_menu.addMenu(self._blf_sort_menu)
        self._menu_remove_file = command(
            file_menu, "移除选中文件", self._remove_active_workspace_files, icon_name="trash"
        )
        self._menu_clear_files = command(
            file_menu, "清空文件列表", self.clear_files, icon_name="trash"
        )
        file_menu.addSeparator()
        self._menu_quit = command(file_menu, "退出", self.close, ("Ctrl+Q",))

        # ---- 2. 配置 ----
        self._top_menu_preset = self._preset_menu
        self._menu_icon_bindings.append((self._menu_open_config_dir_preset, "folder-open"))
        self._menu_open_config_dir_preset.setIcon(ui_icons.icon("folder-open", size=14))
        bar.addMenu(self._preset_menu)

        # ---- 3. 数据 ----
        data_menu = bar.addMenu("数据")
        self._top_menu_data = data_menu
        self._menu_add_dbc = command(
            data_menu, "添加 DBC…", self.add_dbc_quick_dialog, icon_name="file-dbc"
        )
        data_menu.addAction(self.act_add_channel)
        data_menu.addAction(self.act_clear_dbc)
        data_menu.addSeparator()
        self._menu_parse_blf = command(
            data_menu, "解析 BLF 文件", self._toggle_parse_blf, icon_name="play"
        )
        self._menu_parse_dbc = command(
            data_menu, "解析 DBC 信号", self._toggle_parse_dbc, icon_name="play"
        )
        self._act_rescan.setText("重新扫描信号")
        self._act_rescan.setShortcut(QKeySequence("F5"))
        self.addAction(self._act_rescan)
        data_menu.addAction(self._act_rescan)
        data_menu.addSeparator()
        self._menu_find_signal = command(
            data_menu, "查找信号…", self._focus_search_edit, ("Ctrl+F", "Ctrl+K"), icon_name="search"
        )
        self._menu_signal_filter = data_menu.addMenu("信号筛选")
        filter_group = QActionGroup(self)
        self._menu_dbc_filters = {
            DbcFilterMode.ALL: choice(
                self._menu_signal_filter, filter_group, "全部信号",
                lambda: self.signal_proxy.set_filter_mode(DbcFilterMode.ALL),
            ),
            DbcFilterMode.HAS_DATA: choice(
                self._menu_signal_filter, filter_group, "仅有数据",
                lambda: self.signal_proxy.set_filter_mode(DbcFilterMode.HAS_DATA),
            ),
            DbcFilterMode.SELECTED: choice(
                self._menu_signal_filter, filter_group, "仅已选信号",
                lambda: self.signal_proxy.set_filter_mode(DbcFilterMode.SELECTED),
            ),
        }
        selection_menu = data_menu.addMenu("信号选择")
        selection_menu.addAction(self._act_check_visible)
        selection_menu.addAction(self._act_uncheck_all)
        selection_menu.addSeparator()
        selection_menu.addAction(self._act_expand_all)
        selection_menu.addAction(self._act_collapse_all)

        # ---- 4. 分析 ----
        analysis_menu = bar.addMenu("分析")
        self._top_menu_analysis = analysis_menu
        analysis_menu.addAction(self.act_preview)
        self._menu_quick_add = command(
            analysis_menu, "从已加载信号添加…", self._open_quick_add_loaded_dialog, icon_name="plus"
        )
        analysis_menu.addSeparator()
        self._menu_computed_sub = analysis_menu.addMenu("计算信号")
        self._menu_computed = command(
            self._menu_computed_sub, "新建计算信号 (ƒ)…", self._open_computed_signal_dialog,
            icon_name="plus-circle",
        )
        self._menu_computed_list = self._menu_computed_sub.addMenu("编辑已定义公式")

        self._menu_measurement = analysis_menu.addMenu("游标测量")
        self._menu_single_cursor = command(
            self._menu_measurement, "单游尺 C", ws.btn_single_cursor.click, icon_name="cursor-line"
        )
        self._menu_single_cursor.setCheckable(True)
        self._menu_ab_cursor = command(
            self._menu_measurement, "A/B 双游标", ws.btn_ab.click, icon_name="ruler"
        )
        self._menu_ab_cursor.setCheckable(True)
        self._menu_measurement.addSeparator()
        self._menu_clear_cursors = command(
            self._menu_measurement, "清除游标", ws.clear_all_cursors, display_only_shortcut="Esc"
        )

        self._menu_stats = command(
            analysis_menu, "信号统计分析…", self.open_signal_stats_dialog, icon_name="table"
        )
        self._menu_event_search = command(
            analysis_menu, "事件检索", self.open_event_search,
            ("Ctrl+Shift+F",), icon_name="search",
        )
        # 可勾选 + 跟随控制器状态，菜单打开/关闭与面板可见性始终一致。
        self._menu_event_search.setCheckable(True)
        self._menu_event_search.setChecked(self.event_search.is_visible())
        self.event_search.mode_changed.connect(self._on_event_search_mode_changed)
        self._menu_event_prev = command(
            analysis_menu, "上一事件", lambda: self.navigate_event(-1), ("Shift+F3",),
        )
        self._menu_event_next = command(
            analysis_menu, "下一事件", lambda: self.navigate_event(+1), ("F3",),
        )
        self._menu_annotations = analysis_menu.addMenu("事件标注")
        self._menu_annotation_add = command(
            self._menu_annotations, "添加事件标注…", self.add_annotation_dialog,
            icon_name="bookmark",
        )
        self._menu_annotation_manage = command(
            self._menu_annotations, "管理事件标注…", self.open_annotations_dialog,
            icon_name="list",
        )

        self._menu_ref_lines_sub = analysis_menu.addMenu("参考线")
        self._menu_ref_lines_manage = command(
            self._menu_ref_lines_sub, "管理参考线…", ws._on_ref_lines_btn_clicked, icon_name="ref-line"
        )
        self._menu_ref_lines_clear = command(
            self._menu_ref_lines_sub, "清除全部参考线", ws.clear_all_ref_lines, icon_name="trash"
        )
        analysis_menu.addSeparator()
        self._menu_cancel_task = command(
            analysis_menu, "中止当前任务", self.cancel_current_task, icon_name="stop"
        )

        # ---- 5. 导出 ----
        export_menu = bar.addMenu("导出")
        self._top_menu_export = export_menu
        command(export_menu, "批量导出设置…", lambda: self.switch_workspace("convert"), icon_name="sliders-h")
        self._menu_start_export = command(
            export_menu, "开始批量导出", self._start_export_from_menu, icon_name="export-up"
        )
        self._menu_open_output = command(
            export_menu, "打开输出目录", self._open_last_output, icon_name="folder-open"
        )
        export_menu.addSeparator()
        self._menu_window_export = export_menu.addMenu("时间窗口导出")
        self._menu_window_export.addAction(ws._act_csv)
        self._menu_window_export.addSeparator()
        self._menu_export_view_batch = command(
            self._menu_window_export, "按当前波形视野批量导出…", self._export_current_view_window_batch
        )
        self._menu_export_ab_batch = command(
            self._menu_window_export, "按 A/B 游标区间批量导出…", self._export_ab_window_batch
        )
        export_menu.addSeparator()
        export_menu.addAction(self.act_export_html)
        export_menu.addSeparator()
        self._menu_png_export = export_menu.addMenu("PNG 截图")
        self._menu_png_export.addAction(ws._act_png)
        self._menu_png_export.addAction(ws._act_copy_img)
        self._menu_plot_exports = [ws._act_csv, ws._act_png, ws._act_copy_img]

        # ---- 6. 视图 ----
        view_menu = bar.addMenu("视图")
        self._top_menu_view = view_menu
        workspace_group = QActionGroup(self)
        self._menu_workspaces = {
            "preview": choice(view_menu, workspace_group, "波形分析", lambda: self.switch_workspace("preview"),
                              ("Ctrl+1", "Alt+1")),
            "convert": choice(view_menu, workspace_group, "批量导出", lambda: self.switch_workspace("convert"),
                              ("Ctrl+2", "Alt+2")),
        }
        view_menu.addSeparator()

        self._menu_tabs = view_menu.addMenu("标签页")
        self._menu_new_tab = command(
            self._menu_tabs, "新建视图标签页", self._shortcut_new_view_tab, ("Ctrl+T",), icon_name="plus"
        )
        self._menu_dup_tab = command(
            self._menu_tabs, "复制当前标签页", lambda: self.duplicate_view_tab(self._active_tab_index)
        )
        self._menu_close_tab = command(
            self._menu_tabs, "关闭当前标签页", self._shortcut_close_view_tab, ("Ctrl+W",)
        )
        self._menu_tabs.addSeparator()
        self._menu_next_tab = command(
            self._menu_tabs, "下一个标签页", self._on_ctrl_tab_shortcut, ("Ctrl+Tab",)
        )
        self._menu_prev_tab = command(
            self._menu_tabs, "上一个标签页", self._on_ctrl_shift_tab_shortcut, ("Ctrl+Shift+Tab",)
        )

        self._menu_layout = view_menu.addMenu("波形布局")
        layout_group = QActionGroup(self)
        self._menu_layout_modes = {
            mode: choice(self._menu_layout, layout_group, label, lambda m=mode: ws.apply_mode(m))
            for label, mode in (("车道", "lanes"), ("同单位", "unit_lanes"),
                                ("叠加多轴", "multi_axis"), ("单轴", "single_axis"))
        }
        self._menu_layout_modes["xy"] = choice(
            self._menu_layout, layout_group, "X-Y 关系图", lambda: ws.set_x_mode("xy")
        )
        self._menu_layout.addSeparator()
        self._menu_layout.addAction(ws._act_fit_all_m)
        self._menu_layout.addAction(ws._act_fit_x_m)
        self._menu_layout.addAction(ws._act_fit_y_m)
        self._menu_layout.addSeparator()
        self._menu_zoom_undo = command(
            self._menu_layout, "撤销缩放", ws.btn_undo.click,
            icon_name="undo", display_only_shortcut="Ctrl+Z",
        )
        self._menu_zoom_redo = command(
            self._menu_layout, "重做缩放", ws.btn_redo.click,
            icon_name="redo", display_only_shortcut="Ctrl+Y",
        )
        self._menu_equal_lanes = command(
            self._menu_layout, "恢复等高泳道", ws._on_reset_lane_heights
        )

        self._menu_panels = view_menu.addMenu("面板显示")
        self._menu_sidebar = command(
            self._menu_panels, "左侧数据源栏", self._toggle_preview_sidebar, ("Ctrl+B",)
        )
        self._menu_sidebar.setCheckable(True)
        self._menu_legend = command(
            self._menu_panels, "右侧属性与图例栏", ws.btn_legend.click
        )
        self._menu_legend.setCheckable(True)
        self._menu_live_readouts = command(
            self._menu_panels, "实时读数栏",
            lambda: ws.set_live_readouts_expanded(not ws.is_live_readouts_expanded()),
        )
        self._menu_live_readouts.setCheckable(True)
        self._menu_minimap = command(
            self._menu_panels, "底部概览缩略条",
            lambda: ws.set_minimap_visible(not ws.is_minimap_visible()),
        )
        self._menu_minimap.setCheckable(True)
        self._menu_panels.addSeparator()
        self._menu_popout_legend = command(
            self._menu_panels, "弹出独立图例浮窗", self._toggle_popout_legend_from_menu,
            icon_name="popout",
        )
        self._menu_popout_legend.setCheckable(True)
        self._menu_popout_axis = command(
            self._menu_panels, "弹出坐标轴与视图浮窗", self._toggle_popout_axis_from_menu,
            icon_name="popout",
        )
        self._menu_popout_axis.setCheckable(True)
        self._menu_panels.addSeparator()
        self._menu_maximize = command(
            self._menu_panels, "最大化波形画布", self._toggle_plot_maximize,
            display_only_shortcut="M",
        )
        self._menu_maximize.setCheckable(True)

        view_menu.addSeparator()
        theme_menu = view_menu.addMenu("外观主题")
        self._menu_theme_sub = theme_menu
        theme_group = QActionGroup(self)
        self._menu_themes = {
            mode: choice(theme_menu, theme_group, label, lambda m=mode: self.set_theme_mode(m))
            for label, mode in (("浅色主题", theme_tokens.LIGHT_MODE), ("深色主题", theme_tokens.DARK_MODE))
        }

        # ---- 7. 工具 ----
        tools_menu = bar.addMenu("工具")
        self._top_menu_tools = tools_menu
        tools_menu.addAction(self.act_settings)
        tools_menu.addSeparator()
        self._menu_language = tools_menu.addMenu("语言")
        lang_group = QActionGroup(self)
        self._menu_languages = {
            "auto": choice(self._menu_language, lang_group, "跟随系统", lambda: self.set_language_mode("auto")),
            "zh": choice(self._menu_language, lang_group, "简体中文", lambda: self.set_language_mode("zh"), i18n_skip=True),
            "en": choice(self._menu_language, lang_group, "English", lambda: self.set_language_mode("en"), i18n_skip=True),
        }
        self._menu_cache = tools_menu.addMenu("缓存管理")
        self._menu_cache_usage = self._menu_cache.addAction("缓存占用：—")
        self._menu_cache_usage.setEnabled(False)
        self._menu_cache.addSeparator()
        self._menu_clear_cache = command(
            self._menu_cache, "清理预览缓存", self._on_settings_clear_cache, icon_name="trash"
        )
        command(self._menu_cache, "缓存目录与上限设置…", self.open_settings_dialog, icon_name="gear")

        self._menu_diagnostics = tools_menu.addMenu("日志与诊断")
        self._menu_diagnostics.addAction(self.act_open_logs)
        command(self._menu_diagnostics, "打开配置目录", self.open_config_dir, icon_name="folder-open")
        self._menu_diagnostics.addSeparator()
        command(self._menu_diagnostics, "复制诊断信息", self._on_copy_diagnostics)

        # ---- 8. 帮助 ----
        help_menu = bar.addMenu("帮助")
        self._top_menu_help = help_menu
        self._menu_shortcuts = command(help_menu, "快捷键速查…", self.open_shortcuts_dialog, ("F1", "Ctrl+/"))
        help_menu.addSeparator()
        self._menu_check_updates = command(help_menu, "检查更新…", self.check_for_updates)
        command(help_menu, "GitHub 项目主页 ↗", self._on_open_github, icon_name="link")
        help_menu.addSeparator()
        self._menu_about = command(help_menu, "关于 Fast BLF Converter…", self.open_about_dialog)

        for menu in (
            file_menu, self._preset_menu, self._menu_quick_presets, self._menu_manage_presets,
            data_menu, self._menu_signal_filter, selection_menu,
            analysis_menu, self._menu_computed_sub, self._menu_computed_list,
            self._menu_measurement, self._menu_ref_lines_sub,
            export_menu, self._menu_window_export, self._menu_png_export,
            view_menu, self._menu_tabs, self._menu_layout, self._menu_panels, theme_menu,
            tools_menu, self._menu_language, self._menu_cache, self._menu_diagnostics,
            help_menu, ws._export_menu,
        ):
            menu.aboutToShow.connect(self._sync_command_menu_state)
            for act in menu.actions():
                if not act.shortcut().isEmpty():
                    act.setShortcutVisibleInContextMenu(True)

    def _shortcut_new_view_tab(self) -> None:
        if self._workspace_mode == "preview":
            self.create_view_tab()

    def _shortcut_close_view_tab(self) -> None:
        if self._workspace_mode == "preview" and len(self._view_tabs) > 1:
            self.close_view_tab(self._active_tab_index)

    def _toggle_popout_legend_from_menu(self) -> None:
        ws = self.preview_workspace
        if ws.legend_popover.isVisible():
            ws.legend_popover.hide()
        else:
            ws.popout_legend_panel()

    def _toggle_popout_axis_from_menu(self) -> None:
        ws = self.preview_workspace
        if ws.view_popover.isVisible():
            ws.view_popover.hide()
        else:
            ws.popout_axis_panel()

    def _export_current_view_window_batch(self) -> None:
        if not self.preview_workspace.has_data():
            self._notify("请先在波形视图加载数据后再填入视窗范围", level="info", toast=True, duration_ms=2600)
            return
        self._fill_time_range_from_view()
        self.switch_workspace("convert")

    def _export_ab_window_batch(self) -> None:
        canvas = self.preview_workspace.canvas
        if not self.preview_workspace.has_data() or getattr(canvas, "_cursor_a", None) is None or getattr(canvas, "_cursor_b", None) is None:
            self._notify("请先在波形视图开启并放置 A/B 双游标", level="info", toast=True, duration_ms=2600)
            return
        self._fill_time_range_from_ab()
        self.switch_workspace("convert")

    def build_signal_stats_dialog(self) -> SignalStatsDialog:
        ws = self.preview_workspace
        rows = ws.signal_stats_rows()
        win_lbl = ws.canvas.window_label() if hasattr(ws.canvas, "window_label") else ""
        return SignalStatsDialog(rows, window_label=win_lbl, parent=self)

    def open_signal_stats_dialog(self) -> None:
        """打开信号统计汇总弹窗（复用波形画布已计算统计值）。"""
        if not self.preview_workspace.has_data():
            self._notify("请先加载波形数据后再查看统计分析", level="info", toast=True)
            return
        if self.quiet_dialogs:
            return
        dlg = self.build_signal_stats_dialog()
        try:
            dlg.exec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    def _build_about_info(self) -> dict:
        py_ver = sys.version.split()[0]
        try:
            import PySide6 as _ps6
            qt_ver = getattr(_ps6, "__version__", "—")
        except Exception:  # noqa: BLE001
            qt_ver = "—"
        kernel_ver = core.version() if (KERNEL_READY and core is not None) else "—"
        return {
            "version": app_version(),
            "kernel_version": kernel_ver,
            "kernel_ready": bool(KERNEL_READY),
            "python_version": py_ver,
            "qt_version": qt_ver,
            "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "github_url": GITHUB_REPO_URL,
        }

    def build_about_dialog(self) -> AboutDialog:
        return AboutDialog(
            self._build_about_info(),
            on_copy_diagnostics=self._on_copy_diagnostics,
            on_open_github=self._on_open_github,
            on_check_updates=self.check_for_updates,
            parent=self,
        )

    def open_about_dialog(self) -> None:
        """打开关于软件弹窗。"""
        if self.quiet_dialogs:
            return
        dlg = self.build_about_dialog()
        try:
            dlg.exec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    def _rebuild_quick_presets_submenu(self) -> None:
        menu = getattr(self, "_menu_quick_presets", None)
        if menu is None:
            return
        menu.clear()
        try:
            presets, _skipped = preset_store.scan_presets()
        except Exception:  # noqa: BLE001
            presets = []
        if not presets:
            empty = menu.addAction(i18n.tr("（暂无已保存配置）"))
            empty.setEnabled(False)
            return
        for preset in presets[:18]:
            act = menu.addAction(preset.name)
            act.setProperty("i18nSkip", True)
            act.setCheckable(True)
            act.setChecked(preset.name == self.current_preset_name)
            act.triggered.connect(lambda _c=False, p=preset: self.apply_preset(p))

    def _rebuild_computed_signals_submenu(self) -> None:
        menu = getattr(self, "_menu_computed_list", None)
        if menu is None:
            return
        menu.clear()
        specs = self.preview_workspace.computed_specs() if hasattr(self, "preview_workspace") else []
        if not specs:
            empty = menu.addAction(i18n.tr("（暂无计算信号）"))
            empty.setEnabled(False)
            return
        for spec in specs:
            label = f"ƒ {spec.name}" + (f" [{spec.unit}]" if spec.unit else "")
            act = menu.addAction(label)
            act.setProperty("i18nSkip", True)
            act.triggered.connect(
                lambda _c=False, k=spec.key: self._open_computed_signal_dialog(existing_key=k)
            )

    def _remove_active_workspace_files(self) -> None:
        if self._workspace_mode == "preview":
            self._remove_selected_preview_blf()
        else:
            self.remove_selected_files()

    def _start_export_from_menu(self) -> None:
        self.switch_workspace("convert")
        self.start_convert()

    def _sync_command_menu_state(self) -> None:
        """菜单打开时从当前工作区取选中、任务和可用状态。"""
        ws = self.preview_workspace
        preview = self._workspace_mode == "preview"
        locked = self._is_export_or_preview_busy()
        selected_files = self.blf_side_list.selectedItems() if preview else self.file_tree.selectedItems()
        self._menu_remove_file.setEnabled(bool(selected_files) and not locked)
        self._menu_clear_files.setEnabled(self.btn_blf_side_clear.isEnabled())
        self._sync_blf_more_menu_state()

        # 配置快速加载子菜单
        self._rebuild_quick_presets_submenu()

        # 数据菜单状态
        self._menu_add_dbc.setEnabled(self.preview_btn_add_dbc.isEnabled())
        for action, button, running, start, stop in (
            (self._menu_parse_blf, self.btn_blf_parse_toggle, self._is_blf_scanning(),
             "解析 BLF 文件", "停止解析 BLF"),
            (self._menu_parse_dbc, self.preview_btn_rescan, self._is_dbc_parsing(),
             "解析 DBC 信号", "停止解析 DBC"),
        ):
            title = stop if running else start
            action.setProperty("_i18n_text", title)
            action.setText(i18n.tr(title))
            action.setEnabled(button.isEnabled())
        cur_filter = self.signal_proxy.filter_mode
        for mode, act in self._menu_dbc_filters.items():
            act.setChecked(mode is cur_filter)

        # 分析菜单状态
        self._menu_computed.setEnabled(bool(self._sig_item_by_key) and not locked)
        self._rebuild_computed_signals_submenu()
        self._menu_quick_add.setEnabled(preview and ws.has_data() and not locked)
        plot_ready = preview and ws.has_data() and not locked
        self._menu_measurement.setEnabled(plot_ready)
        self._menu_single_cursor.setChecked(ws.btn_single_cursor.isChecked())
        self._menu_ab_cursor.setChecked(ws.btn_ab.isChecked())
        self._menu_clear_cursors.setEnabled(plot_ready and ws.has_active_cursors())
        self._menu_stats.setEnabled(ws.has_data() and not locked)
        self._menu_ref_lines_sub.setEnabled(plot_ready)
        self._menu_ref_lines_clear.setEnabled(plot_ready and bool(ws.canvas.reference_lines()))
        self._menu_cancel_task.setEnabled(self.btn_cancel_task.isEnabled() and self._is_busy())

        # 导出菜单状态
        self._menu_start_export.setEnabled(self.act_preview.isEnabled())
        self._menu_open_output.setEnabled(bool(self._last_output_path and os.path.exists(self._last_output_path)))
        for action in self._menu_plot_exports:
            action.setEnabled(plot_ready)
        self._menu_export_view_batch.setEnabled(ws.has_data() and not locked)
        ab_ready = bool(
            ws.has_data()
            and getattr(ws.canvas, "_cursor_a", None) is not None
            and getattr(ws.canvas, "_cursor_b", None) is not None
            and not locked
        )
        self._menu_export_ab_batch.setEnabled(ab_ready)

        # 视图菜单状态
        self._sync_workspace_menu_state()
        self._menu_tabs.setEnabled(preview)
        self._menu_dup_tab.setEnabled(preview)
        self._menu_close_tab.setEnabled(preview and len(self._view_tabs) > 1)
        self._menu_next_tab.setEnabled(preview and len(self._view_tabs) > 1)
        self._menu_prev_tab.setEnabled(preview and len(self._view_tabs) > 1)

        self._menu_layout.setEnabled(preview)
        layout = "xy" if ws.x_mode() == "xy" else ws.canvas.mode
        for mode, action in self._menu_layout_modes.items():
            action.setChecked(mode == layout)
        self._menu_zoom_undo.setEnabled(plot_ready and ws.btn_undo.isEnabled())
        self._menu_zoom_redo.setEnabled(plot_ready and ws.btn_redo.isEnabled())
        self._menu_equal_lanes.setEnabled(
            plot_ready and ws.x_mode() == "time" and ws.canvas.has_custom_lane_heights()
        )

        self._menu_legend.setEnabled(preview)
        self._menu_legend.setChecked(ws.btn_legend.isChecked())
        self._menu_live_readouts.setEnabled(plot_ready)
        self._menu_live_readouts.setChecked(ws.is_live_readouts_expanded())
        self._menu_minimap.setEnabled(plot_ready)
        self._menu_minimap.setChecked(ws.is_minimap_visible())
        self._menu_popout_legend.setEnabled(preview)
        self._menu_popout_legend.setChecked(ws.legend_popover.isVisible())
        self._menu_popout_axis.setEnabled(preview)
        self._menu_popout_axis.setChecked(ws.view_popover.isVisible())
        self._menu_maximize.setEnabled(preview)
        self._menu_maximize.setChecked(self._plot_maximized)
        self._menu_themes[theme_tokens.get_mode()].setChecked(True)

        # 工具与帮助菜单状态
        pref_lang = i18n.get_language_pref()
        for key, act in self._menu_languages.items():
            act.setChecked(key == pref_lang)
        try:
            raw_dir = self.preview_cache_dir or None
            total_bytes, count = preset_store.cache_dir_usage(raw_dir)
            zh_usage = f"缓存占用：{human_size(total_bytes)}（{count} 个目录）"
            self._menu_cache_usage.setProperty("_i18n_text", zh_usage)
            self._menu_cache_usage.setText(i18n.tr(zh_usage))
            self._menu_clear_cache.setEnabled(count > 0 and not locked)
        except Exception:  # noqa: BLE001
            pass
        self._menu_check_updates.setEnabled(not (self._update_worker and self._update_worker.isRunning()))

    def _sync_workspace_menu_state(self) -> None:
        if hasattr(self, "_menu_workspaces"):
            self._menu_workspaces[self._workspace_mode].setChecked(True)
            self._menu_sidebar.setEnabled(self._workspace_mode == "preview")
            self._menu_sidebar.setChecked(self._preview_sidebar_open)

    def _build_compat_mirrors(self) -> None:
        """隐藏同步镜像控件：保留全部自检与回归契约，同时界面零底栏、零持久化进度卡片。"""
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("progressBar")
        tune(self.progress_bar, range=(0, 100), value=0, textVisible=False)
        self.progress_bar.hide()

        self.lbl_progress_status = QLabel(PROGRESS_IDLE_TEXT, self)
        self.lbl_progress_status.setObjectName("progressStatus")
        self.lbl_progress_status.hide()

        self.lbl_progress_meta = QLabel(PROGRESS_IDLE_META, self)
        self.lbl_progress_meta.setObjectName("progressMeta")
        self.lbl_progress_meta.hide()

        self.lbl_status = QLabel("就绪", self)
        self.lbl_status.setObjectName("statusPrimary")
        self.lbl_status.hide()

        self.dbc_label = QLabel("DBC：未绑定", self)
        self.dbc_label.setObjectName("dbcPill")
        self.dbc_label.setProperty("bound", False)
        self.dbc_label.hide()

        self.btn_parse = QPushButton("解析信号", self)
        self.btn_parse.hide()

        self.btn_open_output = QPushButton("打开输出目录", self)
        self.btn_open_output.hide()
        self.btn_open_output.clicked.connect(self._open_last_output)

    def _build_signal_tree_shared(self) -> None:
        """创建共享的四级信号树模型与视图（在预览侧栏与转换中央工作区之间 Magic Move 复挂）。"""
        self.signal_model = QStandardItemModel(0, 1, self)
        self.signal_model.setHeaderData(0, Qt.Orientation.Horizontal, "通道 / DBC / 报文 / 信号")
        self.signal_proxy = SignalFilterProxy(self)
        self.signal_proxy.setSourceModel(self.signal_model)
        self.signal_view = SignalTreeView(self)
        self.signal_view.setObjectName("sharedSignalTree")
        self.signal_view.setModel(self.signal_proxy)
        self.signal_view.expanded.connect(self._on_dbc_tree_expansion_changed)
        self.signal_view.collapsed.connect(self._on_dbc_tree_expansion_changed)
        self._dbc_expand_state_timer = QTimer(self)
        self._dbc_expand_state_timer.setSingleShot(True)
        self._dbc_expand_state_timer.timeout.connect(self._update_dbc_expand_button)
        self.signal_delegate = CheckStateDelegate(self.signal_view)
        self.signal_view.setItemDelegate(self.signal_delegate)
        self.signal_view.setHeaderHidden(True)
        tune(self.signal_view, alternatingRowColors=True, uniformRowHeights=True, indentation=18,
             editTriggers=QAbstractItemView.EditTrigger.NoEditTriggers,
             selectionMode=QAbstractItemView.SelectionMode.ExtendedSelection,
             contextMenuPolicy=Qt.ContextMenuPolicy.CustomContextMenu)
        self.signal_view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

    def _build_global_top_bar(self, parent: QWidget) -> QFrame:
        """工作区快捷工具栏：数据源、当前预设、多视图标签、模式切换与主要操作。"""
        bar = QFrame(parent)
        bar.setObjectName("globalTopBar")
        bar.setFixedHeight(self._TOP_BAR_HEIGHT)
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(8)

        self.brand_mark = QLabel("FBC", bar)
        self.brand_mark.setObjectName("brandMark")
        self.brand_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.brand_mark.setFixedSize(26, 26)
        self.brand_mark.setToolTip("Fast BLF Converter")
        row.addWidget(self.brand_mark, 0)

        self.btn_source_pill = QToolButton(bar)
        self.btn_source_pill.setObjectName("sidebarToggleBtn")
        self.btn_source_pill.setIcon(
            ui_icons.icon("panel-left-filled" if self._preview_sidebar_open else "panel-left", size=16)
        )
        self.btn_source_pill.setIconSize(QSize(16, 16))
        self.btn_source_pill.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_source_pill.setCheckable(True)
        self.btn_source_pill.setChecked(self._preview_sidebar_open)
        self.btn_source_pill.setText("数据源")
        self.btn_source_pill.setFixedSize(28, 28)
        self.btn_source_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_source_pill.setToolTip("展开或收起数据源与信号库（Ctrl+B / Ctrl+K）")
        row.addWidget(self.btn_source_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.lbl_convert_title = QLabel("批量导出", bar)
        self.lbl_convert_title.setObjectName("panelTitle")
        self.lbl_convert_title.setVisible(False)
        row.addWidget(self.lbl_convert_title, 0)

        self.lbl_session = QLabel("未载入文件", bar)
        self.lbl_session.setObjectName("sessionLabel")
        self.lbl_session.setVisible(False)

        self.btn_presets = QToolButton(bar)
        self.btn_presets.setObjectName("presetPill")
        self.btn_presets.setText("配置 ▾")
        self.btn_presets.setIcon(ui_icons.icon("bookmark", size=14))
        self.btn_presets.setIconSize(QSize(14, 14))
        self.btn_presets.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_presets.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_presets.setMenu(self._preset_menu)
        self.btn_presets.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_presets.setFixedHeight(28)
        self.btn_presets.setVisible(False)
        self.btn_presets.setToolTip("保存 / 加载 / 导入 / 导出 / 删除配置预设")
        row.addWidget(self.btn_presets, 0, Qt.AlignmentFlag.AlignVCenter)

        self._topbar_tabs_sep = QFrame(bar)
        self._topbar_tabs_sep.setObjectName("topBarDivider")
        self._topbar_tabs_sep.setFixedSize(1, 16)
        row.addWidget(self._topbar_tabs_sep, 0)

        # 多视图标签宿主（预览态直接挂载 ViewTabStrip，消除第二行顶栏）
        self._topbar_tabs_host = QWidget(bar)
        self._topbar_tabs_host.setStyleSheet("background: transparent;")
        self._topbar_tabs_layout = QHBoxLayout(self._topbar_tabs_host)
        self._topbar_tabs_layout.setContentsMargins(0, 0, 0, 0)
        self._topbar_tabs_layout.setSpacing(0)
        row.addWidget(self._topbar_tabs_host, 0)

        row.addStretch(1)

        self.mode_switch = ui_kit.ModeSwitch([("preview", "波形"), ("convert", "批量导出")], bar)
        self.mode_switch.setObjectName("modeSwitch")
        self.mode_switch.set_current_key(self._workspace_mode, animate=False, emit=False)
        row.addWidget(self.mode_switch, 0)

        # 波形模式右上主出口宿主（挂载「更新」「中止」「导出 ▾」）
        self._topbar_preview_actions = QWidget(bar)
        self._topbar_preview_actions.setStyleSheet("background: transparent;")
        self._topbar_preview_actions_layout = QHBoxLayout(self._topbar_preview_actions)
        self._topbar_preview_actions_layout.setContentsMargins(0, 0, 0, 0)
        self._topbar_preview_actions_layout.setSpacing(6)
        self._topbar_preview_actions_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._topbar_preview_actions, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_update_badge = QToolButton(bar)
        self.btn_update_badge.setObjectName("updateBadgePill")
        self.btn_update_badge.setText("● 新版本")
        self.btn_update_badge.setFixedHeight(24)
        self.btn_update_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_badge.setToolTip("发现新版本，点击查看更新说明与下载")
        self.btn_update_badge.setVisible(False)
        row.addWidget(self.btn_update_badge, 0)

        # 快捷键速查按钮保留兼容引用（已归入设置抽屉与 F1 / Ctrl+/，顶栏保持极简）
        self.btn_shortcuts = QToolButton(bar)
        self.btn_shortcuts.setObjectName("topIconBtn")
        self.btn_shortcuts.setText("?")
        self.btn_shortcuts.setFixedSize(28, 28)
        self.btn_shortcuts.setVisible(False)

        self.btn_theme = QToolButton(bar)
        self.btn_theme.setObjectName("themeToggle")
        self.btn_theme.setIconSize(QSize(15, 15))
        self.btn_theme.setFixedSize(28, 28)
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sync_theme_button()
        self.btn_theme.hide()

        self.btn_settings = QToolButton(bar)
        self.btn_settings.setObjectName("topIconBtn")
        self.btn_settings.setIcon(ui_icons.icon("gear", size=15))
        self.btn_settings.setIconSize(QSize(15, 15))
        self.btn_settings.setFixedSize(28, 28)
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_settings_tooltip()
        row.addWidget(self.btn_settings, 0)

        self.global_top_bar = bar
        return bar

    def _build_central(self) -> None:
        central = QWidget(self)
        central.setObjectName("mainCentral")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_global_top_bar(central), 0)

        # 不拆表且未选重采样时的轻量顶部警告条：默认隐藏（占 0px），放在主容器直属子级，
        # 确保无论当前在预览还是转换模式，`lbl_merge_warning.isVisibleTo(win)` 都准确反映状态。
        self.lbl_merge_warning = QLabel(WARN_MERGE_HINT, central)
        tune(self.lbl_merge_warning, objectName="warnHint", wordWrap=True, visible=False)
        self.lbl_merge_warning.setContentsMargins(14, 6, 14, 6)
        root.addWidget(self.lbl_merge_warning, 0)

        # 工作区宿主（MagicMoveOverlay 附着其上）
        self.workspace_host = QWidget(central)
        self.workspace_host.setObjectName("workspaceHost")
        host_layout = QVBoxLayout(self.workspace_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)

        self.workspace_stack = QStackedWidget(self.workspace_host)
        self.workspace_stack.setObjectName("workspaceStack")
        self.preview_page = self._build_preview_page(self.workspace_stack)
        self.convert_page = self._build_convert_page(self.workspace_stack)
        self.workspace_stack.addWidget(self.preview_page)
        self.workspace_stack.addWidget(self.convert_page)
        host_layout.addWidget(self.workspace_stack, 1)

        # v1.0：将多视图标签栏与波形主动作（更新 / 中止 / 导出 ▾）复挂进顶部唯一 46px 单行栏
        self._mount_preview_controls_into_topbar()

        root.addWidget(self.workspace_host, 1)
        self.setCentralWidget(central)

    def _mount_preview_controls_into_topbar(self) -> None:
        ws = self.preview_workspace
        ws.tab_strip.setParent(self._topbar_tabs_host)
        self._topbar_tabs_layout.addWidget(ws.tab_strip, 0)
        ws.tab_strip.setVisible(True)

        ws.btn_start_preview.setParent(self._topbar_preview_actions)
        ws.btn_start_preview.setFixedHeight(28)
        ws.btn_start_preview.setMinimumWidth(84)
        self._topbar_preview_actions_layout.addWidget(ws.btn_start_preview, 0, Qt.AlignmentFlag.AlignVCenter)

        ws.btn_cancel_preview.setParent(self._topbar_preview_actions)
        ws.btn_cancel_preview.setFixedSize(28, 28)
        self._topbar_preview_actions_layout.addWidget(ws.btn_cancel_preview, 0, Qt.AlignmentFlag.AlignVCenter)

        ws.btn_export.setParent(self._topbar_preview_actions)
        ws.btn_export.setObjectName("topExportBtn")
        ws.btn_export.setFixedHeight(28)
        self._topbar_preview_actions_layout.addWidget(ws.btn_export, 0, Qt.AlignmentFlag.AlignVCenter)

        ws.btn_legend.setParent(self._topbar_preview_actions)
        ws.btn_legend.setFixedSize(28, 28)
        self._topbar_preview_actions_layout.addWidget(ws.btn_legend, 0, Qt.AlignmentFlag.AlignVCenter)

    def _build_preview_page(self, parent: QWidget) -> QWidget:
        """预览工作区：左右可拖拽分栏；左侧为 BLF 文件 / DBC 信号 / 已选信号 三段可拖拽竖分栏。"""
        page = QWidget(parent)
        page.setObjectName("previewPage")
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self.preview_splitter = QSplitter(Qt.Orientation.Horizontal, page)
        self.preview_splitter.setObjectName("previewSplitter")
        self.preview_splitter.setChildrenCollapsible(False)
        self.preview_splitter.setHandleWidth(5)

        # ---- 左侧边栏：支持整体横向拖拽调宽 + 内部三段纵向拖拽调高 ----
        self.preview_sidebar = QFrame(self.preview_splitter)
        self.preview_sidebar.setObjectName("previewSidebar")
        self.preview_sidebar.setMinimumWidth(220)
        self.preview_sidebar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.preview_sidebar.installEventFilter(self)
        side_outer = QVBoxLayout(self.preview_sidebar)
        side_outer.setContentsMargins(0, 0, 0, 0)
        side_outer.setSpacing(0)
        self._preview_sidebar_layout = side_outer

        self.preview_sidebar_splitter = QSplitter(Qt.Orientation.Vertical, self.preview_sidebar)
        self.preview_sidebar_splitter.setObjectName("previewSidebarSplitter")
        self.preview_sidebar_splitter.setChildrenCollapsible(False)
        self.preview_sidebar_splitter.setHandleWidth(5)

        # ---- 栏 1：BLF 文件（与 DBC 信号栏平级，默认展开，支持点击标题栏折叠/展开） ----
        self.blf_panel = QFrame(self.preview_sidebar_splitter)
        self.blf_panel.setObjectName("previewBlfPanel")
        self.blf_panel.setMinimumHeight(self._sidebar_min_heights["blf"])
        blf_v = QVBoxLayout(self.blf_panel)
        blf_v.setContentsMargins(0, 0, 0, 0)
        blf_v.setSpacing(0)

        blf_head = QFrame(self.blf_panel)
        blf_head.setObjectName("sidebarSectionHeader")
        blf_head.setFixedHeight(34)
        bh_row = QHBoxLayout(blf_head)
        bh_row.setContentsMargins(6, 0, 6, 0)
        bh_row.setSpacing(4)

        self.btn_blf_collapse = QToolButton(blf_head)
        self.btn_blf_collapse.setObjectName("sectionCollapseBtn")
        self.btn_blf_collapse.setText("BLF 文件")
        self.btn_blf_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_blf_collapse.setIconSize(QSize(15, 15))
        self.btn_blf_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_blf_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_blf_collapse.setToolTip("点击折叠或展开「BLF 文件」栏")
        bh_row.addWidget(self.btn_blf_collapse, 0)

        self.lbl_blf_side_badge = QLabel("0", blf_head)
        self.lbl_blf_side_badge.setObjectName("panelSubtleBadge")
        bh_row.addWidget(self.lbl_blf_side_badge, 0)

        bh_row.addStretch(1)

        self.btn_blf_accordion_add = QPushButton("+ 添加", blf_head)
        self.btn_blf_accordion_add.setObjectName("blfPrimaryAddBtn")
        self.btn_blf_accordion_add.setIcon(ui_icons.icon("folder-plus", size=13))
        self.btn_blf_accordion_add.setIconSize(QSize(13, 13))
        self.btn_blf_accordion_add.setFixedHeight(26)
        self.btn_blf_accordion_add.setMinimumWidth(0)
        self.btn_blf_accordion_add.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn_blf_accordion_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_blf_accordion_add.setToolTip("选择多个 .blf 文件加入队列（Ctrl+O），或直接拖入窗口")
        bh_row.addWidget(self.btn_blf_accordion_add, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_blf_parse_toggle = QToolButton(blf_head)
        self.btn_blf_parse_toggle.setObjectName("parseToggleBtn")
        self.btn_blf_parse_toggle.setIcon(ui_icons.icon("play", size=14, color=theme_tokens.current().accent))
        self.btn_blf_parse_toggle.setIconSize(QSize(14, 14))
        self.btn_blf_parse_toggle.setFixedSize(26, 26)
        self.btn_blf_parse_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_blf_parse_toggle.setToolTip("开始解析 BLF 文件（手动触发，可与 DBC 并行）")
        self.btn_blf_parse_toggle.setEnabled(False)
        bh_row.addWidget(self.btn_blf_parse_toggle, 0)

        self._blf_sort_menu = QMenu(self)
        for s_lbl, s_key in BLF_SORT_MODES:
            act = self._blf_sort_menu.addAction(s_lbl)
            act.setCheckable(True)
            act.setChecked(s_key == self._blf_sort_mode)
            act.triggered.connect(lambda _c=False, m=s_key: self.sort_blf_files(m, notify=True))
            self._blf_sort_actions.append((act, s_key))

        # 将次级操作（排序 / 移除选中 / 清空）归组至「···」菜单，给「+ 添加」和图钉按钮留出充足呼吸空间
        self._blf_more_menu = QMenu(self)
        self._blf_more_menu.addMenu(self._blf_sort_menu)
        self._blf_sort_menu.setTitle("排序方式")
        self._blf_more_menu.addSeparator()
        self._act_blf_more_remove = self._blf_more_menu.addAction("移除选中文件")
        self._act_blf_more_remove.triggered.connect(self._remove_selected_preview_blf)
        self._act_blf_more_clear = self._blf_more_menu.addAction("清空全部文件")
        self._act_blf_more_clear.triggered.connect(self.clear_files)
        self._blf_more_menu.aboutToShow.connect(self._sync_blf_more_menu_state)

        self.btn_blf_more = QToolButton(blf_head)
        self.btn_blf_more.setObjectName("panelActionBtn")
        self.btn_blf_more.setIcon(ui_icons.icon("more", size=14))
        self.btn_blf_more.setIconSize(QSize(14, 14))
        self.btn_blf_more.setFixedSize(26, 26)
        self.btn_blf_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_blf_more.setMenu(self._blf_more_menu)
        self.btn_blf_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_blf_more.setToolTip("排序、移除选中或清空 BLF 文件")
        bh_row.addWidget(self.btn_blf_more, 0)

        # 保留原有按钮对象（隐藏但保持信号与可用状态同步，确保测试与外部调用完全兼容）
        self.btn_blf_side_sort = QToolButton(blf_head)
        self.btn_blf_side_sort.setObjectName("panelActionBtn")
        self.btn_blf_side_sort.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_blf_side_sort.setMenu(self._blf_sort_menu)
        self.btn_blf_side_sort.setEnabled(False)
        self.btn_blf_side_sort.setVisible(False)

        self.btn_blf_side_remove = QToolButton(blf_head)
        self.btn_blf_side_remove.setObjectName("panelActionBtn")
        self.btn_blf_side_remove.setEnabled(False)
        self.btn_blf_side_remove.setVisible(False)

        self.btn_blf_side_clear = QToolButton(blf_head)
        self.btn_blf_side_clear.setObjectName("panelActionBtn")
        self.btn_blf_side_clear.setEnabled(False)
        self.btn_blf_side_clear.setVisible(False)

        # 图钉按钮：固定 / 取消固定左侧数据舱（纯图钉图标，无多余文字）
        self.btn_pin_sidebar = QToolButton(blf_head)
        self.btn_pin_sidebar.setObjectName("pinDrawerBtn")
        self.btn_pin_sidebar.setCheckable(True)
        self.btn_pin_sidebar.setChecked(self._sidebar_pinned)
        self.btn_pin_sidebar.setIcon(ui_icons.icon("pin-filled" if self._sidebar_pinned else "pin", size=14))
        self.btn_pin_sidebar.setIconSize(QSize(14, 14))
        self.btn_pin_sidebar.setFixedSize(26, 26)
        self.btn_pin_sidebar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pin_sidebar.setToolTip("固定或取消固定侧栏")
        bh_row.addWidget(self.btn_pin_sidebar, 0)
        blf_v.addWidget(blf_head, 0)

        self._blf_side_stack = QStackedWidget(self.blf_panel)
        self._blf_side_stack.setObjectName("previewBlfStack")

        # 空态页：大号虚线点击/拖拽添加区
        blf_empty_page = QWidget(self._blf_side_stack)
        blf_empty_lay = QVBoxLayout(blf_empty_page)
        blf_empty_lay.setContentsMargins(10, 8, 10, 8)
        blf_empty_lay.setSpacing(4)
        self.btn_blf_empty_add = QPushButton("+ 添加或拖入 .blf / .dat / .mf4 文件", blf_empty_page)
        self.btn_blf_empty_add.setObjectName("dashedAddButton")
        self.btn_blf_empty_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_blf_empty_add.setMinimumHeight(40)
        self.btn_blf_empty_add.setToolTip("点击选择 .blf / INCA .dat / .mdf / .mf4 文件，或直接拖拽文件/文件夹至此")
        blf_empty_lay.addWidget(self.btn_blf_empty_add, 1)
        self._blf_side_stack.addWidget(blf_empty_page)

        # 列表页：带每行 × 删除按钮、Delete 键与右键菜单的 BLF 文件列表
        self.blf_side_list = _PreviewBlfList(self._blf_side_stack)
        self._blf_side_stack.addWidget(self.blf_side_list)
        self._blf_side_stack.setCurrentIndex(0)
        blf_v.addWidget(self._blf_side_stack, 1)
        self.preview_sidebar_splitter.addWidget(self.blf_panel)

        # ---- 栏 2：其他数据（Excel / CSV 外部数据；与 BLF 文件、DBC 信号完全同级的可折叠分组） ----
        self.external_sources = external_data_panel.ExternalSourceManager()
        self.current_fbc_path: str | None = None
        self.external_side_panel = QFrame(self.preview_sidebar_splitter)
        self.external_side_panel.setObjectName("previewExternalPanel")
        self.external_side_panel.setMinimumHeight(self._sidebar_min_heights["other"])
        ext_v = QVBoxLayout(self.external_side_panel)
        ext_v.setContentsMargins(0, 0, 0, 0)
        ext_v.setSpacing(0)

        ext_head = QFrame(self.external_side_panel)
        ext_head.setObjectName("sidebarSectionHeader")
        ext_head.setFixedHeight(34)
        eh_row = QHBoxLayout(ext_head)
        eh_row.setContentsMargins(6, 0, 6, 0)
        eh_row.setSpacing(4)

        self.btn_external_collapse = QToolButton(ext_head)
        self.btn_external_collapse.setObjectName("sectionCollapseBtn")
        self.btn_external_collapse.setText("其他数据")
        self.btn_external_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_external_collapse.setIconSize(QSize(15, 15))
        self.btn_external_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_external_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_external_collapse.setToolTip("点击折叠或展开「其他数据」栏")
        eh_row.addWidget(self.btn_external_collapse, 0)

        self.lbl_external_side_badge = QLabel("0", ext_head)
        self.lbl_external_side_badge.setObjectName("panelSubtleBadge")
        eh_row.addWidget(self.lbl_external_side_badge, 0)

        eh_row.addStretch(1)

        self.btn_external_add = QPushButton("+ 添加", ext_head)
        self.btn_external_add.setObjectName("blfPrimaryAddBtn")
        self.btn_external_add.setIcon(ui_icons.icon("folder-plus", size=13))
        self.btn_external_add.setIconSize(QSize(13, 13))
        self.btn_external_add.setFixedHeight(26)
        self.btn_external_add.setMinimumWidth(0)
        self.btn_external_add.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn_external_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_external_add.setToolTip("添加 Excel (.xlsx) 或 CSV 数据文件")
        eh_row.addWidget(self.btn_external_add, 0, Qt.AlignmentFlag.AlignVCenter)

        # 一键全部折叠 / 展开“子项”（各文件的信号清单）——与 DBC 栏同一工厂、同一尺寸与位置
        self.btn_external_expand = sidebar_tree_toggle.make_expand_toggle(ext_head)
        eh_row.addWidget(self.btn_external_expand, 0)

        self.btn_external_more = QToolButton(ext_head)
        self.btn_external_more.setObjectName("panelActionBtn")
        self.btn_external_more.setIcon(ui_icons.icon("more", size=14))
        self.btn_external_more.setIconSize(QSize(14, 14))
        self.btn_external_more.setFixedSize(26, 26)
        self.btn_external_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_external_more.setToolTip("清空全部其他数据")
        eh_row.addWidget(self.btn_external_more, 0)
        self._external_more_menu = QMenu(self)
        self._act_external_clear = self._external_more_menu.addAction(
            ui_icons.icon("trash", size=13), "清空全部其他数据"
        )
        self._act_external_clear.triggered.connect(self.clear_external_sources)
        self.btn_external_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_external_more.setMenu(self._external_more_menu)
        ext_v.addWidget(ext_head, 0)

        self.external_scroll = QScrollArea(self.external_side_panel)
        self.external_scroll.setObjectName("externalDataScroll")
        self.external_scroll.setWidgetResizable(True)
        self.external_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.external_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.external_scroll.viewport().setAutoFillBackground(False)
        self.external_data_panel = external_data_panel.ExternalDataPanel(self.external_scroll)
        self.external_scroll.setWidget(self.external_data_panel)
        self.external_data_panel.add_external_requested.connect(self.add_external_data_dialog)
        self.external_data_panel.edit_recipe_requested.connect(self.edit_external_recipe)
        self.external_data_panel.adjust_offset_requested.connect(self.adjust_external_offset)
        self.external_data_panel.remove_source_requested.connect(self.remove_external_source)
        self.external_data_panel.signal_toggled.connect(self._on_external_panel_signal_toggled)
        self.external_data_panel.source_action_requested.connect(self._on_external_source_action)
        self.external_data_panel.reload_requested.connect(self.reload_external_source)
        self.external_data_panel.merge_requested.connect(self._on_external_merge_requested)
        self.external_data_panel.split_requested.connect(self.split_external_source)
        self.external_data_panel.remove_segment_requested.connect(self.remove_merged_segment)
        self.external_data_panel.count_changed.connect(self._on_external_source_count_changed)
        self.external_data_panel.expansion_changed.connect(self._on_external_expansion_changed)
        self.btn_external_expand.clicked.connect(self._toggle_external_all_expanded)
        ext_v.addWidget(self.external_scroll, 1)
        self.preview_sidebar_splitter.addWidget(self.external_side_panel)

        # ---- 栏 3：DBC 信号树（与 BLF 文件、其他数据栏平级，支持折叠、+DBC 快捷绑定、悬停通道拖入、双击/拖出信号） ----
        self.dbc_side_panel = QFrame(self.preview_sidebar_splitter)
        self.dbc_side_panel.setObjectName("previewDbcPanel")
        self.dbc_side_panel.setMinimumHeight(self._sidebar_min_heights["dbc"])
        dbc_v = QVBoxLayout(self.dbc_side_panel)
        dbc_v.setContentsMargins(0, 0, 0, 0)
        dbc_v.setSpacing(0)

        dbc_head = QFrame(self.dbc_side_panel)
        dbc_head.setObjectName("sidebarSectionHeader")
        dbc_head.setFixedHeight(34)
        dh_row = QHBoxLayout(dbc_head)
        dh_row.setContentsMargins(6, 0, 6, 0)
        dh_row.setSpacing(4)

        self.btn_dbc_collapse = QToolButton(dbc_head)
        self.btn_dbc_collapse.setObjectName("sectionCollapseBtn")
        self.btn_dbc_collapse.setText("DBC 信号")
        self.btn_dbc_collapse.setIcon(ui_icons.icon("chevron-down", size=15))
        self.btn_dbc_collapse.setIconSize(QSize(15, 15))
        self.btn_dbc_collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_dbc_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dbc_collapse.setToolTip("点击折叠或展开「DBC 信号」栏")
        dh_row.addWidget(self.btn_dbc_collapse, 0)

        self.lbl_dbc_side_badge = QLabel("0", dbc_head)
        self.lbl_dbc_side_badge.setObjectName("panelSubtleBadge")
        dh_row.addWidget(self.lbl_dbc_side_badge, 0)

        dh_row.addStretch(1)

        self.preview_btn_add_dbc = QPushButton("+ 添加 DBC", dbc_head)
        self.preview_btn_add_dbc.setObjectName("dbcQuickAddBtn")
        self.preview_btn_add_dbc.setIcon(ui_icons.icon("file-dbc", size=14))
        self.preview_btn_add_dbc.setIconSize(QSize(14, 14))
        self.preview_btn_add_dbc.setFixedHeight(26)
        self.preview_btn_add_dbc.setMinimumWidth(0)
        self.preview_btn_add_dbc.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.preview_btn_add_dbc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn_add_dbc.setToolTip("快速为当前选中通道（或首个未绑定通道）添加 DBC 文件")
        dh_row.addWidget(self.preview_btn_add_dbc, 0, Qt.AlignmentFlag.AlignVCenter)

        self.preview_btn_rescan = QToolButton(dbc_head)
        self.preview_btn_rescan.setObjectName("parseToggleBtn")
        self.preview_btn_rescan.setIcon(ui_icons.icon("play", size=14, color=theme_tokens.current().accent))
        self.preview_btn_rescan.setIconSize(QSize(14, 14))
        self.preview_btn_rescan.setFixedSize(26, 26)
        self.preview_btn_rescan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn_rescan.setToolTip("开始解析全部 DBC 信号（右键单个 DBC 可单独解析）")
        dh_row.addWidget(self.preview_btn_rescan, 0)

        # 一键全部折叠 / 展开“子项”（所有文件 / 报文节点）——与“其他数据”栏完全统一
        self.btn_dbc_expand = sidebar_tree_toggle.make_expand_toggle(dbc_head)
        dh_row.addWidget(self.btn_dbc_expand, 0)
        self.btn_dbc_expand.clicked.connect(self._toggle_dbc_all_expanded)

        self.preview_btn_tree_more = QToolButton(dbc_head)
        self.preview_btn_tree_more.setObjectName("panelActionBtn")
        self.preview_btn_tree_more.setIcon(ui_icons.icon("more", size=15))
        self.preview_btn_tree_more.setIconSize(QSize(15, 15))
        self.preview_btn_tree_more.setFixedSize(26, 26)
        self.preview_btn_tree_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn_tree_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.preview_btn_tree_more.setToolTip("DBC 与信号树操作（添加通道 / 展开 / 折叠 / 扫描 / 全选 / 清除 DBC）")
        dh_row.addWidget(self.preview_btn_tree_more, 0)
        dbc_v.addWidget(dbc_head, 0)

        # DBC 折叠主体容器（含搜索栏 + 信号树）
        self.dbc_side_body = QWidget(self.dbc_side_panel)
        dbc_body_v = QVBoxLayout(self.dbc_side_body)
        dbc_body_v.setContentsMargins(0, 0, 0, 0)
        dbc_body_v.setSpacing(0)

        # 搜索与三态分段筛选栏（全部 | 有数据 | 已选）
        side_top = QFrame(self.dbc_side_body)
        side_top.setObjectName("previewSideTop")
        st_v = QVBoxLayout(side_top)
        st_v.setContentsMargins(8, 6, 8, 6)
        st_v.setSpacing(6)

        self.preview_search_edit = QLineEdit(side_top)
        self.preview_search_edit.setObjectName("previewSearchEdit")
        self.preview_search_edit.setMinimumWidth(60)
        self.preview_search_edit.setFixedHeight(29)
        tune(self.preview_search_edit,
             placeholderText="搜索报文 / 信号 / CAN ID (Ctrl+K)…",
             clearButtonEnabled=True)
        self._preview_search_action = self.preview_search_edit.addAction(
            ui_icons.icon("search", size=13, color=theme_tokens.current().icon_search),
            QLineEdit.ActionPosition.LeadingPosition)
        st_v.addWidget(self.preview_search_edit, 0)

        seg_bar = QFrame(side_top)
        seg_bar.setObjectName("filterSegBar")
        seg_bar.setFixedHeight(26)
        seg_row = QHBoxLayout(seg_bar)
        seg_row.setContentsMargins(2, 2, 2, 2)
        seg_row.setSpacing(2)

        self.btn_preview_flt_all = DbcFilterButton(seg_bar)
        self.btn_preview_flt_all.setObjectName("filterSegBtn")
        self.btn_preview_flt_all.setText("全部")
        self.btn_preview_flt_all.setCheckable(True)
        self.btn_preview_flt_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview_flt_all.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        seg_row.addWidget(self.btn_preview_flt_all, 1)

        self.preview_btn_hide_zero = DbcFilterButton(seg_bar)
        self.preview_btn_hide_zero.setObjectName("filterSegBtn")
        self.preview_btn_hide_zero.setText("有数据")
        self.preview_btn_hide_zero.setCheckable(True)
        self.preview_btn_hide_zero.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn_hide_zero.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        seg_row.addWidget(self.preview_btn_hide_zero, 1)

        self.preview_btn_only_checked = DbcFilterButton(seg_bar)
        self.preview_btn_only_checked.setObjectName("filterSegBtn")
        self.preview_btn_only_checked.setText("已选 · 0")
        self.preview_btn_only_checked.setCheckable(True)
        self.preview_btn_only_checked.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn_only_checked.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.preview_btn_only_checked.setToolTip("仅显示已勾选的信号")
        seg_row.addWidget(self.preview_btn_only_checked, 1)
        st_v.addWidget(seg_bar, 0)
        dbc_body_v.addWidget(side_top, 0)

        # 高频信号建议气泡条（仅展示当前 DBC 中存在的常用信号，可在设置关闭）
        self.frequent_signals_bar = signal_history.FrequentSignalsBar(self.dbc_side_body)
        self.frequent_signals_bar.set_feature_enabled(self._show_frequent_signals_enabled)
        dbc_body_v.addWidget(self.frequent_signals_bar, 0)

        # 共享信号树槽位（预览态挂在此处）
        self.preview_tree_slot = QWidget(self.dbc_side_body)
        self.preview_tree_slot.setObjectName("previewTreeSlot")
        self.preview_tree_slot_layout = QVBoxLayout(self.preview_tree_slot)
        self.preview_tree_slot_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_tree_slot_layout.setSpacing(0)
        dbc_body_v.addWidget(self.preview_tree_slot, 1)
        dbc_v.addWidget(self.dbc_side_body, 1)
        self.preview_sidebar_splitter.addWidget(self.dbc_side_panel)

        self.preview_sidebar_splitter.setStretchFactor(0, 0)
        self.preview_sidebar_splitter.setStretchFactor(1, 1)
        self.preview_sidebar_splitter.setStretchFactor(2, 1)
        self.preview_sidebar_splitter.setSizes([160, 150, 520])

        side_outer.addWidget(self.preview_sidebar_splitter, 1)
        # 底部弹性占位：三栏全部折叠时显身，保证标题栏紧贴顶部不整体下移。
        self._preview_sidebar_bottom_fill = QWidget(self.preview_sidebar)
        self._preview_sidebar_bottom_fill.setObjectName("previewSidebarBottomFill")
        self._preview_sidebar_bottom_fill.setStyleSheet("background: transparent;")
        self._preview_sidebar_bottom_fill.setVisible(False)
        side_outer.addWidget(self._preview_sidebar_bottom_fill, 0)
        self.preview_splitter.addWidget(self.preview_sidebar)

        # 右侧嵌入波形工作区（含中央画布 + 右侧 CANalyzer 风格图例与按需样式面板）
        self.preview_workspace = PreviewWorkspace(
            time_format="relative_s",
            time_format_choices=TIME_FORMAT_CHOICES,
            cache_budget_mb=self.preview_cache_budget_mb,
            parent=self.preview_splitter,
        )
        self.selected_panel = self.preview_workspace.selected_panel
        self.preview_splitter.addWidget(self.preview_workspace)
        self.preview_splitter.setStretchFactor(0, 0)
        self.preview_splitter.setStretchFactor(1, 1)
        self.preview_splitter.setSizes([self._preview_sidebar_width, 976])

        row.addWidget(self.preview_splitter, 1)
        return page

    def _build_convert_page(self, parent: QWidget) -> QWidget:
        """v1.0 批量导出工作台：左侧（上紧凑队列卡 + 下宽幅信号表）| 右侧常驻 348px 导出配置卡。"""
        page = QWidget(parent)
        page.setObjectName("convertPage")
        outer = QHBoxLayout(page)
        outer.setContentsMargins(14, 12, 14, 14)
        outer.setSpacing(14)

        # 左列：竖向可拖拽分栏（上文件队列卡 / 下宽幅信号表），同时保留 convert_splitter / main_splitter 兼容属性
        self.convert_splitter = QSplitter(Qt.Orientation.Vertical, page)
        self.convert_splitter.setObjectName("convertSplitter")
        self.convert_splitter.setChildrenCollapsible(False)
        self.convert_splitter.setHandleWidth(6)
        self.main_splitter = self.convert_splitter

        # ---- 左上：紧凑文件队列卡 ----
        queue_panel = QFrame(self.convert_splitter)
        queue_panel.setObjectName("convertQueueCard")
        queue_panel.setMinimumHeight(132)
        q_v = QVBoxLayout(queue_panel)
        q_v.setContentsMargins(0, 0, 0, 0)
        q_v.setSpacing(0)

        q_head = QFrame(queue_panel)
        q_head.setObjectName("convertCardHeader")
        q_head.setFixedHeight(40)
        qh_row = QHBoxLayout(q_head)
        qh_row.setContentsMargins(14, 0, 10, 0)
        qh_row.setSpacing(8)

        q_title = QLabel("文件队列", q_head)
        q_title.setObjectName("panelTitle")
        qh_row.addWidget(q_title, 0)

        self.lbl_file_badge = QLabel("0 个文件", q_head)
        self.lbl_file_badge.setObjectName("panelSubtleBadge")
        qh_row.addWidget(self.lbl_file_badge, 0)

        self.lbl_file_size = QLabel("", q_head)
        self.lbl_file_size.setObjectName("hintLabel")
        qh_row.addWidget(self.lbl_file_size, 0)

        qh_row.addStretch(1)

        self.btn_add_blf_dashed = QPushButton("+ 添加文件", q_head)
        self.btn_add_blf_dashed.setObjectName("primaryButton")
        self.btn_add_blf_dashed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_blf_dashed.setFixedHeight(26)
        self.btn_add_blf_dashed.setToolTip("选择 .blf / .dat / .mf4 文件或直接拖入列表（Ctrl+O）")
        qh_row.addWidget(self.btn_add_blf_dashed, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_queue_parse_toggle = QToolButton(q_head)
        self.btn_queue_parse_toggle.setObjectName("parseToggleBtn")
        self.btn_queue_parse_toggle.setIcon(ui_icons.icon("play", size=12, color=theme_tokens.current().accent))
        self.btn_queue_parse_toggle.setIconSize(QSize(12, 12))
        self.btn_queue_parse_toggle.setFixedSize(26, 26)
        self.btn_queue_parse_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_queue_parse_toggle.setToolTip("扫描文件队列")
        self.btn_queue_parse_toggle.setEnabled(False)
        qh_row.addWidget(self.btn_queue_parse_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_queue_remove = QToolButton(q_head)
        self.btn_queue_remove.setObjectName("panelActionBtn")
        self.btn_queue_remove.setIcon(ui_icons.icon("remove", size=14))
        self.btn_queue_remove.setIconSize(QSize(14, 14))
        self.btn_queue_remove.setFixedSize(26, 26)
        self.btn_queue_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_queue_remove.setToolTip("移除选中文件（Delete）")
        self.btn_queue_remove.setEnabled(False)
        qh_row.addWidget(self.btn_queue_remove, 0, Qt.AlignmentFlag.AlignVCenter)

        self._queue_menu = QMenu(self)
        q_sort_sub = self._queue_menu.addMenu(ui_icons.icon("sliders-h", size=13), "排序方式")
        for s_lbl, s_key in BLF_SORT_MODES:
            act = q_sort_sub.addAction(s_lbl)
            act.setCheckable(True)
            act.setChecked(s_key == self._blf_sort_mode)
            act.triggered.connect(lambda _c=False, m=s_key: self.sort_blf_files(m, notify=True))
            self._blf_sort_actions.append((act, s_key))
        self._queue_menu.addSeparator()
        self.btn_remove_selected = self._queue_menu.addAction(
            ui_icons.icon("remove", size=13), "移除选中文件")
        self.btn_clear_files = self._queue_menu.addAction(
            ui_icons.icon("trash", size=13), "清空文件列表")

        self.btn_queue_more = QToolButton(q_head)
        self.btn_queue_more.setObjectName("panelActionBtn")
        self.btn_queue_more.setIcon(ui_icons.icon("more", size=14))
        self.btn_queue_more.setIconSize(QSize(14, 14))
        self.btn_queue_more.setFixedSize(26, 26)
        self.btn_queue_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_queue_more.setMenu(self._queue_menu)
        self.btn_queue_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_queue_more.setToolTip("队列操作")
        qh_row.addWidget(self.btn_queue_more, 0)
        q_v.addWidget(q_head, 0)

        self.file_tree = BlfFileTree(queue_panel)
        self.file_tree.setMinimumHeight(88)
        q_v.addWidget(self.file_tree, 1)

        self.convert_queue_panel = queue_panel
        self.convert_splitter.addWidget(queue_panel)

        # ---- 左下：宽幅信号选择表 ----
        tree_panel = QFrame(self.convert_splitter)
        tree_panel.setObjectName("convertSignalCard")
        t_v = QVBoxLayout(tree_panel)
        t_v.setContentsMargins(0, 0, 0, 0)
        t_v.setSpacing(0)

        local_bar = QFrame(tree_panel)
        local_bar.setObjectName("convertCardHeader")
        local_bar.setFixedHeight(42)
        lb_row = QHBoxLayout(local_bar)
        lb_row.setContentsMargins(12, 0, 12, 0)
        lb_row.setSpacing(8)

        self.search_edit = QLineEdit(local_bar)
        self.search_edit.setObjectName("convertSearchEdit")
        self.search_edit.setMinimumWidth(140)
        self.search_edit.setFixedHeight(28)
        tune(self.search_edit,
             placeholderText="搜索 DBC、报文、信号或 CAN ID (Ctrl+F)…",
             clearButtonEnabled=True)
        self._search_action = self.search_edit.addAction(
            ui_icons.icon("search", size=14, color=theme_tokens.current().icon_search),
            QLineEdit.ActionPosition.LeadingPosition)
        lb_row.addWidget(self.search_edit, 1)

        c_seg = QFrame(local_bar)
        c_seg.setObjectName("filterSegBar")
        c_seg.setFixedHeight(26)
        c_seg_row = QHBoxLayout(c_seg)
        c_seg_row.setContentsMargins(2, 2, 2, 2)
        c_seg_row.setSpacing(2)

        self.btn_convert_flt_all = DbcFilterButton(c_seg)
        self.btn_convert_flt_all.setObjectName("filterSegBtn")
        self.btn_convert_flt_all.setText("全部")
        self.btn_convert_flt_all.setCheckable(True)
        self.btn_convert_flt_all.setCursor(Qt.CursorShape.PointingHandCursor)
        c_seg_row.addWidget(self.btn_convert_flt_all, 0)

        self.btn_hide_zero = DbcFilterButton(c_seg)
        self.btn_hide_zero.setObjectName("filterSegBtn")
        self.btn_hide_zero.setText("有数据")
        self.btn_hide_zero.setCheckable(True)
        self.btn_hide_zero.setCursor(Qt.CursorShape.PointingHandCursor)
        c_seg_row.addWidget(self.btn_hide_zero, 0)

        self.btn_only_checked = DbcFilterButton(c_seg)
        self.btn_only_checked.setObjectName("filterSegBtn")
        self.btn_only_checked.setText("已选 · 0")
        self.btn_only_checked.setCheckable(True)
        self.btn_only_checked.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_only_checked.setToolTip("仅显示已勾选的信号")
        c_seg_row.addWidget(self.btn_only_checked, 0)
        lb_row.addWidget(c_seg, 0)

        self.chk_select_all = TriStateCheckBox("全选（0/0）", local_bar)
        self.chk_select_all.setObjectName("treeSelectAll")
        self.chk_select_all.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.chk_select_all.setToolTip("全选或取消全选当前可见信号")
        lb_row.addWidget(self.chk_select_all, 0)

        self.btn_add_channel = QToolButton(local_bar)
        self.btn_add_channel.setObjectName("panelActionBtn")
        self.btn_add_channel.setIcon(ui_icons.icon("plus-circle", size=14))
        self.btn_add_channel.setIconSize(QSize(14, 14))
        self.btn_add_channel.setToolTip(ADD_CHANNEL_STATUS_TIP)
        self.btn_add_channel.setFixedSize(26, 26)
        self.btn_add_channel.setCursor(Qt.CursorShape.PointingHandCursor)
        lb_row.addWidget(self.btn_add_channel, 0)

        self._tree_more_menu = QMenu(self)
        self._tree_more_menu.addAction(self.act_add_channel)
        self._tree_more_menu.addSeparator()
        self._act_expand_all = self._tree_more_menu.addAction(
            ui_icons.icon("expand-all", size=13), "展开全部节点")
        self._act_collapse_all = self._tree_more_menu.addAction(
            ui_icons.icon("collapse-all", size=13), "折叠到通道层级")
        self._tree_more_menu.addSeparator()
        self._act_check_visible = self._tree_more_menu.addAction(
            ui_icons.icon("file-dbc", size=13), "全选当前可见信号")
        self._act_uncheck_all = self._tree_more_menu.addAction(
            ui_icons.icon("remove", size=13), "清空全部信号勾选")
        self._tree_more_menu.addSeparator()
        self._act_rescan = self._tree_more_menu.addAction(
            ui_icons.icon("scan", size=13), "重新扫描信号 (F5)")
        self._tree_more_menu.addSeparator()
        self._tree_more_menu.addAction(self.act_clear_dbc)

        self.btn_convert_dbc_parse = QToolButton(local_bar)
        self.btn_convert_dbc_parse.setObjectName("parseToggleBtn")
        self.btn_convert_dbc_parse.setIcon(ui_icons.icon("play", size=12, color=theme_tokens.current().accent))
        self.btn_convert_dbc_parse.setIconSize(QSize(12, 12))
        self.btn_convert_dbc_parse.setFixedSize(26, 26)
        self.btn_convert_dbc_parse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_convert_dbc_parse.setToolTip("解析全部 DBC 信号")
        lb_row.addWidget(self.btn_convert_dbc_parse, 0)

        self.btn_tree_more = QToolButton(local_bar)
        self.btn_tree_more.setObjectName("panelActionBtn")
        self.btn_tree_more.setIcon(ui_icons.icon("more", size=14))
        self.btn_tree_more.setIconSize(QSize(14, 14))
        self.btn_tree_more.setFixedSize(26, 26)
        self.btn_tree_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_tree_more.setMenu(self._tree_more_menu)
        if hasattr(self, "preview_btn_tree_more"):
            self.preview_btn_tree_more.setMenu(self._tree_more_menu)
        self.btn_tree_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_tree_more.setToolTip("信号树操作")
        lb_row.addWidget(self.btn_tree_more, 0)

        # 保留兼容隐藏引用（参数面板已在右侧常驻）
        self.btn_convert_params = QToolButton(local_bar)
        self.btn_convert_params.setObjectName("paramsPill")
        self.btn_convert_params.setText("参数 · CSV")
        self.btn_convert_params.setCheckable(True)
        self.btn_convert_params.setVisible(False)
        t_v.addWidget(local_bar, 0)

        # 紧凑三列表头
        col_bar = QFrame(tree_panel)
        col_bar.setObjectName("convertTreeHeader")
        col_bar.setFixedHeight(26)
        cb_row = QHBoxLayout(col_bar)
        cb_row.setContentsMargins(14, 0, 10, 0)
        cb_row.setSpacing(8)
        lbl_col_name = QLabel("通道 / DBC / 信号", col_bar)
        lbl_col_name.setObjectName("treeColHeader")
        cb_row.addWidget(lbl_col_name, 1)
        lbl_col_meta = QLabel("ID · 周期", col_bar)
        lbl_col_meta.setObjectName("treeColHeader")
        lbl_col_meta.setFixedWidth(132)
        lbl_col_meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        cb_row.addWidget(lbl_col_meta, 0)
        lbl_col_frames = QLabel("帧数", col_bar)
        lbl_col_frames.setObjectName("treeColHeader")
        lbl_col_frames.setFixedWidth(86)
        lbl_col_frames.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        cb_row.addWidget(lbl_col_frames, 0)
        t_v.addWidget(col_bar, 0)

        self.convert_tree_slot = QWidget(tree_panel)
        self.convert_tree_slot.setObjectName("convertTreeSlot")
        self.convert_tree_slot_layout = QVBoxLayout(self.convert_tree_slot)
        self.convert_tree_slot_layout.setContentsMargins(0, 0, 0, 0)
        self.convert_tree_slot_layout.setSpacing(0)
        t_v.addWidget(self.convert_tree_slot, 1)

        self.convert_tree_panel = tree_panel
        self.convert_splitter.addWidget(tree_panel)
        self.convert_splitter.setStretchFactor(0, 0)
        self.convert_splitter.setStretchFactor(1, 1)
        self.convert_splitter.setSizes([182, 546])

        outer.addWidget(self.convert_splitter, 1)

        # ---- 右侧常驻 348px 导出配置面板 ----
        self.convert_config_panel = QFrame(page)
        self.convert_config_panel.setObjectName("convertConfigPanel")
        self.convert_config_panel.setFixedWidth(348)
        cp_v = QVBoxLayout(self.convert_config_panel)
        cp_v.setContentsMargins(0, 0, 0, 0)
        cp_v.setSpacing(0)

        cp_head = QFrame(self.convert_config_panel)
        cp_head.setObjectName("convertCardHeader")
        cp_head.setFixedHeight(40)
        cph_row = QHBoxLayout(cp_head)
        cph_row.setContentsMargins(16, 0, 14, 0)
        lbl_cp = QLabel("导出配置", cp_head)
        lbl_cp.setObjectName("panelTitle")
        cph_row.addWidget(lbl_cp, 1)
        self.btn_save_export_defaults = QToolButton(cp_head)
        self.btn_save_export_defaults.setObjectName("paramsPill")
        self.btn_save_export_defaults.setText("保存为默认配置")
        self.btn_save_export_defaults.setFixedHeight(24)
        self.btn_save_export_defaults.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_export_defaults.setToolTip("将当前导出格式、时间口径、重采样和输出目录规则保存为默认配置，下次打开自动恢复")
        self.btn_save_export_defaults.clicked.connect(self._save_export_defaults)
        cph_row.addWidget(self.btn_save_export_defaults, 0)
        cp_v.addWidget(cp_head, 0)

        params_widget = self._build_convert_params_page(self.convert_config_panel)
        cp_v.addWidget(params_widget, 1)

        cp_foot = QFrame(self.convert_config_panel)
        cp_foot.setObjectName("panelFooter")
        cpf_row = QHBoxLayout(cp_foot)
        cpf_row.setContentsMargins(14, 12, 14, 14)
        cpf_row.setSpacing(8)

        self.btn_convert = ui_kit.ProgressButton("开始转换", cp_foot)
        self.btn_convert.setObjectName("convertProgressBtn")
        self.btn_convert.setFixedHeight(38)
        self.btn_convert.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_convert_progress = self.btn_convert
        cpf_row.addWidget(self.btn_convert, 1)

        self.btn_cancel_task = QToolButton(cp_foot)
        self.btn_cancel_task.setObjectName("cancelTaskBtn")
        self.btn_cancel_task.setIcon(ui_icons.icon("x", size=14, color=theme_tokens.current().error))
        self.btn_cancel_task.setIconSize(QSize(14, 14))
        self.btn_cancel_task.setFixedSize(38, 38)
        self.btn_cancel_task.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_task.setToolTip("中止当前任务")
        self.btn_cancel_task.setVisible(False)
        cpf_row.addWidget(self.btn_cancel_task, 0)
        cp_v.addWidget(cp_foot, 0)

        outer.addWidget(self.convert_config_panel, 0)

        # 保留隐藏兼容抽屉属性，确保旧调用方不报错
        self.convert_drawer = ui_kit.SlideDrawer(target_width=304, parent=page)
        self.convert_drawer.setObjectName("convertParamsDrawer")
        self.convert_drawer.setVisible(False)
        return page

    def _build_convert_params_page(self, parent: QWidget) -> QWidget:
        """右侧常驻导出配置内容：格式卡片、时间口径、渐进式时序策略、导出预估。"""
        scroll = QScrollArea(parent)
        scroll.setObjectName("drawerScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget(scroll)
        body.setObjectName("convertParamsBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(14)

        def _sec(title: str) -> QLabel:
            lbl = QLabel(title, body)
            lbl.setObjectName("drawerSectionTitle")
            return lbl

        def _flbl(text: str) -> QLabel:
            lbl = QLabel(text, body)
            lbl.setObjectName("fieldLabel")
            return lbl

        # 1) 格式选择卡片（单行 3 列，与隐藏 combo_format 双向同步，保持全部预设与测试契约）
        v.addWidget(_sec("格式"))
        fmt_grid = QGridLayout()
        fmt_grid.setContentsMargins(0, 0, 0, 0)
        fmt_grid.setSpacing(6)
        self._format_tiles: list[QToolButton] = []
        tile_meta = {
            "csv": ("CSV", "通用文本"),
            "parquet": ("Parquet", "列式压缩"),
            "xlsx": ("Excel", "多工作表"),
        }
        for idx, (_label, fmt_key) in enumerate(FORMAT_CHOICES):
            t_title, t_sub = tile_meta.get(fmt_key, (fmt_key.upper(), ""))
            btn = QToolButton(body)
            btn.setObjectName("convertFormatTile")
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.setText(f"{t_title}\n{t_sub}" if t_sub else t_title)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setFixedHeight(50)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, i=idx: self._on_format_tile_clicked(i))
            fmt_grid.addWidget(btn, 0, idx)
            self._format_tiles.append(btn)
        v.addLayout(fmt_grid)

        self.combo_format = QComboBox(body)
        self.combo_format.addItems([label for label, _fmt in FORMAT_CHOICES])
        self.combo_format.setCurrentIndex(0)
        self.combo_format.setVisible(False)

        # 2) 时间口径
        v.addWidget(_sec("时间口径"))
        self.combo_time_format = QComboBox(body)
        self.combo_time_format.addItems([label for label, _tf in TIME_FORMAT_CHOICES])
        tune(self.combo_time_format, currentIndex=0, toolTip=TIME_FORMAT_TOOLTIP)
        v.addWidget(self.combo_time_format)

        # 2.5) 时间范围截取（CANalyzer 风格：双滑块时间轴 + 相对时间 / 绝对时间双模式 + 波形视窗/AB游标一键填入）
        v.addWidget(_sec("时间范围"))
        tr_box = QFrame(body)
        tr_box.setObjectName("convertStrategyBox")
        tr_v = QVBoxLayout(tr_box)
        tr_v.setContentsMargins(12, 10, 12, 12)
        tr_v.setSpacing(8)

        self.chk_time_range = QCheckBox("按时间范围截取", tr_box)
        self.chk_time_range.setChecked(False)
        self.chk_time_range.setToolTip("支持拖拽时间轴或输入相对/绝对时间段，仅导出指定区间数据")
        tr_v.addWidget(self.chk_time_range)

        self._time_range_group = QWidget(tr_box)
        self._time_range_group.setObjectName("timeRangeSubGroup")
        trg_v = QVBoxLayout(self._time_range_group)
        trg_v.setContentsMargins(0, 4, 0, 0)
        trg_v.setSpacing(6)

        # 模式切换：相对时间 / 绝对时间
        slice_mode_row = QHBoxLayout()
        slice_mode_row.setContentsMargins(0, 0, 0, 0)
        slice_mode_row.setSpacing(6)
        self.btn_slice_rel = QPushButton("相对时间", self._time_range_group)
        self.btn_slice_rel.setObjectName("settingsSegBtn")
        self.btn_slice_rel.setCheckable(True)
        self.btn_slice_rel.setChecked(True)
        self.btn_slice_rel.setFixedHeight(26)
        self.btn_slice_rel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_slice_abs = QPushButton("绝对时间", self._time_range_group)
        self.btn_slice_abs.setObjectName("settingsSegBtn")
        self.btn_slice_abs.setCheckable(True)
        self.btn_slice_abs.setChecked(False)
        self.btn_slice_abs.setFixedHeight(26)
        self.btn_slice_abs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_slice_abs.setToolTip("按 BLF/MDF 录制墙钟绝对时刻截取数据")
        slice_mode_row.addWidget(self.btn_slice_rel, 1)
        slice_mode_row.addWidget(self.btn_slice_abs, 1)
        trg_v.addLayout(slice_mode_row)

        # CANalyzer 风格可视化双滑块时间轴
        self.slice_timeline = ui_kit.TimelineRangeSlider(self._time_range_group)
        trg_v.addWidget(self.slice_timeline)

        # 相对时间输入行
        self._slice_rel_box = QWidget(self._time_range_group)
        rng_grid = QGridLayout(self._slice_rel_box)
        rng_grid.setContentsMargins(0, 0, 0, 0)
        rng_grid.setHorizontalSpacing(8)
        rng_grid.setVerticalSpacing(4)
        rng_grid.addWidget(_flbl("起始 (s)"), 0, 0)
        rng_grid.addWidget(_flbl("结束 (s)"), 0, 1)

        self.spin_time_start = QDoubleSpinBox(self._slice_rel_box)
        tune(self.spin_time_start, range=(0.0, 9_999_999.0), value=0.0, decimals=3,
             singleStep=1.0, suffix=" s",
             toolTip="截取起点（相对日志起点 0.000 s）")
        rng_grid.addWidget(self.spin_time_start, 1, 0)

        self.spin_time_end = QDoubleSpinBox(self._slice_rel_box)
        tune(self.spin_time_end, range=(0.0, 9_999_999.0), value=0.0, decimals=3,
             singleStep=1.0, suffix=" s", specialValueText="末尾",
             toolTip="截取终点（0 表示导出至日志末尾）")
        rng_grid.addWidget(self.spin_time_end, 1, 1)
        trg_v.addWidget(self._slice_rel_box)

        # 绝对时间输入行（与 BLF/MDF 墙钟对齐，精确到毫秒）
        self._slice_abs_box = QWidget(self._time_range_group)
        abs_v = QVBoxLayout(self._slice_abs_box)
        abs_v.setContentsMargins(0, 0, 0, 0)
        abs_v.setSpacing(4)
        abs_v.addWidget(_flbl("起始绝对时间"))
        self.dt_time_start = QDateTimeEdit(self._slice_abs_box)
        self.dt_time_start.setDisplayFormat("yyyy-MM-dd HH:mm:ss.zzz")
        self.dt_time_start.setTimeZone(QTimeZone.utc())
        self.dt_time_start.setDateTime(QDateTime.fromMSecsSinceEpoch(0, QTimeZone.utc()))
        abs_v.addWidget(self.dt_time_start)
        abs_v.addWidget(_flbl("结束绝对时间"))
        self.dt_time_end = QDateTimeEdit(self._slice_abs_box)
        self.dt_time_end.setDisplayFormat("yyyy-MM-dd HH:mm:ss.zzz")
        self.dt_time_end.setTimeZone(QTimeZone.utc())
        self.dt_time_end.setDateTime(QDateTime.fromMSecsSinceEpoch(0, QTimeZone.utc()))
        abs_v.addWidget(self.dt_time_end)
        self._slice_abs_box.setVisible(False)
        trg_v.addWidget(self._slice_abs_box)

        quick_row = QHBoxLayout()
        quick_row.setContentsMargins(0, 2, 0, 0)
        quick_row.setSpacing(6)
        self.btn_range_from_view = QToolButton(self._time_range_group)
        self.btn_range_from_view.setObjectName("paramsPill")
        self.btn_range_from_view.setText("取波形视窗")
        self.btn_range_from_view.setFixedHeight(24)
        self.btn_range_from_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_range_from_view.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_range_from_view.setToolTip("自动填入当前波形画布可见时间窗口")
        quick_row.addWidget(self.btn_range_from_view, 1)

        self.btn_range_from_ab = QToolButton(self._time_range_group)
        self.btn_range_from_ab.setObjectName("paramsPill")
        self.btn_range_from_ab.setText("取 A/B 游标")
        self.btn_range_from_ab.setFixedHeight(24)
        self.btn_range_from_ab.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_range_from_ab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_range_from_ab.setToolTip("自动填入波形画布 A/B 双游标之间的时间段")
        quick_row.addWidget(self.btn_range_from_ab, 1)
        trg_v.addLayout(quick_row)

        self.lbl_time_range_hint = QLabel("将导出完整时间段", self._time_range_group)
        self.lbl_time_range_hint.setObjectName("hintLabel")
        self.lbl_time_range_hint.setWordWrap(True)
        trg_v.addWidget(self.lbl_time_range_hint)

        self._time_range_group.setVisible(False)
        tr_v.addWidget(self._time_range_group)
        v.addWidget(tr_box)

        # 3) 时序策略卡片（渐进披露）
        v.addWidget(_sec("时序策略"))
        strat_box = QFrame(body)
        strat_box.setObjectName("convertStrategyBox")
        sb_v = QVBoxLayout(strat_box)
        sb_v.setContentsMargins(12, 10, 12, 12)
        sb_v.setSpacing(8)

        self.chk_split = QCheckBox("按报文周期拆分", strat_box)
        self.chk_split.setChecked(True)
        self.chk_split.setToolTip("每个报文导出独立时序子表，保留完整采样率")
        sb_v.addWidget(self.chk_split)

        self._resample_group = QWidget(strat_box)
        self._resample_group.setObjectName("resampleSubGroup")
        rg_v = QVBoxLayout(self._resample_group)
        rg_v.setContentsMargins(0, 6, 0, 0)
        rg_v.setSpacing(8)

        rg_v.addWidget(_flbl("重采样频率"))
        self.combo_resample = QComboBox(self._resample_group)
        self.combo_resample.addItems([label for label, _hz in RESAMPLE_CHOICES])
        tune(self.combo_resample, currentIndex=0)
        rg_v.addWidget(self.combo_resample)

        rg_v.addWidget(_flbl("填充方式"))
        self.combo_fill = QComboBox(self._resample_group)
        self.combo_fill.addItems([label for label, _policy in FILL_CHOICES])
        tune(self.combo_fill, currentIndex=FILL_INDEX["hold"], toolTip=FILL_TOOLTIP)
        rg_v.addWidget(self.combo_fill)

        rg_v.addWidget(_flbl("最大保持时长"))
        self.spin_fill_gap = QDoubleSpinBox(self._resample_group)
        tune(self.spin_fill_gap, range=(0.0, 60_000.0), value=0.0, decimals=1,
             singleStep=10.0, suffix=" ms", specialValueText="不限", toolTip=FILL_GAP_TOOLTIP)
        rg_v.addWidget(self.spin_fill_gap)

        self._resample_group.setVisible(False)
        sb_v.addWidget(self._resample_group)
        v.addWidget(strat_box)

        # 3.5) 导出增强：DBC 状态枚举文本列 + 衍生公式计算信号导出
        v.addWidget(_sec("解码与衍生指标"))
        enh_box = QFrame(body)
        enh_box.setObjectName("convertStrategyBox")
        enh_v = QVBoxLayout(enh_box)
        enh_v.setContentsMargins(12, 10, 12, 12)
        enh_v.setSpacing(8)

        self.chk_decode_enum_text = QCheckBox("附加枚举状态文本列 (_text)", enh_box)
        self.chk_decode_enum_text.setChecked(False)
        self.chk_decode_enum_text.setToolTip("为带有 DBC VAL_ 状态定义的信号额外导出紧邻的 _text 文本说明列")
        enh_v.addWidget(self.chk_decode_enum_text)

        comp_row = QHBoxLayout()
        comp_row.setContentsMargins(0, 0, 0, 0)
        comp_row.setSpacing(6)
        self.chk_export_computed = QCheckBox("导出公式计算信号 (ƒ)", enh_box)
        self.chk_export_computed.setChecked(True)
        self.chk_export_computed.setToolTip("把已定义的衍生指标公式（功率 / 压差 / 累计 Wh 等）一并算入导出的 CSV / Parquet / Excel")
        comp_row.addWidget(self.chk_export_computed, 1)
        self.btn_export_open_formula = QToolButton(enh_box)
        self.btn_export_open_formula.setObjectName("paramsPill")
        self.btn_export_open_formula.setText("ƒ 编辑公式")
        self.btn_export_open_formula.setFixedHeight(24)
        self.btn_export_open_formula.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_open_formula.setToolTip("新建或管理衍生计算公式（支持通配符聚合与 BMS 能量积分预设）")
        comp_row.addWidget(self.btn_export_open_formula, 0)
        enh_v.addLayout(comp_row)
        self.export_formula_panel = export_formula_panel.ExportFormulaPanel(enh_box)
        enh_v.addWidget(self.export_formula_panel)
        v.addWidget(enh_box)

        # 3.8) 输出目录规则
        v.addWidget(_sec("输出目录规则"))
        self.export_out_dir = export_defaults.ExportOutDirControl(body)
        self.export_out_dir.changed.connect(self._sync_convert_params_summary)
        v.addWidget(self.export_out_dir)

        # 4) 导出预估摘要卡片
        est_card = QFrame(body)
        est_card.setObjectName("exportEstimateCard")
        ec_v = QVBoxLayout(est_card)
        ec_v.setContentsMargins(12, 10, 12, 10)
        ec_v.setSpacing(4)
        ec_title = QLabel("预估", est_card)
        ec_title.setObjectName("drawerSectionTitle")
        ec_v.addWidget(ec_title)
        self.lbl_export_estimate = QLabel("0 个文件 · 0 个信号", est_card)
        self.lbl_export_estimate.setObjectName("exportEstimateValue")
        self.lbl_export_estimate.setWordWrap(True)
        ec_v.addWidget(self.lbl_export_estimate)
        v.addWidget(est_card)

        v.addStretch(1)
        scroll.setWidget(body)
        return scroll

    def _build_settings_drawer(self) -> None:
        """右侧全局设置滑出抽屉（外观 / 缓存与性能 / 诊断），替代模态设置框与顶栏日志按钮。"""
        self._settings_scrim = _ClickScrim(self)
        self._settings_scrim.clicked.connect(self._close_settings_drawer)

        self.settings_drawer = ui_kit.SlideDrawer(target_width=392, parent=self, pinnable=True)
        self.settings_drawer.setObjectName("globalSettingsDrawer")
        self.settings_drawer.set_pinned(self._settings_drawer_pinned, emit=False)
        self.settings_drawer.installEventFilter(self)

        scroll = QScrollArea(self.settings_drawer)
        scroll.setObjectName("drawerScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget(scroll)
        body.setObjectName("settingsDrawerBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(16, 14, 16, 16)
        v.setSpacing(12)

        def _sec(title: str) -> QLabel:
            lbl = QLabel(title, body)
            lbl.setObjectName("drawerSectionTitle")
            return lbl

        def _hdiv() -> QFrame:
            line = QFrame(body)
            line.setObjectName("drawerDivider")
            line.setFixedHeight(1)
            return line

        # ---- 1. 外观 ----
        v.addWidget(_sec("外观"))
        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        self.btn_settings_light = QPushButton("浅色", body)
        self.btn_settings_light.setObjectName("settingsSegBtn")
        self.btn_settings_light.setCheckable(True)
        self.btn_settings_light.setFixedHeight(30)
        self.btn_settings_light.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings_dark = QPushButton("深色", body)
        self.btn_settings_dark.setObjectName("settingsSegBtn")
        self.btn_settings_dark.setCheckable(True)
        self.btn_settings_dark.setFixedHeight(30)
        self.btn_settings_dark.setCursor(Qt.CursorShape.PointingHandCursor)
        theme_row.addWidget(self.btn_settings_light, 1)
        theme_row.addWidget(self.btn_settings_dark, 1)
        v.addLayout(theme_row)

        self.chk_reduce_motion = QCheckBox("减少动效（禁用过渡动画）", body)
        self.chk_reduce_motion.setChecked(theme_tokens.get_reduce_motion())
        self.chk_reduce_motion.setToolTip("立即关闭工作区切换、主题扩散与抽屉滑动动画")
        v.addWidget(self.chk_reduce_motion)

        lbl_lang = QLabel("语言", body)
        lbl_lang.setObjectName("fieldLabel")
        v.addWidget(lbl_lang)
        lang_row = QHBoxLayout()
        lang_row.setSpacing(6)
        self.btn_lang_auto = QPushButton("跟随系统", body)
        self.btn_lang_auto.setObjectName("settingsSegBtn")
        self.btn_lang_auto.setCheckable(True)
        self.btn_lang_auto.setFixedHeight(28)
        self.btn_lang_auto.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_lang_zh = QPushButton("简体中文", body)
        self.btn_lang_zh.setObjectName("settingsSegBtn")
        self.btn_lang_zh.setProperty("i18nSkip", True)
        self.btn_lang_zh.setCheckable(True)
        self.btn_lang_zh.setFixedHeight(28)
        self.btn_lang_zh.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_lang_en = QPushButton("English", body)
        self.btn_lang_en.setObjectName("settingsSegBtn")
        self.btn_lang_en.setProperty("i18nSkip", True)
        self.btn_lang_en.setCheckable(True)
        self.btn_lang_en.setFixedHeight(28)
        self.btn_lang_en.setCursor(Qt.CursorShape.PointingHandCursor)

        lang_row.addWidget(self.btn_lang_auto, 1)
        lang_row.addWidget(self.btn_lang_zh, 1)
        lang_row.addWidget(self.btn_lang_en, 1)
        v.addLayout(lang_row)

        v.addWidget(_hdiv())

        # ---- 1.5 工作区与建议 ----
        v.addWidget(_sec("工作区与智能建议"))
        self.chk_restore_workspace = QCheckBox("启动时自动恢复上次工作区", body)
        self.chk_restore_workspace.setChecked(self._restore_last_workspace_enabled)
        self.chk_restore_workspace.setToolTip("关闭软件时保存当前 BLF 队列、DBC 绑定、已选信号与视图标签页，下次启动自动还原")
        v.addWidget(self.chk_restore_workspace)

        freq_row = QHBoxLayout()
        freq_row.setSpacing(6)
        self.chk_frequent_signals = QCheckBox("显示高频信号建议气泡", body)
        self.chk_frequent_signals.setChecked(self._show_frequent_signals_enabled)
        self.chk_frequent_signals.setToolTip("在信号树上方展示历史上高频使用且存在于当前 DBC 的信号气泡")
        freq_row.addWidget(self.chk_frequent_signals, 1)
        self.btn_clear_signal_history = QPushButton("清空记录", body)
        self.btn_clear_signal_history.setObjectName("ghostButton")
        self.btn_clear_signal_history.setFixedHeight(24)
        self.btn_clear_signal_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_signal_history.setToolTip("清空本地高频信号使用历史与不再建议列表")
        freq_row.addWidget(self.btn_clear_signal_history, 0)
        v.addLayout(freq_row)

        v.addWidget(_hdiv())

        # ---- 2. 缓存与性能 ----
        v.addWidget(_sec("缓存与性能"))

        lbl_budget = QLabel("帧缓存上限 (MiB)", body)
        lbl_budget.setObjectName("fieldLabel")
        v.addWidget(lbl_budget)

        self.spin_settings_cache = QSpinBox(body)
        tune(self.spin_settings_cache,
             range=(preset_store.CACHE_BUDGET_MIN_MB, preset_store.CACHE_BUDGET_MAX_MB),
             value=int(self.preview_cache_budget_mb), suffix=" MiB")
        v.addWidget(self.spin_settings_cache)

        lbl_dir = QLabel("帧缓存目录", body)
        lbl_dir.setObjectName("fieldLabel")
        v.addWidget(lbl_dir)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.edit_settings_cache_dir = QLineEdit(body)
        self.edit_settings_cache_dir.setPlaceholderText("留空 = 系统临时目录")
        self.edit_settings_cache_dir.setText(self.preview_cache_dir or "")
        dir_row.addWidget(self.edit_settings_cache_dir, 1)
        self.btn_settings_pick_dir = QPushButton("选择…", body)
        self.btn_settings_pick_dir.setObjectName("ghostButton")
        self.btn_settings_pick_dir.setFixedHeight(28)
        dir_row.addWidget(self.btn_settings_pick_dir, 0)
        v.addLayout(dir_row)

        usage_row = QHBoxLayout()
        usage_row.setSpacing(6)
        self.lbl_settings_cache_usage = QLabel("", body)
        self.lbl_settings_cache_usage.setObjectName("hintLabel")
        self.lbl_settings_cache_usage.setWordWrap(True)
        usage_row.addWidget(self.lbl_settings_cache_usage, 1)
        self.btn_settings_clear_cache = QPushButton("清理缓存", body)
        self.btn_settings_clear_cache.setObjectName("ghostButton")
        self.btn_settings_clear_cache.setFixedHeight(26)
        usage_row.addWidget(self.btn_settings_clear_cache, 0)
        v.addLayout(usage_row)

        self.lbl_settings_error = QLabel("", body)
        self.lbl_settings_error.setObjectName("settingsErrorLabel")
        self.lbl_settings_error.setWordWrap(True)
        self.lbl_settings_error.hide()
        v.addWidget(self.lbl_settings_error)

        self.btn_settings_save_cache = QPushButton("应用缓存设置", body)
        self.btn_settings_save_cache.setObjectName("inlineActionBtn")
        self.btn_settings_save_cache.setFixedHeight(30)
        self.btn_settings_save_cache.setCursor(Qt.CursorShape.PointingHandCursor)
        v.addWidget(self.btn_settings_save_cache)

        v.addWidget(_hdiv())

        # ---- 3. 诊断 ----
        v.addWidget(_sec("诊断与配置"))
        diag_row = QHBoxLayout()
        diag_row.setSpacing(8)
        self.btn_settings_logs = QPushButton("打开日志目录", body)
        self.btn_settings_logs.setObjectName("ghostButton")
        self.btn_settings_logs.setIcon(ui_icons.icon("terminal", size=13))
        self.btn_settings_logs.setFixedHeight(30)
        self.btn_settings_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings_cfg = QPushButton("打开配置目录", body)
        self.btn_settings_cfg.setObjectName("ghostButton")
        self.btn_settings_cfg.setIcon(ui_icons.icon("folder-open", size=13))
        self.btn_settings_cfg.setFixedHeight(30)
        self.btn_settings_cfg.setCursor(Qt.CursorShape.PointingHandCursor)
        diag_row.addWidget(self.btn_settings_logs, 1)
        diag_row.addWidget(self.btn_settings_cfg, 1)
        v.addLayout(diag_row)

        v.addWidget(_hdiv())

        # ---- 4. 关于与版本更新 ----
        v.addWidget(_sec("关于与版本更新"))
        ver_str = app_version()
        self.lbl_about_version = QLabel(f"Fast BLF Converter  v{ver_str}", body)
        self.lbl_about_version.setObjectName("aboutVersionLabel")
        v.addWidget(self.lbl_about_version)

        py_ver = sys.version.split()[0]
        try:
            import PySide6 as _ps6
            qt_ver = getattr(_ps6, "__version__", "—")
        except Exception:  # noqa: BLE001
            qt_ver = "—"
        kernel_ver = core.version() if (KERNEL_READY and core is not None) else "未就绪"
        arch_str = f"{platform.system()} {platform.machine()}"
        self.lbl_about_meta = QLabel(
            f"内核：v{kernel_ver}  ·  Python {py_ver}  ·  PySide6 {qt_ver}\n"
            f"运行环境：{arch_str}\n"
            f"配置目录：{preset_store.config_dir()}\n"
            f"日志目录：{log_dir()}",
            body,
        )
        self.lbl_about_meta.setObjectName("hintLabel")
        self.lbl_about_meta.setWordWrap(True)
        self.lbl_about_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_about_meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.lbl_about_meta)

        self.chk_auto_check_updates = QCheckBox("启动时静默检查更新（每天最多 1 次）", body)
        self.chk_auto_check_updates.setChecked(self._auto_check_updates_enabled)
        self.chk_auto_check_updates.setToolTip("仅访问 GitHub Releases 获取最新版本号，失败时静默忽略")
        v.addWidget(self.chk_auto_check_updates)

        self.lbl_settings_update_status = QLabel("", body)
        self.lbl_settings_update_status.setObjectName("hintLabel")
        self.lbl_settings_update_status.setWordWrap(True)
        self.lbl_settings_update_status.setVisible(False)
        v.addWidget(self.lbl_settings_update_status)

        upd_row = QHBoxLayout()
        upd_row.setSpacing(6)
        self.btn_settings_check_update = QPushButton("检查更新", body)
        self.btn_settings_check_update.setObjectName("inlineActionBtn")
        self.btn_settings_check_update.setFixedHeight(28)
        self.btn_settings_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        upd_row.addWidget(self.btn_settings_check_update, 1)

        self.btn_settings_copy_diag = QPushButton("复制诊断信息", body)
        self.btn_settings_copy_diag.setObjectName("ghostButton")
        self.btn_settings_copy_diag.setFixedHeight(28)
        self.btn_settings_copy_diag.setCursor(Qt.CursorShape.PointingHandCursor)
        upd_row.addWidget(self.btn_settings_copy_diag, 1)
        v.addLayout(upd_row)

        links_row = QHBoxLayout()
        links_row.setSpacing(6)
        self.btn_settings_shortcuts = QPushButton("快捷键速查 (?)", body)
        self.btn_settings_shortcuts.setObjectName("ghostButton")
        self.btn_settings_shortcuts.setFixedHeight(28)
        self.btn_settings_shortcuts.setCursor(Qt.CursorShape.PointingHandCursor)
        links_row.addWidget(self.btn_settings_shortcuts, 1)

        self.btn_settings_github = QPushButton("GitHub 项目主页 ↗", body)
        self.btn_settings_github.setObjectName("ghostButton")
        self.btn_settings_github.setFixedHeight(28)
        self.btn_settings_github.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings_github.setToolTip(GITHUB_REPO_URL)
        links_row.addWidget(self.btn_settings_github, 1)
        v.addLayout(links_row)

        v.addStretch(1)
        scroll.setWidget(body)
        self.settings_drawer.register_page("settings", "全局设置", scroll)

    def _reposition_settings_drawer(self, width_override: int | None = None) -> None:
        if not hasattr(self, "settings_drawer"):
            return
        top_h = self._TOP_BAR_HEIGHT
        avail_h = max(0, self.height() - top_h)
        scrim_rect = QRect(0, top_h, self.width(), avail_h)
        if self._settings_scrim.geometry() != scrim_rect:
            self._settings_scrim.setGeometry(scrim_rect)
        target_w = (
            int(self.settings_drawer.target_width())
            if hasattr(self.settings_drawer, "target_width")
            else 340
        )
        if isinstance(width_override, int) and not isinstance(width_override, bool) and width_override >= 0:
            raw_w = int(width_override)
        else:
            raw_w = int(self.settings_drawer.maximumWidth())
        w = max(0, min(raw_w, target_w, self.width()))
        x = max(0, self.width() - w)
        drawer_rect = QRect(x, top_h, w, avail_h)
        if self.settings_drawer.geometry() != drawer_rect:
            self.settings_drawer.setGeometry(drawer_rect)
        if self._settings_scrim.isVisible():
            self._settings_scrim.raise_()
        if self.settings_drawer.isVisible():
            self.settings_drawer.raise_()
        if hasattr(self, "toast") and self.toast.isVisible():
            self.toast.raise_()

    def _sync_settings_drawer_fields(self) -> None:
        self._settings_sync_guard = True
        try:
            is_dark = theme_tokens.get_mode() == theme_tokens.DARK_MODE
            self.btn_settings_light.setChecked(not is_dark)
            self.btn_settings_dark.setChecked(is_dark)
            self.chk_reduce_motion.setChecked(theme_tokens.get_reduce_motion())
            self.chk_restore_workspace.setChecked(self._restore_last_workspace_enabled)
            self.chk_frequent_signals.setChecked(self._show_frequent_signals_enabled)
            self.chk_auto_check_updates.setChecked(self._auto_check_updates_enabled)
            self.spin_settings_cache.setValue(int(self.preview_cache_budget_mb))
            self.edit_settings_cache_dir.setText(self.preview_cache_dir or "")
            self.lbl_settings_error.clear()
            self.lbl_settings_error.hide()
            self._refresh_settings_cache_usage()
            i18n.translate_widget_tree(self.settings_drawer)
        finally:
            self._settings_sync_guard = False

    def _refresh_settings_cache_usage(self) -> None:
        raw_dir = self.edit_settings_cache_dir.text().strip() or None
        total_bytes, count = preset_store.cache_dir_usage(raw_dir)
        i18n.set_text(self.lbl_settings_cache_usage, f"已占 {human_size(total_bytes)}（{count} 个缓存目录）")
        self.btn_settings_clear_cache.setEnabled(count > 0)

    def _on_settings_clear_cache(self) -> None:
        raw_dir = self.edit_settings_cache_dir.text().strip() or None
        removed, freed, skipped = preset_store.clear_cache_dir(raw_dir)
        self._refresh_settings_cache_usage()
        note = f"已清理 {removed} 个缓存，释放 {human_size(freed)}"
        if skipped:
            note += f"（跳过 {skipped} 个使用中）"
        self.lbl_settings_cache_usage.setText(note)
        self._notify(note, level="success", toast=True)

    def _on_settings_pick_cache_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "选择帧缓存目录",
            self.edit_settings_cache_dir.text().strip() or str(Path.home()))
        if chosen:
            self.edit_settings_cache_dir.setText(chosen)
            self._refresh_settings_cache_usage()

    def _on_settings_save_cache(self) -> None:
        budget = int(self.spin_settings_cache.value())
        if not (preset_store.CACHE_BUDGET_MIN_MB <= budget
                <= preset_store.CACHE_BUDGET_MAX_MB):
            self.lbl_settings_error.setText(
                f"帧缓存上限必须在 {preset_store.CACHE_BUDGET_MIN_MB}.."
                f"{preset_store.CACHE_BUDGET_MAX_MB} MiB 之间")
            self.lbl_settings_error.show()
            return
        raw_dir = self.edit_settings_cache_dir.text().strip() or None
        if raw_dir and not preset_store.is_dir_writable(raw_dir):
            self.lbl_settings_error.setText(f"缓存目录不可创建或无写入权限：{raw_dir}")
            self.lbl_settings_error.show()
            return
        self.lbl_settings_error.clear()
        self.lbl_settings_error.hide()
        if self._apply_cache_settings(budget, raw_dir):
            self._notify(f"缓存上限已设为 {self.preview_cache_budget_mb} MiB",
                         level="success", toast=True)

    def _on_settings_theme_clicked(self, mode: str) -> None:
        if self._settings_sync_guard:
            return
        if theme_tokens.get_mode() == mode:
            return
        btn = self.btn_settings_dark if mode == theme_tokens.DARK_MODE else self.btn_settings_light
        origin = btn.mapTo(self, btn.rect().center())
        self.set_theme_mode(mode, persist=True, animate=False, origin=origin)

    def _on_reduce_motion_toggled(self, checked: bool) -> None:
        if self._settings_sync_guard:
            return
        theme_tokens.save_reduce_motion(bool(checked))

    def _on_restore_workspace_toggled(self, checked: bool) -> None:
        if self._settings_sync_guard:
            return
        self._restore_last_workspace_enabled = bool(checked)
        theme_tokens.save_ui_prefs({"restore_last_workspace": self._restore_last_workspace_enabled})

    def _on_frequent_signals_toggled(self, checked: bool) -> None:
        if self._settings_sync_guard:
            return
        self._show_frequent_signals_enabled = bool(checked)
        theme_tokens.save_ui_prefs({"show_frequent_signals": self._show_frequent_signals_enabled})
        if hasattr(self, "frequent_signals_bar"):
            self.frequent_signals_bar.set_feature_enabled(self._show_frequent_signals_enabled)
            if self._show_frequent_signals_enabled:
                self._refresh_frequent_suggestions()

    def _on_clear_signal_history(self) -> None:
        self._signal_history.clear()
        self._refresh_frequent_suggestions()
        self._notify("已清空高频信号建议历史", level="info", toast=True)

    def _on_auto_check_updates_toggled(self, checked: bool) -> None:
        if self._settings_sync_guard:
            return
        self._auto_check_updates_enabled = bool(checked)
        theme_tokens.save_ui_prefs({"auto_check_updates": self._auto_check_updates_enabled})

    def _collect_diagnostics_text(self) -> str:
        py_ver = sys.version.split()[0]
        try:
            import PySide6 as _ps6
            qt_ver = getattr(_ps6, "__version__", "—")
        except Exception:  # noqa: BLE001
            qt_ver = "—"
        kernel_ver = core.version() if (KERNEL_READY and core is not None) else "未就绪"
        lines = [
            f"App: Fast BLF Converter v{app_version()}",
            f"Kernel: fast_blf_core v{kernel_ver} (ready={KERNEL_READY})",
            f"Python: {py_ver} | PySide6: {qt_ver}",
            f"Platform: {platform.system()} {platform.release()} ({platform.machine()})",
            f"Frozen: {getattr(sys, 'frozen', False)}",
            f"Config Dir: {preset_store.config_dir()}",
            f"Log Dir: {log_dir()}",
            f"Cache Budget: {self.preview_cache_budget_mb} MiB | Cache Dir: {self.preview_cache_dir or 'default'}",
            f"Loaded Logs: {len(self.entries)} | Bound DBCs: {len(self.dbc_by_channel)} | Selected Signals: {len(self._selected_order)}",
        ]
        return "\n".join(lines)

    def _on_copy_diagnostics(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._collect_diagnostics_text())
        self._notify("诊断信息已复制到剪贴板", level="success", toast=True)

    def _on_open_github(self) -> None:
        QDesktopServices.openUrl(QUrl(GITHUB_REPO_URL))

    def check_for_updates(self, *, manual: bool = True) -> None:
        """异步检查 GitHub Releases 新版本（静默模式失败不弹窗，仅写日志）。"""
        if self._update_worker is not None and self._update_worker.isRunning():
            if manual:
                self._notify("正在检查更新，请稍候…", level="info", toast=True)
            return
        ver = app_version()
        if not ver or ver == "—":
            if manual:
                self._notify("无法确定当前版本号", level="warning", toast=True)
            return
        if manual and hasattr(self, "lbl_settings_update_status"):
            self.lbl_settings_update_status.setText("正在连接 GitHub 检查最新版本…")
            self.lbl_settings_update_status.setVisible(True)
            self.btn_settings_check_update.setEnabled(False)
        theme_tokens.save_ui_prefs({"last_update_check_ts": time.time()})
        worker = app_updater.UpdateCheckWorker(ver, manual=manual, parent=self)
        worker.update_available.connect(
            lambda info, m=manual: self._on_update_available(info, manual=m)
        )
        worker.up_to_date.connect(
            lambda latest, m=manual: self._on_update_up_to_date(latest, manual=m)
        )
        worker.check_failed.connect(
            lambda err, m=manual: self._on_update_check_failed(err, manual=m)
        )
        worker.finished.connect(self._on_update_worker_finished)
        self._update_worker = worker
        worker.start()

    def maybe_auto_check_updates(self) -> None:
        """启动时静默检查更新（每天最多 1 次，可通过设置或环境变量关闭）。"""
        if not self._auto_check_updates_enabled:
            return
        if os.environ.get("FBLF_NO_AUTO_UPDATE"):
            return
        prefs = theme_tokens.load_ui_prefs()
        last_ts = float(prefs.get("last_update_check_ts", 0.0) or 0.0)
        if time.time() - last_ts < app_updater.CHECK_INTERVAL_SECONDS:
            return
        self.check_for_updates(manual=False)

    def _on_update_worker_finished(self) -> None:
        if hasattr(self, "btn_settings_check_update"):
            self.btn_settings_check_update.setEnabled(True)

    def _on_update_available(self, info, *, manual: bool) -> None:
        self._available_release = info
        prefs = theme_tokens.load_ui_prefs()
        skipped = str(prefs.get("skipped_update_version") or "").strip()
        if hasattr(self, "lbl_settings_update_status"):
            self.lbl_settings_update_status.setText(f"发现新版本 v{info.version}（当前 v{app_version()}）")
            self.lbl_settings_update_status.setVisible(True)
        if not manual and skipped and skipped == info.version:
            logger.info("[Updater] 新版本 v%s 已被用户跳过，静默忽略", info.version)
            return
        if hasattr(self, "btn_update_badge"):
            self.btn_update_badge.setText(f"● v{info.version}")
            self.btn_update_badge.setToolTip(f"发现新版本 v{info.version}，点击查看更新说明与安装")
            self.btn_update_badge.setVisible(True)
        if manual:
            self._open_update_dialog()

    def _on_update_up_to_date(self, latest: str, *, manual: bool) -> None:
        if hasattr(self, "lbl_settings_update_status"):
            self.lbl_settings_update_status.setText(f"已是最新版本（v{app_version()}，线上最新 v{latest}）")
            self.lbl_settings_update_status.setVisible(True)
        if manual:
            self._notify(f"当前已是最新版本 v{app_version()}", level="success", toast=True)

    def _on_update_check_failed(self, err: str, *, manual: bool) -> None:
        logger.info("[Updater] 检查更新失败（manual=%s）：%s", manual, err)
        if manual:
            if hasattr(self, "lbl_settings_update_status"):
                self.lbl_settings_update_status.setText(f"检查更新失败（可稍后重试）：{err}")
                self.lbl_settings_update_status.setVisible(True)
            self._notify("无法连接 GitHub 检查更新，请检查网络或稍后再试", level="warning", toast=True)

    def _open_update_dialog(self) -> None:
        if self._available_release is None:
            self.check_for_updates(manual=True)
            return
        dlg = app_updater.UpdateDialog(app_version(), self._available_release, parent=self)
        dlg.skip_version_requested.connect(self._on_skip_update_version)
        dlg.windows_update_ready.connect(self._on_windows_update_ready)
        dlg.exec()

    def _on_skip_update_version(self, version: str) -> None:
        theme_tokens.save_ui_prefs({"skipped_update_version": str(version)})
        if hasattr(self, "btn_update_badge"):
            self.btn_update_badge.setVisible(False)
        self._notify(f"已跳过版本 v{version}", level="info", toast=True)

    def _on_windows_update_ready(self, script_path: str) -> None:
        try:
            app_updater.launch_windows_updater(Path(script_path))
        except Exception as exc:  # noqa: BLE001
            self._notify(f"启动更新脚本失败：{exc}", level="error", toast=True)
            return
        self.close()

    def _close_settings_drawer(self) -> None:
        if hasattr(self, "settings_drawer") and self.settings_drawer.is_open():
            self.settings_drawer.close_drawer(animate=True)

    def _on_settings_drawer_visibility_changed(self, visible: bool) -> None:
        self._settings_scrim.setVisible(bool(visible and not self._settings_drawer_pinned))
        if visible:
            self._sync_settings_drawer_fields()
            self._reposition_settings_drawer()

    def _on_settings_drawer_pinned_changed(self, pinned: bool) -> None:
        self._settings_drawer_pinned = bool(pinned)
        theme_tokens.save_ui_prefs({"settings_drawer_pinned": self._settings_drawer_pinned})
        is_open = bool(hasattr(self, "settings_drawer") and self.settings_drawer.is_open())
        self._settings_scrim.setVisible(bool(is_open and not self._settings_drawer_pinned))
        self._reposition_settings_drawer()
        self._notify(
            i18n.tr("全局设置栏已固定（可继续操作主界面）")
            if self._settings_drawer_pinned
            else i18n.tr("全局设置栏已取消固定（点击外部自动关闭）"),
            level="info", toast=False,
        )

    # ----------------------------------------------------------- 模式切换 ----
    def _on_magic_finished(self) -> None:
        self._magic_overlay = None

    def _on_theme_wipe_finished(self) -> None:
        self._theme_wipe_overlay = None

    def _attach_signal_tree(self, mode: str) -> None:
        """把共享 SignalTreeView 挂载到目标工作区的槽位并更新自绘委托标志。"""
        is_preview = (mode == "preview")
        self.signal_delegate.set_show_eye(is_preview)
        self.signal_delegate.set_show_meta(not is_preview)
        self.preview_tree_slot_layout.removeWidget(self.signal_view)
        self.convert_tree_slot_layout.removeWidget(self.signal_view)
        target_parent = self.preview_tree_slot if is_preview else self.convert_tree_slot
        target_layout = (self.preview_tree_slot_layout if is_preview
                         else self.convert_tree_slot_layout)
        self.signal_view.setParent(target_parent)
        target_layout.addWidget(self.signal_view, 1)
        self.signal_view.show()
        self.signal_view.viewport().update()

    def switch_workspace(self, mode: str, *, animate: bool = True,
                         persist: bool = True) -> None:
        """在「预览」与「转换」双模式间切换，支持共享信号树 Magic Move 过渡。"""
        normalized = str(mode or theme_tokens.DEFAULT_WORKSPACE).strip().lower()
        if normalized not in theme_tokens.VALID_WORKSPACES:
            normalized = theme_tokens.DEFAULT_WORKSPACE
        if self._switching_workspace:
            return

        if self._magic_overlay is not None:
            self._magic_overlay.cancel()
            self._magic_overlay = None

        already_here = (
            normalized == self._workspace_mode
            and self.workspace_stack.currentIndex() == (0 if normalized == "preview" else 1)
            and self.signal_view.parent() is (
                self.preview_tree_slot if normalized == "preview" else self.convert_tree_slot
            )
        )
        if already_here:
            self.mode_switch.set_current_key(normalized, animate=False, emit=False)
            self._sync_topbar_for_mode(normalized)
            self.refresh_export_formula_panel(sync_estimate=False)
            return

        self._switching_workspace = True
        try:
            dur = theme_tokens.effective_duration(theme_tokens.MOTION.magic_move_ms) if animate else 0
            do_anim = bool(
                dur > 0 and self.isVisible() and not self.quiet_dialogs
                and self.workspace_host.width() > 40 and self.workspace_host.height() > 40
            )
            before_bg = shared_from_pix = None
            shared_from = QRect()
            if do_anim:
                before_bg = self.workspace_host.grab()
                if self.signal_view.isVisible() and self.signal_view.width() > 4:
                    shared_from = QRect(
                        self.signal_view.mapTo(self.workspace_host, QPoint(0, 0)),
                        self.signal_view.size(),
                    )
                    shared_from_pix = self.signal_view.grab()

            self._workspace_mode = normalized
            self._attach_signal_tree(normalized)
            self.workspace_stack.setCurrentIndex(0 if normalized == "preview" else 1)
            self.mode_switch.set_current_key(normalized, animate=animate, emit=False)
            self._sync_topbar_for_mode(normalized)

            if do_anim:
                target_page = self.preview_page if normalized == "preview" else self.convert_page
                self.workspace_host.ensurePolished()
                target_page.ensurePolished()
                self.signal_view.ensurePolished()
                if self.centralWidget() and self.centralWidget().layout():
                    self.centralWidget().layout().activate()
                if self.workspace_host.layout():
                    self.workspace_host.layout().activate()
                if target_page.layout():
                    target_page.layout().activate()
                self.workspace_host.updateGeometry()
                target_page.updateGeometry()
                self.signal_view.updateGeometry()
                after_bg = self.workspace_host.grab()
                shared_to = QRect()
                shared_to_pix = None
                if self.signal_view.isVisible() and self.signal_view.width() > 4:
                    shared_to = QRect(
                        self.signal_view.mapTo(self.workspace_host, QPoint(0, 0)),
                        self.signal_view.size(),
                    )
                    shared_to_pix = self.signal_view.grab()
                overlay = ui_kit.MagicMoveOverlay(
                    self.workspace_host,
                    before_bg=before_bg,
                    after_bg=after_bg,
                    shared_from=shared_from if not shared_from.isNull() else None,
                    shared_to=shared_to if not shared_to.isNull() else None,
                    shared_from_pix=shared_from_pix,
                    shared_to_pix=shared_to_pix,
                    duration_ms=dur,
                    on_finished=self._on_magic_finished,
                )
                self._magic_overlay = overlay
                overlay.start()
        finally:
            self._switching_workspace = False

        if persist and not self.quiet_dialogs:
            theme_tokens.save_last_workspace(normalized)
        self.refresh_export_formula_panel(sync_estimate=False)
        if normalized == "preview":
            self._sync_selected_panel()
            self._sync_preview_start_state()

    def _sync_topbar_for_mode(self, mode: str) -> None:
        is_preview = (mode == "preview")
        if hasattr(self, "btn_source_pill"):
            self.btn_source_pill.setVisible(is_preview)
        if hasattr(self, "lbl_convert_title"):
            self.lbl_convert_title.setVisible(not is_preview)
        if hasattr(self, "_topbar_tabs_host"):
            self._topbar_tabs_host.setVisible(is_preview)
        if hasattr(self, "_topbar_tabs_sep"):
            self._topbar_tabs_sep.setVisible(is_preview)
        if hasattr(self, "_topbar_preview_actions"):
            self._topbar_preview_actions.setVisible(is_preview)
        if hasattr(self, "_menu_remove_file"):
            self._sync_command_menu_state()
        else:
            self._sync_workspace_menu_state()

    def _sync_blf_more_menu_state(self) -> None:
        if hasattr(self, "_act_blf_more_remove"):
            self._act_blf_more_remove.setEnabled(self.btn_blf_side_remove.isEnabled())
        if hasattr(self, "_act_blf_more_clear"):
            self._act_blf_more_clear.setEnabled(self.btn_blf_side_clear.isEnabled())
        if hasattr(self, "_blf_sort_menu"):
            self._blf_sort_menu.setEnabled(self.btn_blf_side_sort.isEnabled())

    def _on_pin_sidebar_toggled(self, pinned: bool) -> None:
        self._sidebar_pinned = bool(pinned)
        theme_tokens.save_ui_prefs({"sidebar_pinned": self._sidebar_pinned})
        if hasattr(self, "btn_pin_sidebar"):
            pal = theme_tokens.current()
            self.btn_pin_sidebar.setIcon(
                ui_icons.icon(
                    "pin-filled" if self._sidebar_pinned else "pin",
                    size=14,
                    color=pal.accent_soft_text if self._sidebar_pinned else None,
                )
            )
            self.btn_pin_sidebar.setToolTip(
                i18n.tr("已固定侧栏（点击取消固定）")
                if self._sidebar_pinned
                else i18n.tr("未固定侧栏（点击固定；取消固定后点击画布自动收起）")
            )
        if not self._sidebar_pinned:
            # 取消固定后：若当前已有波形数据则立即自动折叠释放画布；无数据时在点击画布或开始预览时自动收起
            if (
                self._workspace_mode == "preview"
                and self._preview_sidebar_open
                and hasattr(self, "preview_workspace")
                and self.preview_workspace.has_data()
            ):
                self._set_preview_sidebar_open(False, animate=True)
            self._notify(i18n.tr("左侧栏已取消固定：点击曲线区域将自动收起"), level="info", toast=False)
        else:
            self._notify(i18n.tr("左侧栏已固定"), level="info", toast=False)

    def _on_pin_right_sidebar_toggled(self, pinned: bool) -> None:
        self._right_sidebar_pinned = bool(pinned)
        theme_tokens.save_ui_prefs({"right_sidebar_pinned": self._right_sidebar_pinned})
        if not self._right_sidebar_pinned:
            if (
                self._workspace_mode == "preview"
                and hasattr(self, "preview_workspace")
                and self.preview_workspace.is_legend_visible()
                and self.preview_workspace.has_data()
            ):
                self.preview_workspace.set_legend_visible(False)
            self._notify(i18n.tr("右侧栏已取消固定：点击曲线区域将自动收起"), level="info", toast=False)
        else:
            self._notify(i18n.tr("右侧栏已固定"), level="info", toast=False)

    def _update_sidebar_compact_headers(self, width: int | None = None) -> None:
        """左侧栏变窄时自动精简「+ 添加」「+ 添加 DBC」文案，防止按钮/气泡被裁切。"""
        if not hasattr(self, "preview_sidebar"):
            return
        w = int(width if width is not None else self.preview_sidebar.width())
        if w <= 0:
            w = int(self._preview_sidebar_width)
        is_en = i18n.current_language() == "en"
        tight_cut = 300 if is_en else 278
        mid_cut = 338 if is_en else 312
        def _set_compact_prop(btn: QPushButton, is_compact: bool) -> None:
            want = "true" if is_compact else "false"
            if btn.property("compact") != want:
                btn.setProperty("compact", want)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

        if hasattr(self, "btn_blf_accordion_add"):
            if w < tight_cut:
                self.btn_blf_accordion_add.setText("")
                self.btn_blf_accordion_add.setFixedWidth(26)
                _set_compact_prop(self.btn_blf_accordion_add, True)
            else:
                self.btn_blf_accordion_add.setMinimumWidth(0)
                self.btn_blf_accordion_add.setMaximumWidth(16777215)
                self.btn_blf_accordion_add.setText(i18n.tr("+ 添加"))
                _set_compact_prop(self.btn_blf_accordion_add, False)
        if hasattr(self, "preview_btn_add_dbc"):
            if w < tight_cut:
                self.preview_btn_add_dbc.setText("")
                self.preview_btn_add_dbc.setFixedWidth(26)
                _set_compact_prop(self.preview_btn_add_dbc, True)
            elif w < mid_cut:
                self.preview_btn_add_dbc.setMinimumWidth(0)
                self.preview_btn_add_dbc.setMaximumWidth(16777215)
                self.preview_btn_add_dbc.setText("+ DBC")
                _set_compact_prop(self.preview_btn_add_dbc, False)
            else:
                self.preview_btn_add_dbc.setMinimumWidth(0)
                self.preview_btn_add_dbc.setMaximumWidth(16777215)
                self.preview_btn_add_dbc.setText(i18n.tr("+ 添加 DBC"))
                _set_compact_prop(self.preview_btn_add_dbc, False)

    def _on_format_tile_clicked(self, index: int) -> None:
        if 0 <= index < len(FORMAT_CHOICES):
            self.combo_format.setCurrentIndex(index)
            self._sync_format_tiles()

    def _sync_format_tiles(self) -> None:
        cur = max(0, self.combo_format.currentIndex())
        for idx, tile in enumerate(getattr(self, "_format_tiles", [])):
            tile.blockSignals(True)
            try:
                tile.setChecked(idx == cur)
            finally:
                tile.blockSignals(False)

    def _toggle_preview_sidebar(self) -> None:
        self._set_preview_sidebar_open(not self._preview_sidebar_open, animate=True)

    def _toggle_plot_maximize(self, maximize: bool | None = None) -> None:
        """预览模式一键最大化 / 还原曲线画布（同步收起或恢复左信号栏与右侧图例/样式抽屉）。"""
        target = (not self._plot_maximized) if maximize is None else bool(maximize)
        if target == self._plot_maximized:
            self.preview_workspace.set_maximized(self._plot_maximized)
            return
        if target:
            drawer = self.preview_workspace.drawer
            saved_page = drawer.active_page() if drawer.is_open() else None
            saved_legend = self.preview_workspace.is_legend_visible()
            self._pre_max_state = (self._preview_sidebar_open, saved_legend, saved_page)
            self._plot_maximized = True
            self.preview_workspace.set_maximized(True)
            if self._preview_sidebar_open:
                self._set_preview_sidebar_open(False, animate=True)
            if drawer.is_open():
                drawer.close_drawer(animate=True)
            if saved_legend:
                self.preview_workspace.set_legend_visible(False)
        else:
            self._plot_maximized = False
            self.preview_workspace.set_maximized(False)
            prev_sidebar, prev_legend, prev_page = self._pre_max_state
            if not prev_sidebar and not prev_legend and prev_page is None:
                prev_sidebar = True
                prev_legend = True
            self._set_preview_sidebar_open(prev_sidebar, animate=True)
            self.preview_workspace.set_legend_visible(prev_legend or bool(prev_page))
            if prev_page:
                self.preview_workspace.drawer.open_page(prev_page, animate=True)

    def _on_preview_drawer_visibility_sync(self, visible: bool) -> None:
        if visible and self._plot_maximized:
            self._plot_maximized = False
            self.preview_workspace.set_maximized(False)

    def _on_preview_splitter_moved(self, _pos: int, _index: int) -> None:
        if self._preview_sidebar_open and self.preview_sidebar.isVisible():
            w = self.preview_sidebar.width()
            if w >= 220:
                self._preview_sidebar_width = w

    def _sidebar_section_widgets(self) -> dict[str, tuple[QFrame, QWidget | None, QToolButton]]:
        return {
            "blf": (self.blf_panel, self._blf_side_stack, self.btn_blf_collapse),
            "other": (self.external_side_panel, self.external_scroll, self.btn_external_collapse),
            "dbc": (self.dbc_side_panel, self.dbc_side_body, self.btn_dbc_collapse),
        }

    def is_sidebar_section_collapsed(self, section: str) -> bool:
        if section == "selected":
            return self.selected_panel.is_collapsed()
        return bool(self._sidebar_collapsed.get(section, False))

    def set_sidebar_section_collapsed(self, section: str, collapsed: bool) -> None:
        """折叠或展开预览左侧栏中的指定分区（blf / other / dbc），智能重分配垂直分栏高度。"""
        if section == "selected":
            self.selected_panel.set_collapsed(bool(collapsed), emit=True)
            return
        if section not in self._sidebar_collapsed:
            return
        flag = bool(collapsed)
        widgets = self._sidebar_section_widgets()
        order = ("blf", "other", "dbc")
        cur_sizes = list(self.preview_sidebar_splitter.sizes())
        if len(cur_sizes) == len(order):
            for idx, name in enumerate(order):
                if not self._sidebar_collapsed[name] and cur_sizes[idx] > 48:
                    self._sidebar_saved_heights[name] = int(cur_sizes[idx])

        self._sidebar_collapsed[section] = flag
        panel, body, btn = widgets[section]
        header_h = 34
        if body is not None:
            body.setVisible(not flag)
        btn.setIcon(ui_icons.icon("chevron-right" if flag else "chevron-down", size=15))

        if flag:
            panel.setMinimumHeight(header_h)
            panel.setMaximumHeight(header_h)
        else:
            panel.setMinimumHeight(self._sidebar_min_heights[section])
            panel.setMaximumHeight(16777215)

        expanded = [i for i, name in enumerate(order) if not self._sidebar_collapsed[name]]
        bottom_fill = getattr(self, "_preview_sidebar_bottom_fill", None)
        side_lay = getattr(self, "_preview_sidebar_layout", None)
        if not expanded:
            # 三栏全部折叠：锁定分栏器高度并展开底部占位，保证标题栏紧贴顶部不整体下移。
            collapsed_h = header_h * len(order) + self.preview_sidebar_splitter.handleWidth() * (len(order) - 1)
            self.preview_sidebar_splitter.setMaximumHeight(collapsed_h)
            self.preview_sidebar_splitter.setSizes([header_h] * len(order))
            if bottom_fill is not None and side_lay is not None:
                bottom_fill.setVisible(True)
                side_lay.setStretchFactor(self.preview_sidebar_splitter, 0)
                side_lay.setStretchFactor(bottom_fill, 1)
            return

        if bottom_fill is not None and side_lay is not None:
            bottom_fill.setVisible(False)
            side_lay.setStretchFactor(self.preview_sidebar_splitter, 1)
            side_lay.setStretchFactor(bottom_fill, 0)
        self.preview_sidebar_splitter.setMaximumHeight(16777215)

        sidebar_h = self.preview_sidebar.height() if self.preview_sidebar.height() > 160 else 0
        total_h = (
            sum(cur_sizes)
            if len(cur_sizes) == len(order) and sum(cur_sizes) > 160
            else max(420, sidebar_h or self.preview_sidebar_splitter.height() or 680)
        )
        new_sizes = [header_h if self._sidebar_collapsed[name] else 0 for name in order]
        used = sum(new_sizes)
        avail = max(len(expanded) * 90, total_h - used)
        saved = [max(self._sidebar_min_heights[order[i]], self._sidebar_saved_heights[order[i]]) for i in expanded]
        saved_sum = max(1, sum(saved))
        for i, sh in zip(expanded, saved):
            new_sizes[i] = max(self._sidebar_min_heights[order[i]], int(round(avail * sh / saved_sum)))
        self.preview_sidebar_splitter.setSizes(new_sizes)

    def _toggle_sidebar_section(self, section: str) -> None:
        self.set_sidebar_section_collapsed(section, not self._sidebar_collapsed.get(section, False))

    def _set_preview_sidebar_open(self, is_open: bool, *, animate: bool = True) -> None:
        was_open = self._preview_sidebar_open
        if was_open and not is_open and self.preview_sidebar.isVisible():
            cur_w = self.preview_sidebar.width()
            if cur_w >= 220:
                self._preview_sidebar_width = cur_w
        self._preview_sidebar_open = bool(is_open)
        if hasattr(self, "_menu_remove_file"):
            self._sync_command_menu_state()
        else:
            self._sync_workspace_menu_state()
        if hasattr(self, "btn_source_pill"):
            self.btn_source_pill.blockSignals(True)
            try:
                self.btn_source_pill.setChecked(self._preview_sidebar_open)
            finally:
                self.btn_source_pill.blockSignals(False)
            self.btn_source_pill.setIcon(
                ui_icons.icon(
                    "panel-left-filled" if self._preview_sidebar_open else "panel-left",
                    size=16,
                )
            )
        if self._preview_sidebar_open and self._plot_maximized:
            self._plot_maximized = False
            self.preview_workspace.set_maximized(False)
        self.preview_workspace.set_sidebar_open(self._preview_sidebar_open)
        target_w = max(220, int(self._preview_sidebar_width)) if self._preview_sidebar_open else 0
        dur = theme_tokens.effective_duration(theme_tokens.MOTION.base_ms) if animate else 0
        if self._sidebar_anim is not None:
            self._sidebar_anim.stop()
            self._sidebar_anim = None
        if dur <= 0:
            if hasattr(self.preview_workspace, "set_layout_animating"):
                self.preview_workspace.set_layout_animating(False)
            if self._preview_sidebar_open:
                self.preview_sidebar.setMinimumWidth(220)
                self.preview_sidebar.setMaximumWidth(16777215)
                self.preview_sidebar.show()
                total = max(target_w + 480, self.preview_splitter.width() or self.width())
                self.preview_splitter.setSizes([target_w, max(400, total - target_w)])
            else:
                self.preview_sidebar.setMinimumWidth(0)
                self.preview_sidebar.setMaximumWidth(0)
                self.preview_sidebar.hide()
            return
        start_w = self.preview_sidebar.width() if self.preview_sidebar.isVisible() else 0
        if self._preview_sidebar_open:
            self.preview_sidebar.setMinimumWidth(0)
            self.preview_sidebar.setMaximumWidth(start_w)
            self.preview_sidebar.show()
        else:
            self.preview_sidebar.setMinimumWidth(0)
            self.preview_sidebar.setMaximumWidth(start_w)
        if hasattr(self.preview_workspace, "set_layout_animating"):
            self.preview_workspace.set_layout_animating(True)
        anim = QPropertyAnimation(self.preview_sidebar, b"maximumWidth", self)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(start_w)
        anim.setEndValue(target_w)
        anim.setDuration(dur)

        def _done() -> None:
            if self._sidebar_anim is anim:
                self._sidebar_anim = None
            if self._preview_sidebar_open:
                self.preview_sidebar.setMinimumWidth(220)
                self.preview_sidebar.setMaximumWidth(16777215)
                total = max(target_w + 480, self.preview_splitter.width() or self.width())
                self.preview_splitter.setSizes([target_w, max(400, total - target_w)])
            else:
                self.preview_sidebar.hide()
            if hasattr(self.preview_workspace, "set_layout_animating"):
                self.preview_workspace.set_layout_animating(False)

        anim.finished.connect(_done)
        self._sidebar_anim = anim
        anim.start()

    # ----------------------------------------------------------- 主题与图标 ----
    def _refresh_settings_tooltip(self) -> None:
        cache_dir = self.preview_cache_dir or "系统临时目录（默认）"
        tip = (
            f"全局设置（外观 / 动效 / 缓存 / 诊断）\n"
            f"帧缓存上限：{self.preview_cache_budget_mb} MiB\n"
            f"缓存目录：{cache_dir}"
        )
        self.act_settings.setToolTip(tip)
        if hasattr(self, "btn_settings"):
            self.btn_settings.setToolTip(tip)

    def _sync_theme_button(self) -> None:
        is_dark = theme_tokens.get_mode() == theme_tokens.DARK_MODE
        if is_dark:
            self.btn_theme.setIcon(ui_icons.icon("sun", size=15))
            self.btn_theme.setToolTip("切换到浅色分析工作台模式（Light）")
        else:
            self.btn_theme.setIcon(ui_icons.icon("moon", size=15))
            self.btn_theme.setToolTip("切换到深色分析工作台模式（Dark）")

    def toggle_theme(self) -> None:
        next_mode = (theme_tokens.LIGHT_MODE
                     if theme_tokens.get_mode() == theme_tokens.DARK_MODE
                     else theme_tokens.DARK_MODE)
        origin = (self.btn_theme.mapTo(self, self.btn_theme.rect().center())
                  if hasattr(self, "btn_theme") else None)
        self.set_theme_mode(next_mode, persist=True, animate=True, origin=origin)

    def set_theme_mode(self, mode: str, *, persist: bool = True,
                       animate: bool = False, origin: QPoint | None = None) -> None:
        """实时切换深色 / 浅色双主题（批量冻结重绘 + 缓存 QSS/字体/图标，消除切换卡顿）。"""
        if self._theme_wipe_overlay is not None:
            self._theme_wipe_overlay.cancel()
            self._theme_wipe_overlay = None

        app = QApplication.instance()
        # 冻结整个窗口重绘，把全局 QSS + 子组件样式 + 图标更新合批为单次布局重绘，避免级联卡顿
        was_updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            if isinstance(app, QApplication):
                load_theme(app, mode)
            else:
                theme_tokens.set_mode(mode)
            if persist:
                theme_tokens.save_mode(theme_tokens.get_mode())
            self._refresh_theme_visuals()
            if hasattr(self, "preview_workspace"):
                self.preview_workspace.apply_theme()
            if hasattr(self, "event_search"):
                self.event_search.apply_theme()
            if hasattr(self, "mode_switch"):
                self.mode_switch.apply_theme()
            if hasattr(self, "btn_convert"):
                self.btn_convert.apply_theme()
            if hasattr(self, "convert_drawer") and self.convert_drawer.isVisible():
                self.convert_drawer.apply_theme()
            if hasattr(self, "export_formula_panel"):
                self.export_formula_panel.apply_theme()
            if hasattr(self, "slice_timeline"):
                self.slice_timeline.apply_theme()
            if hasattr(self, "settings_drawer") and self.settings_drawer.isVisible():
                self.settings_drawer.apply_theme()
            if hasattr(self, "toast"):
                self.toast.apply_theme()
            if hasattr(self, "_settings_scrim") and self._settings_scrim.isVisible():
                self._settings_scrim.update()
            # 仅同步亮/暗按钮选中态，不在此处触发同步磁盘 os.walk 缓存目录扫描
            if hasattr(self, "btn_settings_light") and hasattr(self, "btn_settings_dark"):
                self._settings_sync_guard = True
                try:
                    is_dark = theme_tokens.get_mode() == theme_tokens.DARK_MODE
                    self.btn_settings_light.setChecked(not is_dark)
                    self.btn_settings_dark.setChecked(is_dark)
                finally:
                    self._settings_sync_guard = False
        finally:
            self.setUpdatesEnabled(was_updates)
            if was_updates:
                self.update()
        # 延迟刷新当前隐藏的转换参数抽屉，不阻塞本次切主题首帧（绑定 self，销毁自动取消）
        if hasattr(self, "convert_drawer") and not self.convert_drawer.isVisible():
            def _apply_convert_drawer_theme() -> None:
                if self._closing:
                    return
                try:
                    self.convert_drawer.apply_theme()
                except RuntimeError:
                    pass
            QTimer.singleShot(60, self, _apply_convert_drawer_theme)

    def _refresh_theme_visuals(self) -> None:
        """主题切换后重绘全窗口所有矢量图标、应用浅/深色窗口图标与按状态着色的树项。"""
        pal = theme_tokens.current()
        app_inst = QApplication.instance()
        if isinstance(app_inst, QApplication):
            apply_app_icon(app_inst, theme_mode=pal.mode)
            self.setWindowIcon(app_inst.windowIcon())
        self.act_add_blf.setIcon(ui_icons.icon("folder-plus"))
        self.act_preview.setIcon(ui_icons.icon("waveform"))
        self.act_export_html.setIcon(ui_icons.icon("export-html"))
        self.act_add_channel.setIcon(ui_icons.icon("plus-circle"))
        self.act_clear_dbc.setIcon(ui_icons.icon("trash"))
        self.act_save_config.setIcon(ui_icons.icon("save"))
        self.act_load_config.setIcon(ui_icons.icon("folder-open"))
        self.act_delete_config.setIcon(ui_icons.icon("trash"))
        self.act_import_config.setIcon(ui_icons.icon("folder-plus"))
        self.act_export_config.setIcon(ui_icons.icon("download"))
        self.act_settings.setIcon(ui_icons.icon("gear"))
        self.act_open_logs.setIcon(ui_icons.icon("terminal"))
        for act, icon_name in getattr(self, "_menu_icon_bindings", ()):
            act.setIcon(ui_icons.icon(icon_name, size=14))
        self.btn_presets.setIcon(ui_icons.icon("bookmark", size=14))
        self.btn_settings.setIcon(ui_icons.icon("gear", size=15))
        if hasattr(self, "btn_source_pill"):
            self.btn_source_pill.setIcon(
                ui_icons.icon(
                    "panel-left-filled" if self._preview_sidebar_open else "panel-left",
                    size=16,
                )
            )
        if hasattr(self, "btn_pin_sidebar"):
            self.btn_pin_sidebar.setIcon(
                ui_icons.icon("pin-filled" if self._sidebar_pinned else "pin", size=14)
            )
        self.btn_queue_more.setIcon(ui_icons.icon("more", size=15))
        self.btn_queue_remove.setIcon(ui_icons.icon("remove", size=15))
        self.btn_add_channel.setIcon(ui_icons.icon("plus-circle", size=15))
        self.btn_tree_more.setIcon(ui_icons.icon("more", size=15))
        self.btn_remove_selected.setIcon(ui_icons.icon("remove", size=14))
        self.btn_clear_files.setIcon(ui_icons.icon("trash", size=14))
        self._act_expand_all.setIcon(ui_icons.icon("expand-all", size=14))
        self._act_collapse_all.setIcon(ui_icons.icon("collapse-all", size=14))
        self._act_rescan.setIcon(ui_icons.icon("scan", size=14))
        self.btn_convert_params.setIcon(ui_icons.icon("sliders-h", size=14))
        self.btn_cancel_task.setIcon(ui_icons.icon("x", size=14, color=pal.error))
        self.btn_blf_accordion_add.setIcon(ui_icons.icon("folder-plus", size=13))
        if hasattr(self, "btn_blf_more"):
            self.btn_blf_more.setIcon(ui_icons.icon("more", size=14))
        if hasattr(self, "btn_blf_side_sort"):
            self.btn_blf_side_sort.setIcon(ui_icons.icon("sliders-h", size=14))
        if hasattr(self, "btn_blf_side_remove"):
            self.btn_blf_side_remove.setIcon(ui_icons.icon("remove", size=15))
        self.btn_blf_side_clear.setIcon(ui_icons.icon("trash", size=15))
        self.btn_blf_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._sidebar_collapsed.get("blf") else "chevron-down", size=15)
        )
        self.btn_dbc_collapse.setIcon(
            ui_icons.icon("chevron-right" if self._sidebar_collapsed.get("dbc") else "chevron-down", size=15)
        )
        if hasattr(self, "btn_external_collapse"):
            self.btn_external_collapse.setIcon(
                ui_icons.icon(
                    "chevron-right" if self._sidebar_collapsed.get("other") else "chevron-down",
                    size=15,
                )
            )
            self.btn_external_add.setIcon(ui_icons.icon("folder-plus", size=13))
            self.btn_external_more.setIcon(ui_icons.icon("more", size=14))
        self.preview_btn_add_dbc.setIcon(ui_icons.icon("file-dbc", size=14))
        self._sync_parse_toggle_buttons()
        self.preview_btn_tree_more.setIcon(ui_icons.icon("more", size=15))
        self._act_check_visible.setIcon(ui_icons.icon("file-dbc", size=13))
        self._act_uncheck_all.setIcon(ui_icons.icon("remove", size=13))
        self._search_action.setIcon(ui_icons.icon("search", size=14, color=pal.icon_search))
        self._preview_search_action.setIcon(ui_icons.icon("search", size=13, color=pal.icon_search))
        self.btn_settings_logs.setIcon(ui_icons.icon("terminal", size=13))
        self.btn_settings_cfg.setIcon(ui_icons.icon("folder-open", size=13))
        self.lbl_settings_error.setStyleSheet(f"color: {pal.error};")
        self.file_tree.refresh_theme_icon()
        if hasattr(self, "blf_side_list"):
            x_ico = ui_icons.icon("x", size=11)
            for row_idx in range(self.blf_side_list.count()):
                li = self.blf_side_list.item(row_idx)
                row_w = self.blf_side_list.itemWidget(li) if li is not None else None
                if row_w is not None:
                    rm_btn = row_w.findChild(QToolButton, "blfMiniRemoveBtn")
                    if rm_btn is not None:
                        rm_btn.setIcon(x_ico)
        self._sync_theme_button()

        # 刷新文件状态列前景色
        for entry in self.entries:
            if entry.item is not None:
                entry.item.setForeground(2, _status_color(entry.status))

        # 刷新信号树通道 / DBC 节点语义色与图标
        self._checks_guard = True
        try:
            for row in range(self.signal_model.rowCount()):
                ch_item = self.signal_model.item(row)
                if ch_item is None:
                    continue
                ch_text = ch_item.text()
                if "失败" in ch_text or "缺失" in ch_text:
                    ch_item.setForeground(QColor(pal.error))
                elif "无帧观测" in ch_text:
                    ch_item.setForeground(QColor(pal.text_muted))
                else:
                    ch_item.setData(None, Qt.ItemDataRole.ForegroundRole)
                for idx in range(ch_item.rowCount()):
                    sub = ch_item.child(idx)
                    if sub is None or sub.data(NODE_ROLE) != NODE_DBC:
                        continue
                    sub_text = sub.text()
                    if DBC_STATUS_FAIL in sub_text or "缺失" in sub_text:
                        sub.setForeground(QColor(pal.error))
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.error))
                    elif DBC_STATUS_OK in sub_text:
                        sub.setForeground(QColor(pal.success))
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.success))
                    else:
                        sub.setData(None, Qt.ItemDataRole.ForegroundRole)
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.accent))
        finally:
            self._checks_guard = False

        self.signal_view.viewport().update()
        self.file_tree.viewport().update()

    def _connect_signals(self) -> None:
        # 顶栏与全局动作
        self.mode_switch.mode_changed.connect(lambda m: self.switch_workspace(m, animate=True))
        if hasattr(self, "btn_source_pill"):
            self.btn_source_pill.clicked.connect(
                lambda checked=False: self._set_preview_sidebar_open(bool(checked), animate=True)
            )
        if hasattr(self, "btn_pin_sidebar"):
            self.btn_pin_sidebar.toggled.connect(self._on_pin_sidebar_toggled)
        self.btn_settings.clicked.connect(self.open_settings_dialog)
        self.btn_theme.clicked.connect(self.toggle_theme)
        self.act_add_blf.triggered.connect(self.add_blf_dialog)
        self.btn_parse.clicked.connect(self.start_parse_signals)
        self.act_clear_dbc.triggered.connect(self.clear_dbc_bindings)
        self.act_preview.triggered.connect(self.start_plot_preview)
        self.act_export_html.triggered.connect(self.start_export_html)
        self.act_add_channel.triggered.connect(self.add_channel_dialog)
        self.act_save_config.triggered.connect(self.save_config_dialog)
        self.act_load_config.triggered.connect(self.load_config_dialog)
        self.act_delete_config.triggered.connect(self.delete_config_dialog)
        self.act_import_config.triggered.connect(self.import_config_dialog)
        self.act_export_config.triggered.connect(self.export_config_dialog)
        self.act_settings.triggered.connect(self.open_settings_dialog)
        self.act_open_logs.triggered.connect(self.open_log_dir)

        # 预览左侧栏（双栏可拖拽/可折叠分栏：BLF 文件 / DBC 信号） + 嵌入 PreviewWorkspace（含右侧图例）
        self.btn_blf_collapse.clicked.connect(lambda: self._toggle_sidebar_section("blf"))
        self.btn_external_collapse.clicked.connect(lambda: self._toggle_sidebar_section("other"))
        self.btn_dbc_collapse.clicked.connect(lambda: self._toggle_sidebar_section("dbc"))
        self.btn_external_add.clicked.connect(self.add_external_data_dialog)
        self.btn_blf_accordion_add.clicked.connect(self.add_blf_dialog)
        self.btn_blf_empty_add.clicked.connect(self.add_blf_dialog)
        self.btn_blf_parse_toggle.clicked.connect(self._toggle_parse_blf)
        self.btn_blf_side_remove.clicked.connect(self._remove_selected_preview_blf)
        self.btn_blf_side_clear.clicked.connect(self.clear_files)
        self.blf_side_list.files_dropped.connect(self.add_blf_paths)
        self.blf_side_list.remove_paths_requested.connect(self._remove_files_by_paths)
        self.blf_side_list.clear_requested.connect(self.clear_files)
        self.blf_side_list.sort_requested.connect(lambda m: self.sort_blf_files(m, notify=True))
        self.blf_side_list.itemSelectionChanged.connect(self._sync_blf_selection_buttons)
        self.blf_side_list.drop_hover_changed.connect(self._set_blf_drop_active)

        self.preview_btn_add_dbc.clicked.connect(self.add_dbc_quick_dialog)
        self.preview_search_edit.textChanged.connect(self._on_preview_search_changed)
        self._dbc_filter_controls = DbcFilterControls(
            self.signal_proxy,
            (self.btn_preview_flt_all, self.preview_btn_hide_zero, self.preview_btn_only_checked),
            (self.btn_convert_flt_all, self.btn_hide_zero, self.btn_only_checked),
        )
        self.signal_proxy.filter_mode_changed.connect(self._refresh_dbc_filter_view)
        self.preview_btn_rescan.clicked.connect(self._toggle_parse_dbc)
        self.btn_queue_parse_toggle.clicked.connect(self._toggle_parse_blf)
        self.btn_convert_dbc_parse.clicked.connect(self._toggle_parse_dbc)
        self.file_tree.itemSelectionChanged.connect(self._sync_blf_selection_buttons)
        self.preview_splitter.splitterMoved.connect(self._on_preview_splitter_moved)

        self.selected_panel.visibility_toggled.connect(self._on_selected_visibility_toggled)
        self.selected_panel.all_visibility_toggled.connect(self._on_selected_all_visibility_toggled)
        self.selected_panel.remove_requested.connect(self._on_selected_remove_requested)
        self.selected_panel.clear_all_requested.connect(self._on_selected_clear_all)
        self.selected_panel.color_changed.connect(self._on_selected_color_changed)
        self.selected_panel.signal_selected.connect(self._on_selected_signal_clicked)
        self.selected_panel.signal_hovered.connect(self._on_selected_signal_hovered)
        self.selected_panel.signal_double_clicked.connect(self._on_selected_double_clicked)
        self.selected_panel.signals_dropped.connect(self._on_signals_dragged_in)
        self.selected_panel.order_changed.connect(self._on_selected_order_changed)
        self.selected_panel.locate_requested.connect(self._locate_signal_in_tree)
        self.selected_panel.quick_add_loaded_requested.connect(self._open_quick_add_loaded_dialog)
        self.selected_panel.computed_add_requested.connect(lambda: self._open_computed_signal_dialog(None))
        self.selected_panel.computed_edit_requested.connect(self._open_computed_signal_dialog)
        self.selected_panel.computed_delete_requested.connect(self._delete_computed_signal)

        self.preview_workspace.sidebar_toggle_requested.connect(self._toggle_preview_sidebar)
        self.preview_workspace.maximize_toggle_requested.connect(self._toggle_plot_maximize)
        self.preview_workspace.drawer.visibility_changed.connect(self._on_preview_drawer_visibility_sync)
        self.preview_workspace.start_preview_requested.connect(self.start_plot_preview)
        self.preview_workspace.cancel_preview_requested.connect(self.cancel_current_task)
        self.preview_workspace.signals_dropped.connect(
            lambda keys: self._on_signals_dragged_in(keys, -1)
        )
        self.preview_workspace.quick_add_signals_requested.connect(self._on_quick_add_loaded_signals)
        self.preview_workspace.copy_from_tab_requested.connect(self._on_copy_signals_from_tab)
        self.preview_workspace.export_html_requested.connect(self.start_export_html)
        self.preview_workspace.refresh_requested.connect(self.start_plot_preview)
        self.preview_workspace.plot_state_changed.connect(self._sync_plot_state_to_tree)
        self.preview_workspace.settings_changed.connect(self._on_preview_settings_changed)
        self.preview_workspace.time_format_changed.connect(self._on_preview_time_format_changed)
        self.preview_workspace.budget_retry_requested.connect(self._on_preview_budget_retry)
        self.preview_workspace.reduce_selection_requested.connect(self._on_preview_reduce_selection)
        self.preview_workspace.no_cache_requested.connect(self._on_preview_no_cache)
        self.preview_workspace.ref_line_deleted.connect(self._on_ref_line_deleted)
        self.preview_workspace.new_computed_requested.connect(lambda: self._open_computed_signal_dialog(None))
        self.preview_workspace.computed_edit_requested.connect(self._open_computed_signal_dialog)
        self.preview_workspace.computed_delete_requested.connect(self._delete_computed_signal)
        self.preview_workspace.remove_signals_requested.connect(self._on_selected_remove_requested)
        self.preview_workspace.set_right_sidebar_pinned(self._right_sidebar_pinned, emit=False)
        self.preview_workspace.right_sidebar_pin_changed.connect(self._on_pin_right_sidebar_toggled)

        ts = self.preview_workspace.tab_strip
        ts.set_tabs([t.title for t in self._view_tabs], self._active_tab_index)
        ts.current_changed.connect(self.switch_view_tab)
        ts.new_tab_requested.connect(self.create_view_tab)
        ts.close_tab_requested.connect(self.close_view_tab)
        ts.close_other_tabs_requested.connect(self.close_other_view_tabs)
        ts.duplicate_tab_requested.connect(self.duplicate_view_tab)
        ts.rename_tab_requested.connect(self.rename_view_tab)
        ts.tab_moved.connect(self.move_view_tab)
        ts.link_time_toggled.connect(self._on_link_time_toggled)

        if hasattr(self, "frequent_signals_bar"):
            self.frequent_signals_bar.signal_clicked.connect(self._on_frequent_signal_clicked)
            self.frequent_signals_bar.signal_dismissed.connect(self._on_frequent_signal_dismissed)
            self.frequent_signals_bar.hide_bar_requested.connect(self._on_frequent_bar_hide_requested)
            self.frequent_signals_bar.clear_history_requested.connect(self._on_clear_signal_history)

        # 转换模式 BLF 队列 + 信号树 + 参数抽屉
        self.file_tree.files_dropped.connect(self.add_blf_paths)
        self.file_tree.remove_requested.connect(self.remove_selected_files)
        self.file_tree.clear_requested.connect(self.clear_files)
        self.btn_queue_remove.clicked.connect(self.remove_selected_files)
        self.btn_remove_selected.triggered.connect(self.remove_selected_files)
        self.btn_clear_files.triggered.connect(self.clear_files)
        self.btn_add_blf_dashed.clicked.connect(self.add_blf_dialog)

        self.search_edit.textChanged.connect(self._on_search_changed)
        self.btn_add_channel.clicked.connect(self.add_channel_dialog)
        self._act_expand_all.triggered.connect(self.signal_view.expandAll)
        self._act_collapse_all.triggered.connect(self._collapse_to_channels)
        self._act_check_visible.triggered.connect(self.check_visible_items)
        self._act_uncheck_all.triggered.connect(self.uncheck_all_items)
        self._act_rescan.triggered.connect(self.start_parse_signals)
        self.chk_select_all.clicked.connect(self._on_select_all_clicked)

        self.signal_model.itemChanged.connect(self._on_item_changed)
        self.signal_view.customContextMenuRequested.connect(self._on_signal_context_menu)
        self.signal_view.eye_clicked.connect(self._on_signal_eye_clicked)
        self.signal_view.signal_hovered.connect(self._on_signal_hovered)
        self.signal_view.doubleClicked.connect(self._on_signal_double_clicked)
        self.signal_view.external_files_dropped.connect(self._handle_external_files_drop)
        self.signal_view.drop_channel_hovered.connect(self._on_drop_channel_hovered)

        self.btn_convert_params.toggled.connect(self._on_convert_params_toggled)
        self.convert_drawer.visibility_changed.connect(self._on_convert_drawer_visibility_changed)
        self.btn_cancel_task.clicked.connect(self.cancel_current_task)
        self.btn_convert.clicked.connect(self._on_convert_button_clicked)

        self.chk_split.toggled.connect(lambda _c: self._sync_resample_hint())
        self.combo_resample.currentIndexChanged.connect(lambda _i: self._sync_resample_hint())
        self.combo_fill.currentIndexChanged.connect(self._on_fill_changed)
        self.combo_format.currentIndexChanged.connect(lambda _i: self._on_export_option_changed())
        self.combo_time_format.currentIndexChanged.connect(self._on_combo_time_format_changed)
        self.chk_time_range.toggled.connect(self._on_time_range_changed)
        self.btn_slice_rel.clicked.connect(lambda: self._set_slice_time_mode("relative"))
        self.btn_slice_abs.clicked.connect(lambda: self._set_slice_time_mode("absolute"))
        self.slice_timeline.range_changed.connect(self._on_timeline_slider_changed)
        self.spin_time_start.valueChanged.connect(lambda _v: self._on_rel_spin_changed())
        self.spin_time_end.valueChanged.connect(lambda _v: self._on_rel_spin_changed())
        self.dt_time_start.dateTimeChanged.connect(lambda _dt: self._on_abs_dt_changed())
        self.dt_time_end.dateTimeChanged.connect(lambda _dt: self._on_abs_dt_changed())
        self.btn_range_from_view.clicked.connect(self._fill_time_range_from_view)
        self.btn_range_from_ab.clicked.connect(self._fill_time_range_from_ab)
        self.chk_decode_enum_text.toggled.connect(lambda _c: self._on_export_option_changed())
        self.chk_export_computed.toggled.connect(lambda _c: self._on_export_option_changed())
        self.btn_export_open_formula.clicked.connect(
            lambda _checked=False: self._open_computed_signal_dialog(None)
        )
        self.export_formula_panel.edit_requested.connect(self._open_computed_signal_dialog)
        self.export_formula_panel.new_requested.connect(
            lambda: self._open_computed_signal_dialog(None)
        )

        # 全局设置抽屉
        self.settings_drawer.visibility_changed.connect(self._on_settings_drawer_visibility_changed)
        if hasattr(self.settings_drawer, "pinned_changed"):
            self.settings_drawer.pinned_changed.connect(self._on_settings_drawer_pinned_changed)
        if hasattr(self.settings_drawer, "width_changed"):
            self.settings_drawer.width_changed.connect(self._reposition_settings_drawer)
        # 左侧栏取消固定时，点击画布/工作区自动折叠左侧栏
        if hasattr(self, "preview_workspace"):
            for target in (
                getattr(self.preview_workspace, "canvas", None),
                getattr(self.preview_workspace, "xy_canvas", None),
                getattr(self.preview_workspace, "empty_state", None),
            ):
                if target is not None:
                    target.installEventFilter(self)
            scroll = getattr(self.preview_workspace, "scroll", None)
            if scroll is not None and scroll.viewport() is not None:
                scroll.viewport().installEventFilter(self)
        self.btn_settings_light.clicked.connect(
            lambda: self._on_settings_theme_clicked(theme_tokens.LIGHT_MODE))
        self.btn_settings_dark.clicked.connect(
            lambda: self._on_settings_theme_clicked(theme_tokens.DARK_MODE))
        self.btn_lang_auto.clicked.connect(lambda: self.set_language_mode("auto", persist=True))
        self.btn_lang_zh.clicked.connect(lambda: self.set_language_mode("zh", persist=True))
        self.btn_lang_en.clicked.connect(lambda: self.set_language_mode("en", persist=True))
        self.chk_reduce_motion.toggled.connect(self._on_reduce_motion_toggled)
        self.chk_restore_workspace.toggled.connect(self._on_restore_workspace_toggled)
        self.chk_frequent_signals.toggled.connect(self._on_frequent_signals_toggled)
        self.btn_clear_signal_history.clicked.connect(self._on_clear_signal_history)
        self.chk_auto_check_updates.toggled.connect(self._on_auto_check_updates_toggled)
        self.btn_settings_check_update.clicked.connect(lambda: self.check_for_updates(manual=True))
        self.btn_settings_copy_diag.clicked.connect(self._on_copy_diagnostics)
        self.btn_settings_shortcuts.clicked.connect(self.open_shortcuts_dialog)
        self.btn_settings_github.clicked.connect(self._on_open_github)
        if hasattr(self, "btn_shortcuts"):
            self.btn_shortcuts.clicked.connect(self.open_shortcuts_dialog)
        if hasattr(self, "btn_update_badge"):
            self.btn_update_badge.clicked.connect(self._open_update_dialog)
        self.edit_settings_cache_dir.textChanged.connect(
            lambda _t: self._refresh_settings_cache_usage())
        self.btn_settings_pick_dir.clicked.connect(self._on_settings_pick_cache_dir)
        self.btn_settings_clear_cache.clicked.connect(self._on_settings_clear_cache)
        self.btn_settings_save_cache.clicked.connect(self._on_settings_save_cache)
        self.btn_settings_logs.clicked.connect(self.open_log_dir)
        self.btn_settings_cfg.clicked.connect(self.open_config_dir)

    def _setup_shortcuts(self) -> None:
        """高频操作快捷键（其余快捷键由顶部菜单 QAction 统一承载，避免重复绑定冲突）。"""
        sc_convert = QShortcut(QKeySequence("Ctrl+Return"), self)
        sc_convert.activated.connect(self._on_primary_action_shortcut)
        sc_convert_enter = QShortcut(QKeySequence("Ctrl+Enter"), self)
        sc_convert_enter.activated.connect(self._on_primary_action_shortcut)

    def open_shortcuts_dialog(self) -> None:
        """打开快捷键与操作速查弹窗。"""
        if self.quiet_dialogs:
            return
        dlg = ShortcutsDialog(self)
        dlg.exec()

    def _alert_if_background(self) -> None:
        """长时间任务（转换 / 预览 / 导出）完成时，若窗口不在前台则温和闪烁任务栏/Dock 提醒。"""
        if self.quiet_dialogs or QApplication.platformName() == "offscreen":
            return
        if not self.isActiveWindow():
            QApplication.alert(self, 0)

    def _on_ctrl_tab_shortcut(self) -> None:
        if self._workspace_mode == "preview" and len(self._view_tabs) > 1:
            self.switch_view_tab((self._active_tab_index + 1) % len(self._view_tabs))
        else:
            self.switch_workspace(
                "convert" if self._workspace_mode == "preview" else "preview", animate=True
            )

    def _on_ctrl_shift_tab_shortcut(self) -> None:
        if self._workspace_mode == "preview" and len(self._view_tabs) > 1:
            self.switch_view_tab((self._active_tab_index - 1) % len(self._view_tabs))

    def _on_primary_action_shortcut(self) -> None:
        """Ctrl+Enter：预览模式下启动/刷新波形预览，转换模式下启动转换。"""
        if self._workspace_mode == "preview":
            if self.entries and self.build_selection() and not self._is_busy():
                self.start_plot_preview()
        else:
            self._on_convert_button_clicked()

    def _focus_search_edit(self) -> None:
        if self._workspace_mode == "preview":
            if not self._preview_sidebar_open:
                self._set_preview_sidebar_open(True, animate=True)
            if self._sidebar_collapsed.get("dbc"):
                self.set_sidebar_section_collapsed("dbc", False)
            self.preview_search_edit.setFocus()
            self.preview_search_edit.selectAll()
        else:
            self.search_edit.setFocus()
            self.search_edit.selectAll()

    def _collapse_to_channels(self) -> None:
        self.signal_view.collapseAll()
        self.signal_view.expandToDepth(0)
        self._update_dbc_expand_button()

    # ---- 标题栏「一键全部折叠 / 展开子项」按钮（其他数据 & DBC 信号共用） ----
    def _update_external_expand_button(self) -> None:
        panel = getattr(self, "external_data_panel", None)
        btn = getattr(self, "btn_external_expand", None)
        if panel is None or btn is None:
            return
        sidebar_tree_toggle.set_expand_toggle_state(
            btn, panel.is_all_expanded(), enabled=panel.has_expandable_signals(),
        )

    def _on_external_expansion_changed(self, _all_expanded: bool = False) -> None:
        self._update_external_expand_button()

    def _toggle_external_all_expanded(self) -> None:
        panel = getattr(self, "external_data_panel", None)
        if panel is None or not panel.has_expandable_signals():
            return
        if panel.is_all_expanded():
            panel.collapse_all()
        else:
            panel.expand_all()
        self._update_external_expand_button()

    def _update_dbc_expand_button(self) -> None:
        btn = getattr(self, "btn_dbc_expand", None)
        view = getattr(self, "signal_view", None)
        if btn is None or view is None:
            return
        model = view.model()
        has_rows = model is not None and model.rowCount() > 0
        sidebar_tree_toggle.set_expand_toggle_state(
            btn, sidebar_tree_toggle.proxy_tree_all_expanded(view), enabled=has_rows,
        )

    def _on_dbc_tree_expansion_changed(self, *_args) -> None:
        timer = getattr(self, "_dbc_expand_state_timer", None)
        if timer is not None:
            timer.start(20)
        else:
            self._update_dbc_expand_button()

    def _toggle_dbc_all_expanded(self) -> None:
        view = getattr(self, "signal_view", None)
        if view is None:
            return
        if sidebar_tree_toggle.proxy_tree_all_expanded(view):
            self._collapse_to_channels()
        else:
            view.expandAll()
        self._update_dbc_expand_button()

    def _pref_dir(self, key: str, fallback: str = "") -> str:
        raw = str(self._ui_prefs.get(key) or "").strip()
        if raw and os.path.isdir(raw):
            return raw
        return fallback

    def _remember_dir(self, key: str, path: str) -> None:
        if not path:
            return
        folder = path if os.path.isdir(path) else str(Path(path).parent)
        if folder and os.path.isdir(folder):
            self._ui_prefs[key] = folder
            theme_tokens.save_ui_prefs({key: folder})

    def _restore_window_prefs(self) -> None:
        """恢复上次主窗口尺寸与分栏比例（按当前屏幕可用区做越界保护）。"""
        prefs = self._ui_prefs
        geom = prefs.get("main_window")
        if isinstance(geom, dict):
            w = int(geom.get("w") or 0)
            h = int(geom.get("h") or 0)
            if w >= 1000 and h >= 640:
                app = QApplication.instance()
                screen = app.primaryScreen() if isinstance(app, QApplication) else None
                if screen is not None:
                    avail = screen.availableGeometry()
                    w = min(w, avail.width())
                    h = min(h, avail.height())
                self.resize(w, h)
        sizes = prefs.get("main_splitter")
        if (isinstance(sizes, list) and len(sizes) == 2
                and all(isinstance(v, (int, float)) and v >= 200 for v in sizes)):
            self.convert_splitter.setSizes([int(sizes[0]), int(sizes[1])])
        p_sizes = prefs.get("preview_splitter")
        if (isinstance(p_sizes, list) and len(p_sizes) == 2
                and all(isinstance(v, (int, float)) and v >= 220 for v in p_sizes)):
            self._preview_sidebar_width = int(p_sizes[0])
            self.preview_splitter.setSizes([int(p_sizes[0]), int(p_sizes[1])])
        ps_sizes = prefs.get("preview_sidebar_splitter")
        if (isinstance(ps_sizes, list) and len(ps_sizes) in (2, 3)
                and all(isinstance(v, (int, float)) and v >= 34 for v in ps_sizes)):
            names = ("blf", "dbc") if len(ps_sizes) == 2 else ("blf", "other", "dbc")
            for name, val in zip(names, ps_sizes):
                if int(val) >= 76:
                    self._sidebar_saved_heights[name] = int(val)
            if len(ps_sizes) == 2:
                # 旧版仅保存 BLF / DBC 两栏高度，为新增的「其他数据」栏补默认值
                ps_sizes = [ps_sizes[0], self._sidebar_saved_heights["other"], ps_sizes[1]]
            self.preview_sidebar_splitter.setSizes([int(v) for v in ps_sizes])
        ps_collapsed = prefs.get("preview_sidebar_collapsed")
        if isinstance(ps_collapsed, dict):
            for name in ("blf", "other", "dbc"):
                if ps_collapsed.get(name) is True:
                    self.set_sidebar_section_collapsed(name, True)

    def _save_window_prefs(self) -> None:
        try:
            patch = {
                "main_window": {"w": int(self.width()), "h": int(self.height())},
                "main_splitter": [int(v) for v in self.convert_splitter.sizes()],
                "preview_sidebar_collapsed": dict(self._sidebar_collapsed),
            }
            if self._preview_sidebar_open and self.preview_sidebar.isVisible():
                p_sizes = [int(v) for v in self.preview_splitter.sizes()]
                if len(p_sizes) == 2 and p_sizes[0] >= 220:
                    patch["preview_splitter"] = p_sizes
            ps_sizes = [int(v) for v in self.preview_sidebar_splitter.sizes()]
            if len(ps_sizes) == 3 and all(v >= 34 for v in ps_sizes):
                patch["preview_sidebar_splitter"] = ps_sizes
            self._ui_prefs.update(patch)
            theme_tokens.save_ui_prefs(patch)
        except Exception:  # noqa: BLE001
            pass

    def _is_blf_scanning(self) -> bool:
        return bool(self.scan_worker and self.scan_worker.isRunning())

    def _is_dbc_parsing(self) -> bool:
        return bool(self.dbc_worker and self.dbc_worker.isRunning())

    def _is_export_or_preview_busy(self) -> bool:
        return bool(self.convert_worker and self.convert_worker.isRunning()) or bool(
            self.plot_worker and self.plot_worker.isRunning())

    def _is_busy(self) -> bool:
        return self._is_export_or_preview_busy() or self._is_blf_scanning() or self._is_dbc_parsing()

    def _notify_preview_inputs_changed(self) -> None:
        if hasattr(self, "btn_convert") and self.btn_convert.state() == "done":
            self.btn_convert.set_idle("开始转换")
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return
        try:
            ws.mark_inputs_stale("BLF 或 DBC 输入已变更，当前波形基于旧快照，请点击刷新。")
        except RuntimeError:
            pass

    def _schedule_auto_parse(self) -> None:
        """已取消自动解析：BLF 与 DBC 均通过顶部 ▶/■ 按钮或右键手动触发解析。"""
        return

    def _on_auto_parse_timeout(self) -> None:
        return

    def _on_auto_preview_timeout(self) -> None:
        # 预览加载已改为显式点击「开始预览」，绝不自动触发 BLF 解码导入
        return

    def _on_convert_params_toggled(self, checked: bool) -> None:
        if checked:
            self.convert_drawer.open_page("params", animate=True)
        else:
            self.convert_drawer.close_drawer(animate=True)

    def _on_convert_drawer_visibility_changed(self, visible: bool) -> None:
        self.btn_convert_params.blockSignals(True)
        try:
            self.btn_convert_params.setChecked(bool(visible))
        finally:
            self.btn_convert_params.blockSignals(False)
        self._sync_convert_params_summary()

    def _sync_convert_params_summary(self) -> None:
        self._sync_format_tiles()
        fmt_short = {"csv": "CSV", "parquet": "Parquet", "xlsx": "Excel"}.get(
            FORMAT_CHOICES[max(0, self.combo_format.currentIndex())][1], "CSV")
        drawer_open = hasattr(self, "convert_drawer") and self.convert_drawer.is_open()
        if drawer_open:
            label = "参数"
        else:
            parts = ["参数", fmt_short]
            if not self.chk_split.isChecked():
                hz = RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1]
                parts.append(f"{int(hz)}Hz" if hz else "宽表")
            label = " · ".join(parts)
        if hasattr(self, "btn_convert_params"):
            self.btn_convert_params.setText(label)
        self._sync_export_estimate()

    def _sync_export_estimate(self, *, checked: int | None = None) -> None:
        if not hasattr(self, "lbl_export_estimate"):
            return
        files = len(self.entries)
        if checked is None:
            checked = len(self._checked_keys_cache or ())
        fmt = FORMAT_CHOICES[max(0, self.combo_format.currentIndex())][1].upper()
        split_txt = "按报文拆表" if self.chk_split.isChecked() else "单张宽表"
        lines = [f"{files} 个 BLF 文件 · 已选 {checked} 个信号", f"{fmt} · {split_txt}"]
        t_start, t_end = self._export_time_range()
        if hasattr(self, "chk_time_range") and self.chk_time_range.isChecked():
            s_str = f"{(t_start or 0.0):.3f}s"
            e_str = f"{t_end:.3f}s" if t_end is not None else "末尾"
            if t_end is not None and t_start is not None and t_end > t_start:
                lines.append(f"截取 {s_str} – {e_str} (Δ {t_end - t_start:.3f}s)")
            else:
                lines.append(f"截取 {s_str} – {e_str}")
        ws = getattr(self, "preview_workspace", None)
        formula_count = len(ws.computed_specs()) if (ws is not None and hasattr(ws, "computed_specs")) else 0
        if formula_count:
            computed_on = bool(
                hasattr(self, "chk_export_computed") and self.chk_export_computed.isChecked()
            )
            lines.append(
                f"ƒ 公式 {formula_count} 个 · {'随导出' if computed_on else '全局导出关闭'}"
            )
        i18n.set_text(self.lbl_export_estimate, "\n".join(lines))

    def set_language_mode(self, pref: str, *, persist: bool = True) -> None:
        """切换界面语言（``auto`` / ``zh`` / ``en``），实时刷新整个主窗口并按需写入设置。"""
        i18n.set_language_pref(pref)
        if persist:
            try:
                cur = preset_store.read_settings()
                cur["language"] = i18n.get_language_pref()
                preset_store.save_settings(cur)
                self._cache_settings = cur
            except Exception:  # noqa: BLE001
                pass
        self.apply_language()

    def apply_language(self) -> None:
        """实时同步主窗口、波形工作区与设置抽屉的全部文案至当前语言。"""
        was_updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            pref = i18n.get_language_pref()
            for btn, key in (
                (getattr(self, "btn_lang_auto", None), "auto"),
                (getattr(self, "btn_lang_zh", None), "zh"),
                (getattr(self, "btn_lang_en", None), "en"),
            ):
                if btn is not None:
                    btn.blockSignals(True)
                    btn.setChecked(pref == key)
                    btn.blockSignals(False)
            i18n.translate_widget_tree(self)
            if hasattr(self, "preview_workspace"):
                self.preview_workspace.apply_language()
            if hasattr(self, "event_search"):
                self.event_search.apply_language()
            if hasattr(self, "export_formula_panel"):
                self.export_formula_panel.apply_language()
            if hasattr(self, "external_data_panel"):
                self.external_data_panel.apply_language()
            self._sync_export_estimate()
            self._update_sidebar_compact_headers()
            if hasattr(self, "mode_switch"):
                self.mode_switch.updateGeometry()
                self.mode_switch.update()
        finally:
            self.setUpdatesEnabled(was_updates)
            if was_updates:
                self.update()

    def _set_slice_time_mode(self, mode: str) -> None:
        target = "absolute" if str(mode).lower() == "absolute" else "relative"
        if target == "absolute" and self._slice_origin_epoch is None:
            self._refresh_slice_timeline_bounds()
        if target == "absolute" and self._slice_origin_epoch is None:
            self._notify("当前日志文件缺少有效墙钟时间头，无法切换绝对时间切片", level="warning", toast=True)
            target = "relative"
        self._slice_time_mode = target
        is_abs = (target == "absolute")
        if hasattr(self, "btn_slice_rel"):
            self.btn_slice_rel.setChecked(not is_abs)
        if hasattr(self, "btn_slice_abs"):
            self.btn_slice_abs.setChecked(is_abs)
        if hasattr(self, "_slice_rel_box"):
            self._slice_rel_box.setVisible(not is_abs)
        if hasattr(self, "_slice_abs_box"):
            self._slice_abs_box.setVisible(is_abs)
        if hasattr(self, "slice_timeline"):
            self.slice_timeline.set_absolute_mode(is_abs)
        self._sync_abs_editors_from_rel()
        self._on_time_range_changed()

    def _refresh_slice_timeline_bounds(self) -> None:
        """从预览会话、扫描结果或 O(1) 文件头汇聚总时长与墙钟起点，喂给切片时间轴。"""
        origin: float | None = None
        dur: float = 0.0
        # 1) 优先取已打开预览会话的精确边界
        ws = getattr(self, "preview_workspace", None)
        if ws is not None and ws.has_data():
            raw_min = getattr(ws.canvas, "_raw_min", None)
            raw_max = getattr(ws.canvas, "_raw_max", None)
            if isinstance(raw_min, (int, float)) and isinstance(raw_max, (int, float)) and raw_max > raw_min:
                dur = float(raw_max - raw_min)
                if raw_min > 946_684_800.0:
                    origin = float(raw_min)
        # 2) 次优先取 scan() 回传的精确帧级 time_bounds
        tb = self._scan_time_bounds or {}
        if dur <= 1e-6 and isinstance(tb.get("duration_s"), (int, float)) and tb["duration_s"] > 0:
            dur = float(tb["duration_s"])
        if origin is None and tb.get("has_wall_clock"):
            t0 = tb.get("t_min") if isinstance(tb.get("t_min"), (int, float)) and tb["t_min"] > 946_684_800.0 else tb.get("start_epoch")
            if isinstance(t0, (int, float)) and t0 > 946_684_800.0:
                origin = float(t0)
        # 3) 兜底 O(1) 读取 BLF 头起止墙钟（拖入文件瞬间即可使用时间轴）
        if (origin is None or dur <= 1e-6) and self.entries:
            starts: list[float] = []
            stops: list[float] = []
            for entry in self.entries:
                t0, t1 = _read_log_time_bounds(entry.path)
                if t0 is not None:
                    starts.append(t0)
                if t1 is not None:
                    stops.append(t1)
            if starts:
                min_s = min(starts)
                if origin is None:
                    origin = min_s
                if dur <= 1e-6 and stops:
                    max_e = max(stops)
                    if max_e > min_s:
                        dur = max_e - min_s
        self._slice_origin_epoch = origin
        self._slice_duration_s = dur
        if hasattr(self, "slice_timeline"):
            self.slice_timeline.set_bounds(dur, origin_epoch=origin)
            t_start, t_end = self._export_time_range()
            self.slice_timeline.set_range(
                t_start or 0.0,
                t_end if t_end is not None else dur,
                emit=False,
            )
        if hasattr(self, "btn_slice_abs"):
            self.btn_slice_abs.setEnabled(origin is not None or self._slice_time_mode == "absolute")
        self._sync_abs_editors_from_rel()

    def _sync_abs_editors_from_rel(self) -> None:
        if self._slice_sync_guard or self._slice_origin_epoch is None:
            return
        if not hasattr(self, "dt_time_start") or not hasattr(self, "dt_time_end"):
            return
        self._slice_sync_guard = True
        try:
            origin = self._slice_origin_epoch
            rel_s = float(self.spin_time_start.value())
            rel_e_raw = float(self.spin_time_end.value())
            rel_e = rel_e_raw if rel_e_raw > 0.0 else max(rel_s, self._slice_duration_s)
            dt_s = QDateTime.fromMSecsSinceEpoch(int(round((origin + rel_s) * 1000.0)), QTimeZone.utc())
            dt_e = QDateTime.fromMSecsSinceEpoch(int(round((origin + rel_e) * 1000.0)), QTimeZone.utc())
            self.dt_time_start.setDateTime(dt_s)
            self.dt_time_end.setDateTime(dt_e)
        finally:
            self._slice_sync_guard = False

    def _on_timeline_slider_changed(self, rel_start: float, rel_end: float) -> None:
        if self._slice_sync_guard:
            return
        self._slice_sync_guard = True
        try:
            self.spin_time_start.setValue(max(0.0, float(rel_start)))
            # 拖到最右端时存精确值或 0（末尾）
            if self._slice_duration_s > 1e-6 and abs(rel_end - self._slice_duration_s) <= 0.002:
                self.spin_time_end.setValue(round(self._slice_duration_s, 3))
            else:
                self.spin_time_end.setValue(max(0.0, float(rel_end)))
        finally:
            self._slice_sync_guard = False
        self._sync_abs_editors_from_rel()
        self._on_time_range_changed()

    def _on_rel_spin_changed(self) -> None:
        if self._slice_sync_guard:
            return
        if hasattr(self, "slice_timeline"):
            s = float(self.spin_time_start.value())
            e = float(self.spin_time_end.value())
            self.slice_timeline.set_range(s, e if e > 0.0 else self._slice_duration_s, emit=False)
        self._sync_abs_editors_from_rel()
        self._on_time_range_changed()

    def _on_abs_dt_changed(self) -> None:
        if self._slice_sync_guard or self._slice_origin_epoch is None:
            return
        abs_s = self.dt_time_start.dateTime().toMSecsSinceEpoch() / 1000.0
        abs_e = self.dt_time_end.dateTime().toMSecsSinceEpoch() / 1000.0
        rel_s = max(0.0, round(abs_s - self._slice_origin_epoch, 3))
        rel_e = max(0.0, round(abs_e - self._slice_origin_epoch, 3))
        self._slice_sync_guard = True
        try:
            self.spin_time_start.setValue(rel_s)
            self.spin_time_end.setValue(rel_e)
        finally:
            self._slice_sync_guard = False
        if hasattr(self, "slice_timeline"):
            self.slice_timeline.set_range(rel_s, rel_e, emit=False)
        self._on_time_range_changed()

    def _export_time_range(self) -> tuple[float | None, float | None]:
        """返回导出截取时间段 ``(time_start_s, time_end_s)``（相对日志起点秒数；未勾选返回 ``(None, None)``）。"""
        if not hasattr(self, "chk_time_range") or not self.chk_time_range.isChecked():
            return None, None
        start = float(self.spin_time_start.value())
        end_raw = float(self.spin_time_end.value())
        t_start = start if start > 0.0 else 0.0
        t_end = end_raw if end_raw > 0.0 else None
        return t_start, t_end

    def _export_abs_time_range(self) -> tuple[float | None, float | None]:
        """当处于绝对时间切片模式时返回 ``(time_start_abs_s, time_end_abs_s)``（Unix epoch 秒）。"""
        if (
            not hasattr(self, "chk_time_range")
            or not self.chk_time_range.isChecked()
            or self._slice_time_mode != "absolute"
            or self._slice_origin_epoch is None
            or not hasattr(self, "dt_time_start")
        ):
            return None, None
        s_abs = self.dt_time_start.dateTime().toMSecsSinceEpoch() / 1000.0
        e_abs = self.dt_time_end.dateTime().toMSecsSinceEpoch() / 1000.0
        return s_abs, e_abs

    def _on_time_range_changed(self, _checked: bool = False) -> None:
        if not hasattr(self, "chk_time_range"):
            return
        enabled = bool(self.chk_time_range.isChecked())
        self._time_range_group.setVisible(enabled)
        if enabled:
            if self._slice_time_mode == "absolute" and self._slice_origin_epoch is not None:
                s_abs, e_abs = self._export_abs_time_range()
                if s_abs is not None and e_abs is not None:
                    if e_abs <= s_abs:
                        hint_zh = "结束绝对时间须晚于起始绝对时间"
                    else:
                        s_str = datetime.fromtimestamp(s_abs, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                        e_str = datetime.fromtimestamp(e_abs, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                        hint_zh = f"绝对时间区间：{s_str} → {e_str}（时长 {e_abs - s_abs:.3f} s）"
                    i18n.set_text(self.lbl_time_range_hint, hint_zh)
            else:
                t_start, t_end = self._export_time_range()
                if t_end is not None and t_start is not None and t_end <= t_start:
                    hint_zh = "结束时间须大于起始时间（或设为 0 表示到末尾）"
                elif t_end is not None and t_start is not None:
                    hint_zh = f"截取区间：{t_start:.3f} s → {t_end:.3f} s（时长 {t_end - t_start:.3f} s）"
                elif t_start and t_start > 0.0:
                    hint_zh = f"从 {t_start:.3f} s 导出至日志末尾"
                else:
                    hint_zh = "可拖拽上方时间轴、输入起止时间，或一键取自波形视图"
                i18n.set_text(self.lbl_time_range_hint, hint_zh)
        self._on_export_option_changed()

    def _canvas_t_to_relative_s(self, val: float) -> float:
        """将画布坐标时间（支持 relative_s / relative_ms / absolute / unix_s）换算为相对日志起点的秒数。"""
        canvas = self.preview_workspace.canvas
        full0 = float(canvas._full[0])  # noqa: SLF001
        delta = float(val) - full0
        if getattr(canvas, "_time_format", "relative_s") == "relative_ms":
            delta /= 1000.0
        return max(0.0, round(delta, 3))

    def _fill_time_range_from_view(self) -> None:
        if not self.preview_workspace.has_data():
            self._notify("请先在波形视图加载数据后再填入视窗范围", level="info", toast=True, duration_ms=2600)
            return
        v0, v1 = self.preview_workspace.canvas._view  # noqa: SLF001
        s0 = self._canvas_t_to_relative_s(min(v0, v1))
        s1 = self._canvas_t_to_relative_s(max(v0, v1))
        if s1 <= s0:
            self._notify("当前波形视窗跨度过小，无法填入", level="warning", toast=True, duration_ms=2600)
            return
        self.chk_time_range.setChecked(True)
        self._refresh_slice_timeline_bounds()
        self.spin_time_start.setValue(s0)
        self.spin_time_end.setValue(s1)
        self._on_rel_spin_changed()

    def _fill_time_range_from_ab(self) -> None:
        canvas = self.preview_workspace.canvas
        ca = getattr(canvas, "_cursor_a", None)
        cb = getattr(canvas, "_cursor_b", None)
        if not self.preview_workspace.has_data() or ca is None or cb is None:
            self._notify("请先在波形视图开启并放置 A/B 双游标", level="info", toast=True, duration_ms=2600)
            return
        s0 = self._canvas_t_to_relative_s(min(float(ca), float(cb)))
        s1 = self._canvas_t_to_relative_s(max(float(ca), float(cb)))
        if s1 <= s0:
            self._notify("A/B 游标时间重合，请拉开游标间距", level="warning", toast=True, duration_ms=2600)
            return
        self.chk_time_range.setChecked(True)
        self._refresh_slice_timeline_bounds()
        self.spin_time_start.setValue(s0)
        self.spin_time_end.setValue(s1)
        self._on_rel_spin_changed()

    def _on_export_option_changed(self) -> None:
        if hasattr(self, "btn_convert") and self.btn_convert.state() == "done":
            self.btn_convert.set_idle("开始转换")
        self.refresh_export_formula_panel(sync_estimate=False)
        self._sync_convert_params_summary()

    def _on_combo_time_format_changed(self, _index: int) -> None:
        if self._time_fmt_guard:
            return
        fmt = self._current_time_format()
        self._time_fmt_guard = True
        try:
            if hasattr(self, "preview_workspace"):
                self.preview_workspace.apply_time_format(fmt, emit=False)
        finally:
            self._time_fmt_guard = False
        self._on_export_option_changed()

    def _on_preview_time_format_changed(self, fmt: str) -> None:
        if self._time_fmt_guard:
            return
        idx = next((i for i, (_label, val) in enumerate(TIME_FORMAT_CHOICES)
                    if val == fmt), None)
        if idx is None:
            return
        self._time_fmt_guard = True
        try:
            self.combo_time_format.setCurrentIndex(idx)
        finally:
            self._time_fmt_guard = False
        self._sync_convert_params_summary()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        etype = event.type()
        if watched is getattr(self, "settings_drawer", None) and etype == QEvent.Type.Resize:
            self._reposition_settings_drawer()
        elif watched is getattr(self, "preview_sidebar", None) and etype == QEvent.Type.Resize:
            self._update_sidebar_compact_headers(self.preview_sidebar.width())
        elif (
            etype == QEvent.Type.MouseButtonPress
            and self._workspace_mode == "preview"
            and hasattr(self, "preview_workspace")
            and watched in (
                getattr(self.preview_workspace, "canvas", None),
                getattr(self.preview_workspace, "xy_canvas", None),
                getattr(self.preview_workspace, "empty_state", None),
                getattr(self.preview_workspace.scroll, "viewport", lambda: None)(),
            )
        ):
            if not self._sidebar_pinned and self._preview_sidebar_open:
                self._set_preview_sidebar_open(False, animate=True)
            if not self._right_sidebar_pinned and self.preview_workspace.is_legend_visible():
                self.preview_workspace.set_legend_visible(False)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._reposition_settings_drawer()

    # --------------------------------------------------------- 文件管理 ----
    def add_blf_dialog(self) -> None:
        start_dir = self._pref_dir("last_blf_dir", "")
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "添加日志文件 / 外部台架数据 / 工程文件",
            start_dir,
            "全部支持文件 (*.blf *.dat *.mdf *.mf4 *.xlsx *.csv *.tsv *.fbc);;Vector BLF / MDF (*.blf *.dat *.mdf *.mf4);;台架 Excel / CSV (*.xlsx *.csv *.tsv);;工程会话 (*.fbc);;所有文件 (*)",
        )
        if paths:
            self._remember_dir("last_blf_dir", paths[0])
            self._handle_external_files_drop(paths)

    def add_blf_paths(self, paths: list[str]) -> int:
        """把 ``.blf`` / ``.dat`` / ``.mdf``（或文件夹下的递归日志）加入左侧列表，返回新增数量；已存在的自动跳过。"""
        expanded: list[str] = []
        for raw in paths:
            if not raw:
                continue
            if os.path.isdir(raw):
                for root, _dirs, files in os.walk(raw):
                    for fname in sorted(files):
                        if _is_log_file(fname):
                            expanded.append(os.path.join(root, fname))
            elif _is_log_file(raw):
                expanded.append(raw)
        added = 0
        self.file_tree.setUpdatesEnabled(False)
        try:
            for raw in expanded:
                path = str(Path(raw).resolve())
                if path in self.entry_by_path:
                    continue
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                entry = BlfFileEntry(path=path, size=size, start_ts=_read_log_start_epoch(path))
                item = QTreeWidgetItem([entry.name, human_size(size), STATUS_PENDING])
                item.setToolTip(0, path)
                item.setForeground(2, _status_color(STATUS_PENDING))
                entry.item = item
                self.file_tree.addTopLevelItem(item)
                self.entries.append(entry)
                self.entry_by_path[path] = entry
                added += 1
        finally:
            self.file_tree.setUpdatesEnabled(True)
        if added:
            self.sort_blf_files(notify=False)
            self._remember_dir("last_blf_dir", expanded[0])
            self._notify(f"已加入 {added} 个 BLF（共 {len(self.entries)} 个，已按时间排序），点击顶部 ▶ 开始解析")
            self._notify_preview_inputs_changed()
        self._sync_file_panel_meta()
        self._refresh_slice_timeline_bounds()
        self._refresh_action_state()
        self.refresh_export_formula_panel()
        return added

    def sort_blf_files(self, mode: str | None = None, *, notify: bool = False) -> None:
        """按录制时间 / 自然文件名 / 文件大小排序 BLF 列表，避免全选拖入顺序错乱导致曲线时间回跳。"""
        if mode is not None:
            self._blf_sort_mode = str(mode)
        cur = self._blf_sort_mode
        for act, key in self._blf_sort_actions:
            act.setChecked(key == cur)
        if len(self.entries) >= 2:
            if cur == "time_asc":
                self.entries.sort(
                    key=lambda e: (
                        e.start_ts if (e.start_ts is not None and math.isfinite(e.start_ts)) else float("inf"),
                        _natural_sort_key(e.name),
                        e.path,
                    )
                )
            elif cur == "name_asc":
                self.entries.sort(key=lambda e: (_natural_sort_key(e.name), e.path))
            elif cur == "name_desc":
                self.entries.sort(key=lambda e: (_natural_sort_key(e.name), e.path), reverse=True)
            elif cur == "size_desc":
                self.entries.sort(key=lambda e: (-int(e.size), _natural_sort_key(e.name), e.path))

            self.file_tree.setUpdatesEnabled(False)
            try:
                selected_paths = {
                    e.path for e in self.entries if e.item is not None and e.item.isSelected()
                }
                while self.file_tree.topLevelItemCount() > 0:
                    self.file_tree.takeTopLevelItem(0)
                for e in self.entries:
                    if e.item is not None:
                        self.file_tree.addTopLevelItem(e.item)
                        if e.path in selected_paths:
                            e.item.setSelected(True)
            finally:
                self.file_tree.setUpdatesEnabled(True)
            self._sync_blf_accordion()
        if notify:
            label = dict((v, lbl) for lbl, v in BLF_SORT_MODES).get(cur, cur)
            self._notify(f"已重新排序 BLF 文件：{label}")
            self._notify_preview_inputs_changed()

    def _remove_files_by_paths(self, paths: list[str]) -> None:
        """批量按路径移除 BLF 文件（允许在 BLF/DBC 解析中直接删除；仅导出/预览取数期间锁定）。"""
        if self._is_export_or_preview_busy() or not paths:
            return
        removed_paths: list[str] = []
        self.file_tree.setUpdatesEnabled(False)
        try:
            for path in list(dict.fromkeys(paths)):
                entry = self.entry_by_path.pop(path, None)
                if entry is None:
                    continue
                if entry.item is not None:
                    idx = self.file_tree.indexOfTopLevelItem(entry.item)
                    if idx >= 0:
                        self.file_tree.takeTopLevelItem(idx)
                if entry in self.entries:
                    self.entries.remove(entry)
                removed_paths.append(path)
        finally:
            self.file_tree.setUpdatesEnabled(True)
        if not removed_paths:
            return
        stopped_scan = False
        if self._is_blf_scanning():
            # 若删除了当前正在扫描的 BLF，立即中止旧扫描批次以免脏帧数写回，剩余文件保持待解析状态。
            running_paths = set(getattr(self.scan_worker, "blf_paths", []) or [])
            if not self.entries or any(p in running_paths for p in removed_paths):
                self.stop_parse_blf(silent=True)
                stopped_scan = True
        if not self.entries:
            self._check_snapshot = self._capture_checks()
            self._blf_scan_channels.clear()
            self._rebuild_channel_summary()
            self._populate_signal_tree()
            self._check_snapshot = None
        extra = "（当前 BLF 解析已停止，可点击 ▶ 重新解析）" if stopped_scan else ""
        self._notify(f"已移除 {len(removed_paths)} 个 BLF，剩余 {len(self.entries)} 个{extra}")
        self._notify_preview_inputs_changed()
        self._sync_file_panel_meta()
        self._refresh_action_state()
        self.refresh_export_formula_panel()

    def _remove_single_file(self, path: str) -> None:
        self._remove_files_by_paths([path])

    def _remove_selected_preview_blf(self) -> None:
        """点击预览侧栏顶部移除按钮：批量删除多选中的 BLF 文件。"""
        if not hasattr(self, "blf_side_list"):
            return
        paths = [
            str(it.data(Qt.ItemDataRole.UserRole) or "")
            for it in self.blf_side_list.selectedItems()
            if it is not None and it.data(Qt.ItemDataRole.UserRole)
        ]
        if not paths:
            self._notify("请先在列表中选中要移除的 BLF 文件（支持 Ctrl / Shift 多选）")
            return
        self._remove_files_by_paths(paths)

    def remove_selected_files(self) -> None:
        if self._is_export_or_preview_busy():
            return
        items = self.file_tree.selectedItems()
        if not items:
            self._notify("未选中任何文件")
            return
        paths: list[str] = []
        for item in items:
            entry = next((e for e in self.entries if e.item is item), None)
            if entry is not None:
                paths.append(entry.path)
        if paths:
            self._remove_files_by_paths(paths)

    def clear_files(self) -> None:
        if self._is_export_or_preview_busy():
            return
        annotation_store = getattr(self, "annotation_store", None)
        if annotation_store is not None:
            annotation_store.clear()
        annotation_overlay = getattr(self, "annotation_overlay", None)
        if annotation_overlay is not None:
            annotation_overlay.clear_highlight()
        prev_paths = [e.path for e in self.entries]
        if self._is_blf_scanning():
            self.stop_parse_blf(silent=True)
        self.file_tree.clear()
        self.entries.clear()
        self.entry_by_path.clear()
        self._check_snapshot = self._capture_checks()
        self._blf_scan_channels.clear()
        self._rebuild_channel_summary()
        self._populate_signal_tree()
        self._check_snapshot = None
        if prev_paths:
            self._notify(
                f"已清空 {len(prev_paths)} 个 BLF 文件",
                level="info",
                toast=True,
                action_text="撤销",
                on_action=lambda paths=prev_paths: self.add_blf_paths(paths),
            )
        else:
            self._notify("文件列表已清空")
        self._notify_preview_inputs_changed()
        self._sync_file_panel_meta()
        self._refresh_action_state()
        self.refresh_export_formula_panel()

    def _sync_session_label(self) -> None:
        if not hasattr(self, "lbl_session"):
            return
        count = len(self.entries)
        dbc_cnt = len(self.dbc_by_channel)
        if count == 0:
            self.lbl_session.setText("未载入文件")
            self.lbl_session.setToolTip("拖入 .blf 文件或点击添加开始分析")
            pill_txt = f"数据源 · DBC {dbc_cnt}" if dbc_cnt else "数据源"
        elif count == 1:
            stem = Path(self.entries[0].name).stem
            self.lbl_session.setText(stem)
            self.lbl_session.setToolTip(self.entries[0].path)
            short_stem = stem if len(stem) <= 18 else (stem[:16] + "…")
            pill_txt = f"{short_stem} | DBC {dbc_cnt}" if dbc_cnt else short_stem
        else:
            stem = Path(self.entries[0].name).stem
            self.lbl_session.setText(f"{stem} +{count - 1}")
            self.lbl_session.setToolTip("\n".join(e.path for e in self.entries))
            short_stem = stem if len(stem) <= 14 else (stem[:12] + "…")
            pill_txt = (
                f"{short_stem} +{count - 1} | DBC {dbc_cnt}"
                if dbc_cnt else f"{short_stem} +{count - 1}"
            )
        if hasattr(self, "btn_source_pill"):
            self.btn_source_pill.setText(pill_txt)
            self.btn_source_pill.setToolTip(self.lbl_session.toolTip())

    def _sync_preset_pill(self) -> None:
        if not hasattr(self, "btn_presets"):
            return
        if self.current_preset_name:
            self.btn_presets.setText(f"配置 · {self.current_preset_name} ▾")
        else:
            self.btn_presets.setText("配置 ▾")
        self.btn_presets.setVisible(bool(self.current_preset_name))

    def _sync_blf_selection_buttons(self) -> None:
        """同步 BLF 批量移除按钮的可用状态与选中数量提示（解析中同样支持删除）。"""
        locked = self._is_export_or_preview_busy()
        if hasattr(self, "btn_blf_side_remove") and hasattr(self, "blf_side_list"):
            sel_n = len(self.blf_side_list.selectedItems())
            self.btn_blf_side_remove.setEnabled(sel_n > 0 and not locked)
            self.btn_blf_side_remove.setToolTip(
                f"移除选中的 {sel_n} 个 BLF 文件（Delete）" if sel_n > 0
                else "移除选中的 BLF 文件（支持 Ctrl/Shift 多选，Delete 键）"
            )
        if hasattr(self, "btn_queue_remove"):
            sel_q = len(self.file_tree.selectedItems())
            self.btn_queue_remove.setEnabled((sel_q > 0 or bool(self.entries)) and not locked)
            self.btn_queue_remove.setToolTip(
                f"移除选中的 {sel_q} 个 BLF 文件（Delete）" if sel_q > 0
                else "移除选中的 BLF 文件（Delete）"
            )

    def _sync_blf_accordion(self) -> None:
        """同步预览侧栏平级「BLF 文件」栏：徽标、空态虚线按钮与带多选/删除的列表（零闪烁）。"""
        if not hasattr(self, "blf_side_list"):
            return
        count = len(self.entries)
        total = sum(e.size for e in self.entries)
        locked = self._is_export_or_preview_busy()
        if hasattr(self, "lbl_blf_side_badge"):
            if not self._is_blf_scanning():
                self.lbl_blf_side_badge.setText(str(count))
            self.lbl_blf_side_badge.setToolTip(
                f"已添加 {count} 个 BLF 文件（共 {human_size(total)}）" if count else "尚未添加 BLF 文件"
            )
            self.lbl_blf_side_badge.setObjectName("panelBadge" if count else "panelSubtleBadge")
            self.lbl_blf_side_badge.style().unpolish(self.lbl_blf_side_badge)
            self.lbl_blf_side_badge.style().polish(self.lbl_blf_side_badge)
        if hasattr(self, "btn_blf_side_clear"):
            self.btn_blf_side_clear.setEnabled(count > 0 and not locked)

        # 保留多选状态，批量关闭重绘后再一次性切换栈页，彻底消除拖拽后短暂空白闪烁。
        prev_selected = {
            str(it.data(Qt.ItemDataRole.UserRole) or "")
            for it in self.blf_side_list.selectedItems()
            if it is not None
        }
        self.blf_side_list.setUpdatesEnabled(False)
        try:
            self.blf_side_list.clear()
            if count > 0:
                for entry in self.entries:
                    li = QListWidgetItem(self.blf_side_list)
                    li.setData(Qt.ItemDataRole.UserRole, entry.path)
                    li.setSizeHint(QSize(0, 28))
                    row_w = QWidget(self.blf_side_list)
                    row_w.setObjectName("blfMiniRow")
                    rl = QHBoxLayout(row_w)
                    rl.setContentsMargins(8, 2, 4, 2)
                    rl.setSpacing(6)
                    name_lbl = _ElidedLabel(entry.name, row_w)
                    name_lbl.setObjectName("blfMiniName")
                    name_lbl.setToolTip(f"{entry.path}\n状态：{entry.status}")
                    rl.addWidget(name_lbl, 1)
                    size_lbl = QLabel(human_size(entry.size), row_w)
                    size_lbl.setObjectName("blfMiniSize")
                    rl.addWidget(size_lbl, 0)
                    rm_btn = QToolButton(row_w)
                    rm_btn.setObjectName("blfMiniRemoveBtn")
                    rm_btn.setIcon(ui_icons.icon("x", size=11))
                    rm_btn.setIconSize(QSize(11, 11))
                    rm_btn.setFixedSize(20, 20)
                    rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    rm_btn.setToolTip(f"删除 {entry.name}")
                    rm_btn.setEnabled(not locked)
                    rm_btn.clicked.connect(
                        lambda _c=False, p=entry.path: self._remove_single_file(p)
                    )
                    rl.addWidget(rm_btn, 0)
                    self.blf_side_list.setItemWidget(li, row_w)
                    if entry.path in prev_selected:
                        li.setSelected(True)
        finally:
            self.blf_side_list.setUpdatesEnabled(True)
        self._blf_side_stack.setCurrentIndex(0 if count == 0 else 1)
        self._sync_blf_selection_buttons()
        self._sync_preview_start_state()

    def _sync_file_panel_meta(self) -> None:
        count = len(self.entries)
        self.file_tree.set_empty_hint_visible(count == 0)
        self.lbl_file_badge.setText(f"{count} 个文件")
        self.lbl_file_badge.setObjectName("panelBadge" if count else "panelSubtleBadge")
        self.lbl_file_badge.style().unpolish(self.lbl_file_badge)
        self.lbl_file_badge.style().polish(self.lbl_file_badge)
        if count:
            total = sum(e.size for e in self.entries)
            self.lbl_file_size.setText(f"共 {human_size(total)}")
        else:
            self.lbl_file_size.setText("")
        self._sync_session_label()
        self._sync_blf_accordion()
        self._sync_export_estimate()

    def _mark_all(self, status: str, error: str | None = None) -> None:
        for entry in self.entries:
            if error is None:
                entry.error = None
            entry.apply_status(status, error)

    # ------------------------------------------------- 通道节点 / DBC 绑定 ----
    def _channel_item(self, channel: int) -> QStandardItem:
        """按通道号查找通道节点，不存在则按序插入一个。"""
        for row in range(self.signal_model.rowCount()):
            item = self.signal_model.item(row)
            if int(item.data(CH_ROLE) or 0) == channel:
                return item
        item = self._make_node(f"通道 Ch{channel}", NODE_CHANNEL, f"Ch{channel}",
                               tristate=True, channel=channel)
        ch_font = QFont()
        ch_font.setWeight(QFont.Weight.DemiBold)
        item.setFont(ch_font)
        target = self.signal_model.rowCount()
        for row in range(self.signal_model.rowCount()):
            if int(self.signal_model.item(row).data(CH_ROLE) or 0) > channel:
                target = row
                break
        self.signal_model.insertRow(target, item)
        # Step 13 B3：新建节点即登记槽位，保证手动添加的通道在下次解析重建后依然存在。
        self.channel_slots.add(int(channel))
        return item

    def add_channel_dialog(self) -> None:
        """「➕ 添加通道…」：取通道号后交给 :meth:`_add_channel`（弹窗只负责取号）。"""
        default = (max(self.channel_slots) + 1) if self.channel_slots else 1
        channel, accepted = QInputDialog.getInt(
            self, "添加通道", "通道号（1~64）：", value=default, min=1, max=64)
        if not accepted:
            return
        self._add_channel(int(channel))

    def _add_channel(self, channel: int) -> bool:
        """把通道号加入 ``channel_slots`` 并确保树里有节点；返回是否为新建。

        已存在时不重复建节点、不弹错误框，仅静默提示（Step 13 B4）。
        """
        channel = int(channel)
        if channel in self.channel_slots:
            self._notify(f"通道 Ch{channel} 已存在")
            return False
        self.channel_slots.add(channel)
        self._manual_channels.add(channel)
        self._channel_item(channel)
        self.signal_view.expandToDepth(0)
        self._notify(f"已添加通道 Ch{channel}，可在其上右键添加 DBC")
        return True

    @staticmethod
    def _is_checkable(item: QStandardItem | None) -> bool:
        return bool(item is not None
                    and (item.flags() & Qt.ItemFlag.ItemIsUserCheckable))

    def _iter_messages(self, channel_item: QStandardItem):
        """产出通道节点下所有报文节点（跨 DBC 子节点聚合）。"""
        for row in range(channel_item.rowCount()):
            child = channel_item.child(row)
            kind = child.data(NODE_ROLE)
            if kind == NODE_MESSAGE:
                yield child
            elif kind == NODE_DBC:
                for sub in range(child.rowCount()):
                    grand = child.child(sub)
                    if grand.data(NODE_ROLE) == NODE_MESSAGE:
                        yield grand

    def _on_signal_context_menu(self, pos) -> None:
        """通道/DBC 节点管理单个 DBC；信号/报文节点预览/独奏/导出；空白处添加通道。"""
        index = self.signal_view.indexAt(pos)
        if not index.isValid():
            menu = QMenu(self.signal_view)
            action = menu.addAction(ui_icons.icon("plus-circle"), ADD_CHANNEL_TEXT)
            chosen = menu.exec(self.signal_view.viewport().mapToGlobal(pos))
            if chosen is action:
                self.add_channel_dialog()
            return
        item = self.signal_model.itemFromIndex(self.signal_proxy.mapToSource(index))
        if item is None:
            return
        kind = item.data(NODE_ROLE)
        if kind in (NODE_SIGNAL, NODE_MESSAGE):
            menu = QMenu(self.signal_view)
            solo_action = None
            act_msg_check = None
            act_msg_uncheck = None
            if kind == NODE_MESSAGE:
                act_msg_check = menu.addAction(ui_icons.icon("file-dbc", size=13), "全选此报文信号")
                act_msg_uncheck = menu.addAction(ui_icons.icon("remove", size=13), "取消此报文信号")
                menu.addSeparator()
            if (kind == NODE_SIGNAL and self._workspace_mode == "preview"
                    and self.preview_workspace.has_data()):
                key = self._signal_item_key(item)
                if key and key in self.preview_workspace.canvas._visible:  # noqa: SLF001
                    solo_action = menu.addAction(ui_icons.icon("eye"), "仅看此信号（独奏）")
                    menu.addSeparator()
            preview_action = menu.addAction(ui_icons.icon("waveform"), "刷新波形预览")
            export_action = menu.addAction(ui_icons.icon("export-html"), self.act_export_html.text())
            chosen = menu.exec(self.signal_view.viewport().mapToGlobal(pos))
            if act_msg_check is not None and chosen is act_msg_check:
                item.setCheckState(Qt.CheckState.Checked)
            elif act_msg_uncheck is not None and chosen is act_msg_uncheck:
                item.setCheckState(Qt.CheckState.Unchecked)
            elif solo_action is not None and chosen is solo_action:
                key = self._signal_item_key(item)
                if key:
                    self.preview_workspace.solo_signal(key)
            elif chosen is preview_action:
                self.start_plot_preview()
            elif chosen is export_action:
                self.start_export_html()
            return
        if kind not in (NODE_CHANNEL, NODE_DBC):
            return
        channel = int(item.data(CH_ROLE) or 0)
        if channel == external_signal_tree.EXTERNAL_GROUP_CHANNEL:
            # 「其他数据」是独立来源分类，不是 CAN 通道：只提供批量勾选入口，
            # 不显示添加/移除 DBC 等通道操作。时间列由配方单独映射，不在信号叶子里。
            menu = QMenu(self.signal_view)
            act_all = menu.addAction(ui_icons.icon("check-all"), "全选全部其他数据信号（批量选择）")
            act_none = menu.addAction(ui_icons.icon("clear"), "全不选其他数据信号")
            menu.addSeparator()
            act_prev = menu.addAction(ui_icons.icon("waveform"), "刷新波形预览")
            chosen = menu.exec(self.signal_view.viewport().mapToGlobal(pos))
            if chosen is act_all:
                item.setCheckState(Qt.CheckState.Checked)
            elif chosen is act_none:
                item.setCheckState(Qt.CheckState.Unchecked)
            elif chosen is act_prev:
                self.start_plot_preview()
            return
        if channel == MDF_VIRTUAL_CHANNEL:
            menu = QMenu(self.signal_view)
            act_all = menu.addAction(ui_icons.icon("check-all"), "全选全部 INCA / MDF 信号")
            act_none = menu.addAction(ui_icons.icon("clear"), "取消全选 INCA / MDF 信号")
            menu.addSeparator()
            act_prev = menu.addAction(ui_icons.icon("waveform"), "刷新波形预览")
            chosen = menu.exec(self.signal_view.viewport().mapToGlobal(pos))
            if chosen is act_all:
                item.setCheckState(Qt.CheckState.Checked)
            elif chosen is act_none:
                item.setCheckState(Qt.CheckState.Unchecked)
            elif chosen is act_prev:
                self.start_plot_preview()
            return
        has_dbc = channel in self.dbc_by_channel or kind == NODE_DBC
        dbc_path = self.dbc_by_channel.get(channel) or str(item.data(DBC_PATH_ROLE) or "")
        locked = self._is_export_or_preview_busy()
        pal = theme_tokens.current()
        menu = QMenu(self.signal_view)
        act_parse_one = None
        if has_dbc:
            act_parse_one = menu.addAction(
                ui_icons.icon("play", size=12, color=pal.accent),
                f"解析 Ch{channel} 的 DBC",
            )
            act_parse_one.setEnabled(KERNEL_READY and not locked and not self._is_dbc_parsing())
            menu.addSeparator()
        act_bind = menu.addAction(
            ui_icons.icon("file-dbc"),
            "更换 DBC…" if has_dbc else "添加 DBC…",
        )
        act_bind.setEnabled(not locked)
        act_remove = None
        act_open_dir = None
        if has_dbc:
            act_remove = menu.addAction(ui_icons.icon("remove"), f"移除 Ch{channel} 的 DBC")
            act_remove.setEnabled(not locked)
            if dbc_path and os.path.exists(os.path.dirname(dbc_path)):
                act_open_dir = menu.addAction(ui_icons.icon("folder-open"), "打开 DBC 所在目录")
        menu.addSeparator()
        act_del_channel = menu.addAction(
            ui_icons.icon("trash", size=13), f"删除通道 Ch{channel}…"
        )
        act_del_channel.setEnabled(not locked)
        act_del_channel.setToolTip("删除通道节点及其 DBC 绑定、已选信号与图例条目；不会删除原始数据文件")
        chosen = menu.exec(self.signal_view.viewport().mapToGlobal(pos))
        if act_parse_one is not None and chosen is act_parse_one:
            self.start_parse_dbc(channels=[channel])
        elif chosen is act_bind:
            self.add_dbc_dialog(channel)
        elif act_remove is not None and chosen is act_remove:
            self.remove_channel_dbc(channel)
        elif act_open_dir is not None and chosen is act_open_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(dbc_path).parent)))
        elif chosen is act_del_channel:
            self.remove_channel(int(channel))

    def _next_unbound_channel(self) -> int:
        """返回首个未绑定 DBC 的通道号（1~64），全部已绑定时返回 1。"""
        candidates = sorted(set(self.channel_slots or []) | set(range(1, 65)))
        for ch in candidates:
            if 1 <= ch <= 64 and ch not in self.dbc_by_channel:
                return int(ch)
        return 1

    def bind_dbc_to_channel(self, channel: int, path: str) -> None:
        """程序化/拖拽/弹窗共用的通道 DBC 绑定入口（支持 Ch1~Ch64；不自动触发解析）。"""
        resolved = str(Path(path).resolve())
        channel = int(channel)
        self.dbc_by_channel[channel] = resolved
        self.missing_dbc_channels.discard(channel)
        self._dbc_parse_channels.pop(channel, None)
        self._remember_dir("last_dbc_dir", resolved)
        ch_item = self._channel_item(channel)
        prev_guard = self._checks_guard
        self._checks_guard = True
        try:
            ch_item.setText(f"通道 Ch{channel}")
            ch_item.setData(None, Qt.ItemDataRole.ForegroundRole)
            ch_item.setToolTip(f"Ch{channel}\nDBC：{resolved}")
        finally:
            self._checks_guard = prev_guard
        self._upsert_dbc_node(channel, resolved, DBC_STATUS_PENDING)
        self._reveal_dbc_node(channel)
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._refresh_action_state()
        self._notify_preview_inputs_changed()
        self._notify(f"已为 Ch{channel} 绑定 DBC：{os.path.basename(resolved)}（点击顶部 ▶ 或右键单独解析）")

    def add_dbc_quick_dialog(self) -> None:
        """点击「+ 添加 DBC」：若当前选中了未绑定通道则使用该通道，否则自动定位首个未绑定通道。"""
        if self._sidebar_collapsed.get("dbc"):
            self.set_sidebar_section_collapsed("dbc", False)
        target_ch: int | None = None
        idx = self.signal_view.currentIndex()
        if idx.isValid():
            item = self._source_item_from_view_index(idx)
            if (item is not None and item.data(NODE_ROLE) == NODE_CHANNEL
                    and item.data(CH_ROLE) is not None):
                ch_cand = int(item.data(CH_ROLE))
                if ch_cand not in self.dbc_by_channel:
                    target_ch = ch_cand
        if target_ch is None:
            target_ch = self._next_unbound_channel()
        self.add_dbc_dialog(target_ch)

    def add_dbc_dialog(self, channel: int) -> None:
        """为指定通道选择 DBC：写入映射 + 立即插入 DBC 节点（支持任意通道号，不越界）。"""
        start_dir = self._pref_dir("last_dbc_dir", "")
        path, _filter = QFileDialog.getOpenFileName(
            self, f"为 Ch{int(channel)} 选择 DBC", start_dir,
            "DBC 数据库 (*.dbc);;所有文件 (*)")
        if not path:
            return
        self.bind_dbc_to_channel(int(channel), path)

    def remove_channel_dbc(self, channel: int) -> None:
        """仅移除单个通道的 DBC 绑定并清理该通道下的 DBC/报文节点与错误态。"""
        channel = int(channel)
        self.dbc_by_channel.pop(channel, None)
        self.missing_dbc_channels.discard(channel)
        self._dbc_parse_channels.pop(channel, None)
        self._rebuild_channel_summary()
        self._remove_dbc_nodes(channel)
        ch_item = self._channel_item(channel)
        prev_guard = self._checks_guard
        self._checks_guard = True
        try:
            ch_item.setText(f"通道 Ch{channel}")
            ch_item.setData(None, Qt.ItemDataRole.ForegroundRole)
            ch_item.setToolTip(f"Ch{channel}\n未绑定 DBC")
        finally:
            self._checks_guard = prev_guard
        self._refresh_dbc_label()
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self._refresh_action_state()
        self._notify_preview_inputs_changed()
        self._notify(f"已移除 Ch{channel} 的 DBC 绑定")

    def remove_channel(self, channel: int, *, confirm: bool = True) -> bool:
        """按需删除一个 CAN 通道节点（不删除任何原始数据文件 / BLF / MDF / DBC 文件）。

        - 同步清理 DBC 绑定、DBC 解析结果与通道摘要，通道不会在下次树重建时复活；
        - 该通道下已选/已勾选的信号从选择、图例、标签、读数与画布中移除；
        - 引用这些信号的计算信号定义保留，并在确认框/通知里提示缺失；
        - 通道号显式存于 ``CH_ROLE``，删除中间通道不会给其他通道重新编号。
        """
        channel = int(channel)
        if channel in (
            external_signal_tree.EXTERNAL_GROUP_CHANNEL,
            MDF_VIRTUAL_CHANNEL,
        ):
            return False
        prefix = f"ch{channel}/"
        keys = {
            str(k) for k in (self._sig_item_by_key or {})
            if str(k).startswith(prefix)
        }
        keys |= {
            str(k) for k in (self._selected_order or [])
            if str(k).startswith(prefix)
        }
        keys |= {
            str(k) for k in (self._checked_keys_cache or set())
            if str(k).startswith(prefix)
        }
        has_dbc = channel in self.dbc_by_channel
        calcs = []
        try:
            for spec in self.preview_workspace.computed_specs():
                expr = str(getattr(spec, "expression", "") or "")
                if any(k in expr for k in keys) or f"ch{channel}/" in expr:
                    calcs.append(str(getattr(spec, "name", "") or getattr(spec, "key", "")))
        except Exception:  # noqa: BLE001
            calcs = []
        if confirm and not self.quiet_dialogs:
            lines = [f"确定删除通道 Ch{channel}？"]
            if has_dbc:
                lines.append("• 将移除该通道的 DBC 绑定（DBC 文件不会被删除）")
            if keys:
                lines.append(f"• 将把该通道下 {len(keys)} 个已选/已勾选信号从图例、标签、读数与波形中移除")
            if calcs:
                lines.append("• 以下计算信号引用了该通道信号，删除后可能显示为缺失：" + "、".join(calcs[:6]))
            lines.append("• 原始 BLF / MDF / 外部数据文件不会被删除")
            answer = QMessageBox.question(
                self, "删除通道", "\n".join(lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        if keys:
            self._on_selected_remove_requested(sorted(keys))
        # 清理通道的观测/解析/DBC 数据，确保重建树时不会复活
        self.dbc_by_channel.pop(channel, None)
        self.missing_dbc_channels.discard(channel)
        self._dbc_parse_channels.pop(channel, None)
        self._blf_scan_channels.pop(channel, None)
        self.channel_summary.pop(str(channel), None)
        self.channel_summary.pop(channel, None)
        self.channel_slots.discard(channel)
        self._manual_channels.discard(channel)
        removed = 0
        for row in range(self.signal_model.rowCount() - 1, -1, -1):
            it = self.signal_model.item(row)
            if (
                it is not None
                and it.data(NODE_ROLE) == NODE_CHANNEL
                and int(it.data(CH_ROLE) or 0) == channel
            ):
                self.signal_model.takeRow(row)
                removed += 1
        # 其他视图标签页里不应残留指向已删除通道的信号
        drop = set(keys)
        for tab in getattr(self, "_view_tabs", []) or []:
            try:
                tab.selected_keys = [k for k in tab.selected_keys if str(k) not in drop]
                tab.pre_load_visible = {
                    k: v for k, v in tab.pre_load_visible.items() if str(k) not in drop
                }
            except Exception:  # noqa: BLE001
                pass
        self._rebuild_sig_item_index()
        self._cascade_checks()
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_dbc_label()
        self._refresh_action_state()
        self._sync_plot_state_to_tree()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self._notify_preview_inputs_changed()
        self._notify(
            f"已删除通道 Ch{channel}（DBC 绑定 / 已选信号 / 图例已同步；原始数据文件保留）"
        )
        return bool(removed or keys or has_dbc)

    def _reveal_dbc_node(self, channel: int) -> None:
        """展开到 DBC 名称层级：展开通道节点并把它滚到视野中央。"""
        channel_item = self._channel_item(channel)
        index = self.signal_model.indexFromItem(channel_item)
        if not index.isValid():
            return
        if not self.signal_proxy.mapFromSource(index).isValid():
            return
        self.signal_view.expand(index)
        self.signal_view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _upsert_dbc_node(self, channel: int, path: str, status: str) -> QStandardItem:
        """在通道下插入/更新唯一的 DBC 节点。"""
        self._remove_dbc_nodes(channel)
        channel_item = self._channel_item(channel)
        node = self._make_node(f"{os.path.basename(path)}   {status}", NODE_DBC,
                               os.path.basename(path), f"{path}\n{status}",
                               checkable=False, channel=channel, dbc_path=path)
        node.setIcon(ui_icons.icon("file-dbc", size=14, color=theme_tokens.current().accent))
        channel_item.appendRow(node)
        return node

    def _rebuild_sig_item_index(self) -> None:
        """重建 O(1) 信号树索引与已勾选集合缓存（增删 DBC 节点或重建树后调用）。"""
        self._sig_item_by_key.clear()
        self._sig_meta_by_key.clear()
        self._sig_order_index.clear()
        self._sig_checkable_keys.clear()
        self._catalog_by_sig_name.clear()
        checked_cache: set[str] = set()
        order_idx = 0
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item is None:
                continue
            ch = int(ch_item.data(CH_ROLE) or 0)
            for msg_item in self._iter_messages(ch_item):
                msg_name = str(msg_item.data(MSG_ROLE) or "")
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    if sig_item is not None and sig_item.data(NODE_ROLE) == NODE_SIGNAL:
                        skey = self._signal_item_key(sig_item)
                        if skey:
                            self._sig_item_by_key[skey] = sig_item
                            sig_name = str(sig_item.data(SIG_ROLE) or "")
                            text = sig_item.text()
                            unit = ""
                            if "[" in text and text.endswith("]"):
                                unit = text[text.rfind("[") + 1:-1].strip()
                            self._sig_meta_by_key[skey] = (ch, msg_name, sig_name, unit)
                            self._sig_order_index[skey] = order_idx
                            order_idx += 1
                            if sig_name:
                                self._catalog_by_sig_name.setdefault(sig_name, []).append(skey)
                            if self._is_checkable(sig_item):
                                self._sig_checkable_keys.add(skey)
                                if sig_item.checkState() == Qt.CheckState.Checked:
                                    checked_cache.add(skey)
        self._checked_keys_cache = checked_cache
        self._tree_plot_styled_keys.intersection_update(self._sig_item_by_key.keys())

    def _remove_dbc_nodes(self, channel: int | None = None) -> int:
        """移除树里的 DBC 节点（连带其下报文/信号）；``channel=None`` 表示全部通道。"""
        removed = 0
        for row in range(self.signal_model.rowCount()):
            channel_item = self.signal_model.item(row)
            if channel is not None and int(channel_item.data(CH_ROLE) or 0) != channel:
                continue
            for idx in range(channel_item.rowCount() - 1, -1, -1):
                if channel_item.child(idx).data(NODE_ROLE) == NODE_DBC:
                    channel_item.takeRow(idx)
                    removed += 1
        if removed:
            self._rebuild_sig_item_index()
        return removed

    def _collect_dbc_by_channel(self) -> dict[int, str]:
        """回读树里实际存在的 DBC 绑定（通道号 → 绝对路径）。"""
        collected: dict[int, str] = {}
        for row in range(self.signal_model.rowCount()):
            channel_item = self.signal_model.item(row)
            channel = int(channel_item.data(CH_ROLE) or 0)
            for idx in range(channel_item.rowCount()):
                node = channel_item.child(idx)
                if node.data(NODE_ROLE) == NODE_DBC:
                    path = str(node.data(DBC_PATH_ROLE) or "")
                    if path:
                        collected[channel] = path
        return collected

    def clear_dbc_bindings(self) -> None:
        """「🗑 全部清除 DBC」：二次确认后清空映射与树里的 DBC 节点。"""
        has_nodes = any(
            self.signal_model.item(row).child(idx).data(NODE_ROLE) == NODE_DBC
            for row in range(self.signal_model.rowCount())
            for idx in range(self.signal_model.item(row).rowCount()))
        if not self.dbc_by_channel and not has_nodes:
            self._notify("当前没有已添加的 DBC")
            return
        answer = QMessageBox.question(
            self, "全部清除 DBC",
            "确定要清空所有通道的 DBC 绑定吗？\n\n"
            "此操作只移除 DBC（及其报文/信号），不影响已添加的 BLF 文件，且不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.dbc_by_channel.clear()
        self.missing_dbc_channels.clear()
        self._dbc_parse_channels.clear()
        self._rebuild_channel_summary()
        removed = self._remove_dbc_nodes()
        self._checks_guard = True
        try:
            for row in range(self.signal_model.rowCount()):
                ch_item = self.signal_model.item(row)
                if ch_item is None:
                    continue
                ch = int(ch_item.data(CH_ROLE) or 0)
                if ch < 0:
                    continue  # 外部数据顶层节点（其他数据）不是通道，不改名
                ch_item.setText(f"通道 Ch{ch}")
                ch_item.setData(None, Qt.ItemDataRole.ForegroundRole)
                ch_item.setToolTip(f"Ch{ch}\n未绑定 DBC")
        finally:
            self._checks_guard = False
        self._refresh_dbc_label()
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self._refresh_action_state()
        self.refresh_export_formula_panel()
        self._notify_preview_inputs_changed()
        self._notify(f"已清除全部 DBC（移除 {removed} 个 DBC 节点）", level="info", toast=True)

    def _refresh_dbc_label(self) -> None:
        bound = bool(self.dbc_by_channel)
        if not bound:
            self.dbc_label.setText("DBC：未绑定")
            self.dbc_label.setToolTip("在通道节点上右键「添加 DBC…」即可绑定")
        else:
            items = [f"Ch{ch}:{os.path.basename(p)}"
                     for ch, p in sorted(self.dbc_by_channel.items())]
            summary = " · ".join(items[:2])
            if len(items) > 2:
                summary += f"  +{len(items) - 2}"
            self.dbc_label.setText(f"DBC：{summary}")
            self.dbc_label.setToolTip("\n".join(
                f"Ch{ch} → {p}" for ch, p in sorted(self.dbc_by_channel.items())))
        self.dbc_label.setProperty("bound", bound)
        self.dbc_label.style().unpolish(self.dbc_label)
        self.dbc_label.style().polish(self.dbc_label)
        if hasattr(self, "lbl_dbc_side_badge"):
            cnt = len(self.dbc_by_channel)
            self.lbl_dbc_side_badge.setText(f"{cnt} DBC" if cnt else "0")
            self.lbl_dbc_side_badge.setToolTip(
                f"已绑定 {cnt} 个 DBC 通道文件（信号勾选数见下方「已选」筛选按钮）"
                if cnt else "尚未绑定 DBC 文件"
            )
            self.lbl_dbc_side_badge.setObjectName("panelBadge" if cnt else "panelSubtleBadge")
            self.lbl_dbc_side_badge.style().unpolish(self.lbl_dbc_side_badge)
            self.lbl_dbc_side_badge.style().polish(self.lbl_dbc_side_badge)
        self._sync_session_label()

    # --------------------------------------------------------- 配置预设 ----
    def current_export_policy(self) -> dict:
        """当前导出策略（含可选时间范围截取），与配置里的 ``export`` 完全同构（B3）。"""
        t_start, t_end = self._export_time_range()
        return {
            "split_by_message": bool(self.chk_split.isChecked()),
            "resample_hz": RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1],
            "export_format": FORMAT_CHOICES[max(0, self.combo_format.currentIndex())][1],
            "time_format": self._current_time_format(),
            "fill_policy": self._fill_policy(),
            "ffill_max_gap_ms": self._fill_gap_ms(),
            "time_start_s": t_start,
            "time_end_s": t_end,
            "slice_time_mode": self._slice_time_mode,
            "decode_enum_text": bool(getattr(self, "chk_decode_enum_text", None) and self.chk_decode_enum_text.isChecked()),
            "export_computed": bool(getattr(self, "chk_export_computed", None) and self.chk_export_computed.isChecked()),
        }

    def current_export_defaults(self) -> dict:
        """当前默认导出配置（包含导出策略与输出目录规则，不改变预设 export schema）。"""
        return {
            **self.current_export_policy(),
            "out_dir_rule": (
                self.export_out_dir.rule()
                if hasattr(self, "export_out_dir") else export_defaults.OUT_DIR_RULE_ASK
            ),
            "out_dir_custom": (
                self.export_out_dir.custom_dir()
                if hasattr(self, "export_out_dir") else ""
            ),
        }

    def _save_export_defaults(self) -> None:
        """持久化当前导出配置为默认配置（下次启动自动恢复）。"""
        try:
            export_defaults.save_export_defaults(self.current_export_defaults())
            self._notify("已保存为默认导出配置", level="success")
        except OSError as exc:
            self._notify(f"保存默认导出配置失败：{exc}", level="error")

    def _load_saved_export_defaults(self) -> bool:
        """若存在用户保存的默认导出配置，则在启动阶段自动恢复。"""
        saved = export_defaults.load_export_defaults()
        if not saved:
            return False
        self.apply_export_policy(saved)
        return True

    def _fill_gap_ms(self) -> float | None:
        """最大保持时长（毫秒）；0 = 不限 → ``None``。"""
        value = float(self.spin_fill_gap.value())
        return None if value <= 0 else value

    def apply_export_policy(self, export: dict | None) -> None:
        """把配置里的导出策略写回控件（6 个字段逐个同步；缺字段用默认值兜底）。"""
        export = export if isinstance(export, dict) else {}
        self.chk_split.setChecked(bool(export.get("split_by_message", True)))
        hz = export.get("resample_hz")
        self.combo_resample.setCurrentIndex(next(
            (i for i, (_label, value) in enumerate(RESAMPLE_CHOICES) if value == hz), 0))
        fmt = export.get("export_format")
        self.combo_format.setCurrentIndex(next(
            (i for i, (_label, value) in enumerate(FORMAT_CHOICES) if value == fmt), 0))
        time_format = export.get("time_format")
        self.combo_time_format.setCurrentIndex(next(
            (i for i, (_label, value) in enumerate(TIME_FORMAT_CHOICES)
             if value == time_format), 0))
        self._sync_resample_hint()
        policy = export.get("fill_policy")
        if policy in FILL_INDEX:
            self._fill_touched = True
            self._set_fill_policy(str(policy))
        else:
            self._fill_touched = False
        gap = export.get("ffill_max_gap_ms")
        self.spin_fill_gap.setValue(float(gap) if isinstance(gap, (int, float))
                                    and not isinstance(gap, bool) and gap > 0 else 0.0)
        if hasattr(self, "chk_time_range"):
            ts = export.get("time_start_s")
            te = export.get("time_end_s")
            has_ts = isinstance(ts, (int, float)) and not isinstance(ts, bool) and float(ts) >= 0.0
            has_te = isinstance(te, (int, float)) and not isinstance(te, bool) and float(te) > 0.0
            active = bool(has_ts or has_te)
            self.chk_time_range.setChecked(active)
            self.spin_time_start.setValue(float(ts) if has_ts else 0.0)
            self.spin_time_end.setValue(float(te) if has_te else 0.0)
            if export.get("slice_time_mode") in ("relative", "absolute"):
                self._set_slice_time_mode(str(export["slice_time_mode"]))
            self._on_rel_spin_changed()
        if hasattr(self, "chk_decode_enum_text"):
            self.chk_decode_enum_text.setChecked(bool(export.get("decode_enum_text", False)))
        if hasattr(self, "chk_export_computed"):
            self.chk_export_computed.setChecked(bool(export.get("export_computed", True)))
        if hasattr(self, "export_out_dir") and ("out_dir_rule" in export or "out_dir_custom" in export):
            self.export_out_dir.set_rule(export.get("out_dir_rule"), export.get("out_dir_custom"))
        self._sync_fill_hint()
        self.refresh_export_formula_panel(sync_estimate=False)
        self._sync_convert_params_summary()

    def apply_dbc_map(self, dbc_by_channel: dict | None) -> set[int]:
        """用配置里的 DBC 映射替换当前绑定；路径不存在的通道记入 ``missing_dbc_channels``。"""
        self.dbc_by_channel = {int(ch): str(path) for ch, path in (dbc_by_channel or {}).items()}
        self.missing_dbc_channels = set()
        self._remove_dbc_nodes()
        for channel in sorted(self.dbc_by_channel):
            path = self.dbc_by_channel[channel]
            node = self._upsert_dbc_node(channel, path, DBC_STATUS_PENDING)
            if not os.path.isfile(path):
                self.missing_dbc_channels.add(channel)
                node.setForeground(_dbc_error_color())
                node.setIcon(ui_icons.icon("file-dbc", size=14, color=theme_tokens.current().error))
                node.setToolTip(f"{path}\nDBC 文件不存在（配置里的路径已失效）")
        for channel in sorted(self.dbc_by_channel):
            self._reveal_dbc_node(channel)
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._refresh_action_state()
        return self.missing_dbc_channels

    def _collect_full_preview_settings(self) -> dict:
        """汇总完整预览与已选信号状态（即使尚未点「开始预览」也保留已选顺序、显隐、参考线与配色）。"""
        merged: dict = dict(self._preview_view_settings or {})
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            try:
                live = ws.plot_settings()
            except RuntimeError:
                live = {}
            if isinstance(live, dict):
                if ws.has_data():
                    merged.update(live)
                else:
                    # 未打开会话时，保留已设置的模式/配色/参考线/共轴组，不让空的 styles/visible 覆盖旧缓存
                    for k in ("mode", "palette_id", "show_units"):
                        if k in live:
                            merged[k] = live[k]
                    if live.get("reference_lines"):
                        merged["reference_lines"] = live["reference_lines"]
                    elif "reference_lines" in merged and not ws.canvas.reference_lines():
                        # 用户显式删空了参考线时同步清空
                        merged.pop("reference_lines", None)
                    if live.get("axis_groups"):
                        merged["axis_groups"] = live["axis_groups"]
                    if live.get("unit_overrides"):
                        merged["unit_overrides"] = live["unit_overrides"]
                    if live.get("decimals_overrides"):
                        merged["decimals_overrides"] = live["decimals_overrides"]
                    if live.get("computed_signals"):
                        merged["computed_signals"] = live["computed_signals"]
                    elif "computed_signals" in merged and not ws.computed_specs():
                        merged.pop("computed_signals", None)
        if self._selected_order:
            merged["selected_order"] = list(self._selected_order)
            if not merged.get("order"):
                merged["order"] = list(self._selected_order)
        if self._pre_load_visible:
            merged["pre_load_visible"] = {
                str(k): bool(v) for k, v in self._pre_load_visible.items()
            }
            if not (ws is not None and ws.has_data()) and self._selected_order:
                merged["visible"] = [
                    k for k in self._selected_order if self._pre_load_visible.get(k, True)
                ]
        # 手动添加但暂无数据的空通道（不随默认预置生成，仅用户显式添加的才保存）
        try:
            manual_channels = sorted(
                int(c) for c in (getattr(self, "_manual_channels", set()) or set())
                if isinstance(c, int) and 1 <= int(c) <= 64
            )
        except Exception:  # noqa: BLE001
            manual_channels = []
        if manual_channels:
            merged["manual_channels"] = manual_channels
        else:
            merged.pop("manual_channels", None)
        # 快照全部多视图标签页（共享数据源，各自保存独立信号与视图设置）
        self._snapshot_active_tab()
        merged["tabs"] = [t.to_dict() for t in self._view_tabs]
        merged["active_tab_index"] = int(self._active_tab_index)
        merged["link_time_axis"] = bool(self._link_time_axis)
        return merged

    def _apply_manual_channel_slots(self, channels) -> None:
        """恢复工程/预设里保存的手动通道（仅显式添加的空通道；不预置任何默认通道）。"""
        if not isinstance(channels, (list, tuple)):
            return
        model = getattr(self, "signal_model", None)
        if model is None:
            return
        prev = self._checks_guard
        self._checks_guard = True
        try:
            for raw in channels:
                try:
                    ch = int(raw)
                except (TypeError, ValueError):
                    continue
                if 1 <= ch <= 64:
                    self.channel_slots.add(ch)
                    self._manual_channels.add(ch)
                    self._channel_item(ch)
        finally:
            self._checks_guard = prev

    def _apply_preview_settings_snapshot(self, preview_settings: dict | None) -> None:
        """恢复预设或工作区中的预览配置（含多标签页、已选顺序、显隐、参考线、配色与样式）。"""
        if not isinstance(preview_settings, dict) or not preview_settings:
            return
        self._preview_view_settings = dict(preview_settings)
        self._preview_settings_from_preset = True
        ws = getattr(self, "preview_workspace", None)
        self._apply_manual_channel_slots(preview_settings.get("manual_channels"))

        raw_tabs = preview_settings.get("tabs")
        if isinstance(raw_tabs, list) and raw_tabs:
            parsed_tabs = [
                view_tabs.ViewTabState.from_dict(item, fallback_title=f"视图 {idx + 1}")
                for idx, item in enumerate(raw_tabs)
                if isinstance(item, dict)
            ]
            if parsed_tabs:
                self._view_tabs = parsed_tabs
                raw_idx = int(preview_settings.get("active_tab_index", 0) or 0)
                self._active_tab_index = max(0, min(raw_idx, len(self._view_tabs) - 1))
                self._tab_counter = max(self._tab_counter, len(self._view_tabs))
                self._link_time_axis = bool(preview_settings.get("link_time_axis", False))
                if ws is not None and hasattr(ws, "tab_strip"):
                    ws.tab_strip.set_tabs(
                        [t.title for t in self._view_tabs], self._active_tab_index
                    )
                    ws.tab_strip.set_link_time(self._link_time_axis)
                active = self._view_tabs[self._active_tab_index]
                self._selected_order = list(active.selected_keys)
                self._pre_load_visible = dict(active.pre_load_visible)
                if ws is not None:
                    ws.apply_plot_settings(active.plot_settings or preview_settings)
                self.refresh_export_formula_panel()
                return

        saved_order = preview_settings.get("selected_order") or preview_settings.get("order")
        if isinstance(saved_order, list):
            self._selected_order = list(dict.fromkeys(str(k) for k in saved_order if k))
        saved_pre_vis = preview_settings.get("pre_load_visible")
        if isinstance(saved_pre_vis, dict):
            self._pre_load_visible = {str(k): bool(v) for k, v in saved_pre_vis.items()}
        elif isinstance(preview_settings.get("visible"), list):
            vis_set = {str(k) for k in preview_settings["visible"] if k}
            if self._selected_order:
                self._pre_load_visible = {k: (k in vis_set) for k in self._selected_order}
        if ws is not None:
            ws.apply_plot_settings(preview_settings)
        self.refresh_export_formula_panel()

    # ------------------------------------------------------- 多标签页视图管理 ----
    def view_tabs_list(self) -> list[view_tabs.ViewTabState]:
        return list(self._view_tabs)

    def active_view_tab(self) -> view_tabs.ViewTabState:
        self._active_tab_index = max(0, min(self._active_tab_index, len(self._view_tabs) - 1))
        return self._view_tabs[self._active_tab_index]

    def _snapshot_active_tab(self) -> None:
        if not self._view_tabs:
            return
        idx = max(0, min(self._active_tab_index, len(self._view_tabs) - 1))
        tab = self._view_tabs[idx]
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            ws.capture_tab_snapshot(
                tab,
                selected_keys=list(self._selected_order),
                pre_load_visible=dict(self._pre_load_visible),
            )
        else:
            tab.selected_keys = list(self._selected_order)
            tab.pre_load_visible = dict(self._pre_load_visible)

    def _sync_tree_checks_to_keys(self, keys: list[str]) -> None:
        """把 DBC 信号树的勾选态精确同步为指定信号 key 列表（仅增量更新差集节点与受影响父节点）。"""
        wanted = {str(k) for k in (keys or []) if k}
        prev = self._checks_guard
        self._checks_guard = True
        affected_msgs: list[QStandardItem] = []
        affected_msg_ids: set[int] = set()
        affected_chs: list[QStandardItem] = []
        affected_ch_ids: set[int] = set()
        paused_updates = False
        try:
            items_map = self._sig_item_by_key
            if items_map and self._checked_keys_cache is not None:
                wanted_valid = wanted & self._sig_checkable_keys
                to_uncheck = self._checked_keys_cache - wanted_valid
                to_check = wanted_valid - self._checked_keys_cache
                total_delta = len(to_uncheck) + len(to_check)
                if total_delta > 8:
                    self.signal_view.setUpdatesEnabled(False)
                    paused_updates = True
                for target_state, delta_keys in (
                    (Qt.CheckState.Unchecked, to_uncheck),
                    (Qt.CheckState.Checked, to_check),
                ):
                    for k in delta_keys:
                        sig_item = items_map.get(k)
                        if sig_item is None:
                            continue
                        if sig_item.checkState() != target_state:
                            sig_item.setCheckState(target_state)
                        msg_item = sig_item.parent()
                        if msg_item is not None and id(msg_item) not in affected_msg_ids:
                            affected_msg_ids.add(id(msg_item))
                            affected_msgs.append(msg_item)
                            p = msg_item.parent()
                            while p is not None and p.data(NODE_ROLE) != NODE_CHANNEL:
                                p = p.parent()
                            if p is not None and id(p) not in affected_ch_ids:
                                affected_ch_ids.add(id(p))
                                affected_chs.append(p)
                self._checked_keys_cache = set(wanted_valid)
            elif items_map:
                for k, sig_item in items_map.items():
                    if not self._is_checkable(sig_item):
                        continue
                    target = Qt.CheckState.Checked if (k in wanted) else Qt.CheckState.Unchecked
                    if sig_item.checkState() != target:
                        sig_item.setCheckState(target)
                        msg_item = sig_item.parent()
                        if msg_item is not None and id(msg_item) not in affected_msg_ids:
                            affected_msg_ids.add(id(msg_item))
                            affected_msgs.append(msg_item)
                            p = msg_item.parent()
                            while p is not None and p.data(NODE_ROLE) != NODE_CHANNEL:
                                p = p.parent()
                            if p is not None and id(p) not in affected_ch_ids:
                                affected_ch_ids.add(id(p))
                                affected_chs.append(p)
            else:
                for row in range(self.signal_model.rowCount()):
                    ch_item = self.signal_model.item(row)
                    if ch_item is None:
                        continue
                    for msg_item in self._iter_messages(ch_item):
                        for idx in range(msg_item.rowCount()):
                            sig_item = msg_item.child(idx)
                            if sig_item is None or sig_item.data(NODE_ROLE) != NODE_SIGNAL:
                                continue
                            if not self._is_checkable(sig_item):
                                continue
                            k = self._signal_item_key(sig_item)
                            target = Qt.CheckState.Checked if (k in wanted) else Qt.CheckState.Unchecked
                            if sig_item.checkState() != target:
                                sig_item.setCheckState(target)
                                if id(msg_item) not in affected_msg_ids:
                                    affected_msg_ids.add(id(msg_item))
                                    affected_msgs.append(msg_item)
                                if id(ch_item) not in affected_ch_ids:
                                    affected_ch_ids.add(id(ch_item))
                                    affected_chs.append(ch_item)
            for msg_item in affected_msgs:
                self._recalc_parent(msg_item)
            for ch_item in affected_chs:
                self._recalc_parent(ch_item)
        finally:
            self._checks_guard = prev
            if paused_updates:
                self.signal_view.setUpdatesEnabled(True)
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_action_state()

    def _union_selection_across_tabs(self) -> dict[str, dict[str, list[str]]]:
        """收集全部标签页的信号并集，供共享 PlotSession 一次性构建磁盘帧缓存。"""
        self._snapshot_active_tab()
        all_keys: list[str] = []
        seen: set[str] = set()
        for tab in self._view_tabs:
            for k in tab.selected_keys:
                if k not in seen:
                    seen.add(k)
                    all_keys.append(k)
        for k in self._selected_order:
            if k not in seen:
                seen.add(k)
                all_keys.append(k)
        # 一并纳入各计算信号引用的原始输入信号，确保帧缓存一次性落盘
        ws = getattr(self, "preview_workspace", None)
        if ws is not None and hasattr(ws, "computed_dependency_keys"):
            for dep in ws.computed_dependency_keys(catalog_keys=self._catalog_signal_keys()):
                if dep not in seen:
                    seen.add(dep)
                    all_keys.append(dep)
        for tab in self._view_tabs:
            for raw_cs in (tab.plot_settings.get("computed_signals") or []):
                spec = computed_expr.ComputedSignalSpec.from_dict(raw_cs)
                if spec is None:
                    continue
                for v in spec.vars.values():
                    if v and not v.startswith("calc/") and v not in seen:
                        seen.add(v)
                        all_keys.append(v)
        return view_tabs.selection_dict_from_keys(all_keys)

    def _on_link_time_toggled(self, linked: bool) -> None:
        self._link_time_axis = bool(linked)
        self._notify(
            "已开启标签页时间轴联动" if self._link_time_axis else "已切回各标签页独立时间轴",
            level="info", toast=False,
        )

    def create_view_tab(self, title: str | None = None, *, switch: bool = True) -> int:
        """新建空白视图标签页（共享同一 BLF + DBC 会话）。"""
        self._snapshot_active_tab()
        self._tab_counter += 1
        name = str(title or "").strip() or f"视图 {self._tab_counter}"
        existing_titles = {t.title for t in self._view_tabs}
        while name in existing_titles:
            self._tab_counter += 1
            name = f"视图 {self._tab_counter}"
        # 继承当前配色方案，其余信号与参考线全新开始
        ws = getattr(self, "preview_workspace", None)
        base_ps = {"palette_id": ws.palette_id()} if ws is not None else {}
        new_tab = view_tabs.ViewTabState(title=name, plot_settings=base_ps)
        self._view_tabs.append(new_tab)
        new_idx = len(self._view_tabs) - 1
        if ws is not None:
            ws.tab_strip.set_tabs([t.title for t in self._view_tabs], self._active_tab_index)
        if switch:
            self.switch_view_tab(new_idx)
        return new_idx

    def duplicate_view_tab(self, index: int) -> int:
        """复制指定标签页（包含已选信号、样式、参考线与视窗）。"""
        if not (0 <= index < len(self._view_tabs)):
            return self._active_tab_index
        if index == self._active_tab_index:
            self._snapshot_active_tab()
        src = self._view_tabs[index]
        copy_title = f"{src.title} (副本)"
        existing = {t.title for t in self._view_tabs}
        n = 2
        while copy_title in existing:
            copy_title = f"{src.title} (副本 {n})"
            n += 1
        dup = src.clone(copy_title)
        insert_at = index + 1
        self._view_tabs.insert(insert_at, dup)
        if insert_at <= self._active_tab_index:
            self._active_tab_index += 1
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            ws.tab_strip.set_tabs([t.title for t in self._view_tabs], self._active_tab_index)
        self.switch_view_tab(insert_at)
        return insert_at

    def rename_view_tab(self, index: int, new_title: str) -> None:
        cleaned = str(new_title or "").strip()
        if not cleaned or not (0 <= index < len(self._view_tabs)):
            return
        self._view_tabs[index].title = cleaned
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            ws.tab_strip.set_tab_title(index, cleaned)

    def close_view_tab(self, index: int) -> bool:
        """关闭指定标签页（至少保留 1 个标签页）。"""
        if self._tab_switch_guard:
            return False
        if len(self._view_tabs) <= 1 or not (0 <= index < len(self._view_tabs)):
            return False
        self._tab_switch_guard = True
        try:
            closing_active = (index == self._active_tab_index)
            ws = getattr(self, "preview_workspace", None)
            linked_vp = (
                [float(ws.canvas._view[0]), float(ws.canvas._view[1])]  # noqa: SLF001
                if (closing_active and ws is not None and ws.has_data() and self._link_time_axis)
                else None
            )
            self._view_tabs.pop(index)
            if closing_active:
                next_idx = max(0, min(index, len(self._view_tabs) - 1))
                self._active_tab_index = next_idx
                if ws is not None:
                    ws.tab_strip.remove_tab(index, next_idx)
                self._activate_tab_index_ui(next_idx, linked_viewport=linked_vp)
            else:
                if index < self._active_tab_index:
                    self._active_tab_index -= 1
                if ws is not None:
                    ws.tab_strip.remove_tab(index, self._active_tab_index)
            return True
        finally:
            self._tab_switch_guard = False

    def close_other_view_tabs(self, keep_index: int) -> None:
        if self._tab_switch_guard:
            return
        if len(self._view_tabs) <= 1 or not (0 <= keep_index < len(self._view_tabs)):
            return
        self._tab_switch_guard = True
        try:
            was_active = (keep_index == self._active_tab_index)
            if was_active:
                self._snapshot_active_tab()
            ws = getattr(self, "preview_workspace", None)
            linked_vp = (
                [float(ws.canvas._view[0]), float(ws.canvas._view[1])]  # noqa: SLF001
                if (not was_active and ws is not None and ws.has_data() and self._link_time_axis)
                else None
            )
            kept = self._view_tabs[keep_index]
            self._view_tabs = [kept]
            self._active_tab_index = 0
            if ws is not None:
                ws.tab_strip.set_tabs([kept.title], 0)
            if not was_active:
                self._activate_tab_index_ui(0, linked_viewport=linked_vp)
        finally:
            self._tab_switch_guard = False

    def move_view_tab(self, from_idx: int, to_idx: int) -> None:
        if not (0 <= from_idx < len(self._view_tabs) and 0 <= to_idx < len(self._view_tabs)):
            return
        if from_idx == to_idx:
            return
        active_id = self._view_tabs[self._active_tab_index].id
        item = self._view_tabs.pop(from_idx)
        self._view_tabs.insert(to_idx, item)
        for i, t in enumerate(self._view_tabs):
            if t.id == active_id:
                self._active_tab_index = i
                break

    def switch_view_tab(self, index: int) -> None:
        """切换当前视图标签页（共享 PlotSession，仅对目标标签页信号懒加载金字塔）。"""
        if self._tab_switch_guard:
            return
        if not (0 <= index < len(self._view_tabs)):
            return
        if index == self._active_tab_index:
            return
        self._tab_switch_guard = True
        try:
            self._snapshot_active_tab()
            ws = getattr(self, "preview_workspace", None)
            linked_vp = (
                [float(ws.canvas._view[0]), float(ws.canvas._view[1])]  # noqa: SLF001
                if (ws is not None and ws.has_data() and self._link_time_axis)
                else None
            )
            self._active_tab_index = int(index)
            if ws is not None:
                ws.tab_strip.set_current_index(self._active_tab_index)
            self._activate_tab_index_ui(self._active_tab_index, linked_viewport=linked_vp)
        finally:
            self._tab_switch_guard = False

    def _activate_tab_index_ui(self, index: int, *, linked_viewport: list[float] | None) -> None:
        tab = self._view_tabs[index]
        self._selected_order = list(tab.selected_keys)
        self._pre_load_visible = dict(tab.pre_load_visible)
        self._sync_tree_checks_to_keys(tab.selected_keys)
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            ws.apply_tab_state(
                tab,
                link_time_axis=self._link_time_axis,
                linked_viewport=linked_viewport,
            )
            if ws.has_data() and not tab.selected_keys:
                self._refresh_empty_tab_quick_picker()
            self._preview_view_settings = ws.plot_settings()
        if ws is None or not ws.has_data():
            self._sync_plot_state_to_tree()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self.refresh_export_formula_panel()

    def _collect_quick_loaded_candidates(self) -> tuple[list[dict], list[tuple[int, str, int]]]:
        """收集当前共享 PlotSession 中已加载/缓存的候选信号与其它非空视图列表。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return [], []
        other_tab_keys: set[str] = set()
        other_tabs: list[tuple[int, str, int]] = []
        for idx, t in enumerate(self._view_tabs):
            if idx == self._active_tab_index:
                continue
            cnt = len(t.selected_keys)
            if cnt > 0:
                other_tabs.append((idx, t.title, cnt))
                other_tab_keys.update(t.selected_keys)
        items = ws.loaded_session_signal_items(
            exclude_keys=set(self._selected_order),
            other_tab_keys=other_tab_keys,
        )
        return items, other_tabs

    def _refresh_empty_tab_quick_picker(self) -> None:
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return
        items, other_tabs = self._collect_quick_loaded_candidates()
        ws.show_empty_tab_picker(items, other_tabs=other_tabs)

    def _on_quick_add_loaded_signals(self, keys: list[str]) -> None:
        valid = [str(k) for k in (keys or []) if k]
        if not valid:
            return
        self._on_signals_dragged_in(valid, -1)
        self._notify(f"已添加 {len(valid)} 个已加载信号到当前视图", level="success", toast=True)

    def _on_copy_signals_from_tab(self, src_idx: int) -> None:
        if not (0 <= src_idx < len(self._view_tabs)) or src_idx == self._active_tab_index:
            return
        src = self._view_tabs[src_idx]
        keys = list(src.selected_keys or [])
        if not keys:
            return
        self._on_signals_dragged_in(keys, -1)
        self._notify(
            f"已从「{src.title}」复制 {len(keys)} 个信号到当前视图",
            level="success",
            toast=True,
        )

    def _open_quick_add_loaded_dialog(self) -> None:
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            self._notify("请先开始预览载入会话，再从已加载信号快速添加", level="info", toast=True)
            return
        items, other_tabs = self._collect_quick_loaded_candidates()
        if not items and not other_tabs:
            self._notify("当前会话中所有已加载信号均已在本视图中", level="info", toast=True)
            return
        if self.quiet_dialogs:
            return
        dlg = LoadedSignalsPickerDialog(items, other_tabs=other_tabs, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.copy_tab_index is not None:
            self._on_copy_signals_from_tab(dlg.copy_tab_index)
        elif dlg.chosen_keys:
            self._on_quick_add_loaded_signals(dlg.chosen_keys)

    def _write_preview_settings(self, path: Path) -> None:
        """把完整预览设置附加到预设 JSON（不改 schema / 其它字段）。"""
        snapshot = self._collect_full_preview_settings()
        self._preview_view_settings = snapshot
        if not snapshot:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            data[PREVIEW_PRESET_KEY] = snapshot
            tmp = Path(path).with_name(Path(path).name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, Path(path))
        except (OSError, ValueError):
            try:
                tmp.unlink()
            except (OSError, UnboundLocalError):
                pass

    def _read_preview_settings(self, path: Path | str) -> dict:
        """从预设 JSON 读取预览设置；旧预设没有该字段时返回空 dict。"""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        value = data.get(PREVIEW_PRESET_KEY) if isinstance(data, dict) else None
        return value if isinstance(value, dict) else {}

    # --------------------------------------------------------- 设置与诊断 ----
    def open_settings_dialog(self) -> None:
        """「⚙ 设置」：打开或收起右侧非模态全局设置滑出抽屉。"""
        if hasattr(self, "settings_drawer"):
            self._sync_settings_drawer_fields()
            self._reposition_settings_drawer()
            self.settings_drawer.toggle_page("settings", animate=True)
            self._reposition_settings_drawer()

    def open_log_dir(self) -> None:
        """用系统文件管理器定位到日志目录（gui.log / crash.log）。"""
        target = log_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("[GUI] 无法创建日志目录 %s：%s", target, exc)
            self._notify(f"日志目录不可用：{target}", level="error", toast=True)
            return
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        if not opened:
            logger.warning("[GUI] 打开日志目录失败：%s", target)
        self._notify(f"日志目录：{target}")

    def open_config_dir(self) -> None:
        """用系统文件管理器定位到配置预设目录。"""
        target = preset_store.config_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("[GUI] 无法创建配置目录 %s：%s", target, exc)
            self._notify(f"配置目录不可用：{target}", level="error", toast=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        self._notify(f"配置目录：{target}")

    def _apply_cache_settings(self, budget: int, cache_dir: str | None,
                              *, persist: bool = True) -> bool:
        """更新内存中的缓存设置（可选持久化），并刷新 tooltip。"""
        budget = int(budget)
        if not (preset_store.CACHE_BUDGET_MIN_MB <= budget
                <= preset_store.CACHE_BUDGET_MAX_MB):
            return False
        cache_dir = str(Path(cache_dir).expanduser()) if cache_dir else None
        self.preview_cache_budget_mb = budget
        self.preview_cache_dir = cache_dir
        self._cache_settings = {"cache_budget_mb": budget, "cache_dir": cache_dir}
        self._refresh_settings_tooltip()
        if persist:
            try:
                preset_store.save_settings(self._cache_settings)
            except preset_store.PresetError as exc:
                self._notify(f"缓存上限已设为 {budget} MiB（但设置写入失败：{exc}）",
                             level="warning", toast=True)
                return True
        self._notify(f"缓存上限已设为 {budget} MiB")
        return True

    def save_preset(self, name: str) -> Path:
        """把当前 DBC 映射 + 选中信号 + 导出策略保存为命名配置，返回落盘路径。"""
        path = preset_store.save_preset(
            name, dict(self.dbc_by_channel), self.build_selection(), self.current_export_policy())
        self.current_preset_name = path.stem
        self._write_preview_settings(path)
        self._sync_preset_pill()
        return path

    def save_config_dialog(self) -> None:
        """「💾 保存配置」：命名（预填当前配置名）→ 同名询问覆盖。"""
        name, accepted = QInputDialog.getText(
            self, "保存配置", "配置名称（不同 DBC / 信号组合建议分开命名）：",
            text=self.current_preset_name or "")
        if not accepted:
            return
        try:
            safe = preset_store.safe_name(name)
        except preset_store.PresetError as exc:
            QMessageBox.warning(self, "配置名无效", str(exc))
            return
        if preset_store.preset_path(safe).exists():
            answer = QMessageBox.question(
                self, "覆盖配置", f"配置「{safe}」已存在，是否覆盖？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            path = self.save_preset(name)
        except preset_store.PresetError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self._notify(f"配置「{path.stem}」已保存", level="success", toast=True)

    def load_config_dialog(self) -> None:
        """「📂 加载配置」：按修改时间倒序展示可搜索选择器，选中后交给 :meth:`apply_preset`。"""
        presets, skipped = preset_store.scan_presets()
        if not presets:
            QMessageBox.information(self, "加载配置", "配置目录中还没有可用配置。")
            return
        chosen = PresetPickerDialog.pick(
            self,
            presets,
            title="加载配置",
            action_text="加载",
            preview_reader=self._read_preview_settings,
        )
        if chosen is None:
            return
        self.apply_preset(chosen, skipped=skipped)

    def apply_preset(self, preset, skipped: int = 0) -> None:
        """加载配置：DBC 映射 → 自动解析 → 解析完成后恢复勾选 → 应用导出策略与预览设置。"""
        self.current_preset_name = preset.name
        self._sync_preset_pill()
        preview_settings = self._read_preview_settings(preset.path)
        if preview_settings:
            self._apply_preview_settings_snapshot(preview_settings)
        else:
            self._preview_settings_from_preset = False
        missing = self.apply_dbc_map(preset.dbc_by_channel)
        self.apply_export_policy(preset.export)
        self.refresh_export_formula_panel()
        warn_suffix = (f"；参数已修正：{'；'.join(preset.warnings)}"
                       if getattr(preset, "warnings", None) else "")
        if KERNEL_READY and (self.entries or self.dbc_by_channel):
            self._pending_restore = {"name": preset.name, "selected": preset.selected,
                                     "preview": preview_settings,
                                     "skipped": skipped, "warnings": list(getattr(preset, "warnings", []) or [])}
            self._notify(
                f"正在加载配置「{preset.name}」（DBC {len(self.dbc_by_channel)} 个，"
                f"缺失 {len(missing)} 个）…{warn_suffix}")
            self.start_parse_signals()
            return
        message = (f"配置「{preset.name}」已加载：DBC {len(self.dbc_by_channel)} 个"
                   f"（缺失 {len(missing)} 个）{warn_suffix}")
        if not KERNEL_READY:
            message += "；内核未就绪，暂无法恢复信号勾选"
        self._notify(message, level="success", toast=True)

    def save_last_workspace(self) -> Path | None:
        """保存当前工作区快照（BLF 列表 / DBC 绑定 / 已选信号 / 预览设置），供下次启动自动恢复。"""
        payload = {
            "version": 1,
            "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "workspace_mode": self._workspace_mode,
            "preset_name": self.current_preset_name or "",
            "blf_paths": [e.path for e in self.entries],
            "dbc_by_channel": {str(int(ch)): str(p) for ch, p in self.dbc_by_channel.items()},
            "selected": self.build_selection(),
            "export": self.current_export_policy(),
            "preview": self._collect_full_preview_settings(),
            "external_sources": [r.to_dict() for r in self.external_sources.list_sources()],
        }
        return preset_store.save_last_workspace(payload)

    def restore_last_workspace(self) -> bool:
        """读取并恢复上次保存的工作区快照（文件已移动/删除的静默跳过）。"""
        snap = preset_store.read_last_workspace()
        if not snap:
            return False
        blf_paths = [str(p) for p in (snap.get("blf_paths") or []) if isinstance(p, str) and os.path.isfile(p)]
        raw_dbc = snap.get("dbc_by_channel") if isinstance(snap.get("dbc_by_channel"), dict) else {}
        dbc_map: dict[int, str] = {}
        for k, v in raw_dbc.items():
            try:
                ch = int(k)
            except (TypeError, ValueError):
                continue
            if isinstance(v, str) and v.strip():
                dbc_map[ch] = v
        preview_settings = snap.get("preview") if isinstance(snap.get("preview"), dict) else {}
        selected = snap.get("selected") if isinstance(snap.get("selected"), dict) else {}
        export = snap.get("export") if isinstance(snap.get("export"), dict) else None
        raw_ext = snap.get("external_sources")
        ext_items = [e for e in raw_ext if isinstance(e, dict)] if isinstance(raw_ext, list) else []
        if not blf_paths and not dbc_map and not preview_settings and not ext_items:
            return False
        if snap.get("preset_name"):
            self.current_preset_name = str(snap["preset_name"])
            self._sync_preset_pill()
        if preview_settings:
            self._apply_preview_settings_snapshot(preview_settings)
        if export:
            self.apply_export_policy(export)
        if blf_paths:
            self.add_blf_paths(blf_paths)
        if dbc_map:
            self.apply_dbc_map(dbc_map)
        if ext_items:
            self._restore_external_sources_from_snapshot(ext_items)
        self.refresh_export_formula_panel()
        if KERNEL_READY and (self.entries or self.dbc_by_channel):
            self._pending_restore = {
                "name": self.current_preset_name or "上次工作区",
                "selected": selected,
                "preview": preview_settings,
                "skipped": 0,
                "warnings": [],
                "is_workspace_restore": True,
            }
            self.start_parse_signals()
        self._notify("已恢复上次工作区", level="info", toast=False)
        return True

    def maybe_restore_last_workspace(self) -> bool:
        """启动阶段按设置决定是否自动恢复上次工作区。"""
        if not self._restore_last_workspace_enabled:
            return False
        if os.environ.get("FBLF_NO_RESTORE_WORKSPACE"):
            return False
        try:
            return self.restore_last_workspace()
        except Exception as exc:  # noqa: BLE001 - 恢复失败绝不能阻断启动
            logger.warning("[GUI] 恢复上次工作区失败：%s", exc)
            return False

    def import_config_dialog(self) -> None:
        """从外部 JSON 文件导入共享配置并立即应用。"""
        start_dir = self._pref_dir("last_preset_dir", str(preset_store.config_dir()))
        src, _flt = QFileDialog.getOpenFileName(
            self, "导入配置 JSON", start_dir, "JSON 配置文件 (*.json);;所有文件 (*)")
        if not src:
            return
        self._remember_dir("last_preset_dir", src)
        try:
            preset = preset_store.import_preset_file(src)
        except preset_store.PresetError as exc:
            if not self.quiet_dialogs:
                QMessageBox.warning(self, "导入配置失败", str(exc))
            return
        self.apply_preset(preset)
        self._notify(f"已导入并应用配置「{preset.name}」", level="success", toast=True)

    def export_config_dialog(self) -> None:
        """把选中的已保存配置导出为独立 JSON 文件，便于团队共享。"""
        presets, _skipped = preset_store.scan_presets()
        if not presets:
            QMessageBox.information(self, "导出配置", "配置目录中还没有可导出的配置，请先保存配置。")
            return
        preset = PresetPickerDialog.pick(
            self,
            presets,
            title="导出配置",
            action_text="导出…",
            preview_reader=self._read_preview_settings,
        )
        if preset is None:
            return
        start_dir = self._pref_dir("last_preset_dir", str(Path.home()))
        dst, _flt = QFileDialog.getSaveFileName(
            self, "导出配置 JSON", str(Path(start_dir) / f"{preset.name}.json"),
            "JSON 配置文件 (*.json);;所有文件 (*)")
        if not dst:
            return
        if not dst.lower().endswith(".json"):
            dst += ".json"
        self._remember_dir("last_preset_dir", dst)
        try:
            preset_store.export_preset_file(preset.path, dst)
        except preset_store.PresetError as exc:
            QMessageBox.warning(self, "导出配置失败", str(exc))
            return
        self._notify(f"配置「{preset.name}」已导出", level="success", toast=True)

    def delete_config_dialog(self) -> None:
        """「🗑 删除配置」：可搜索选择 + 二次确认后删除文件。"""
        presets, _skipped = preset_store.scan_presets()
        if not presets:
            QMessageBox.information(self, "删除配置", "配置目录中还没有可删除的配置。")
            return
        preset = PresetPickerDialog.pick(
            self,
            presets,
            title="删除配置",
            action_text="删除",
            preview_reader=self._read_preview_settings,
        )
        if preset is None:
            return
        answer = QMessageBox.question(
            self, "确认删除", f"确定删除配置「{preset.name}」吗？\n\n{preset.path}\n\n此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            removed = preset_store.delete_preset(preset.path)
        except preset_store.PresetError as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        if self.current_preset_name == preset.name:
            self.current_preset_name = None
            self._sync_preset_pill()
        self._notify(
            f"配置「{preset.name}」已删除" if removed else f"配置「{preset.name}」已不存在",
            level="info", toast=True)

    def _restore_selection(self, selected: dict | None) -> tuple[int, int]:
        """按 ``(通道, 报文, 信号)`` 恢复勾选；返回 ``(恢复数, 未匹配数)``。"""
        known: dict[tuple[int, str, str], QStandardItem] = {}
        for row in range(self.signal_model.rowCount()):
            channel_item = self.signal_model.item(row)
            channel = int(channel_item.data(CH_ROLE) or 0)
            for msg_item in self._iter_messages(channel_item):
                message = str(msg_item.data(MSG_ROLE) or "")
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    known[(channel, message, str(sig_item.data(SIG_ROLE) or ""))] = sig_item
        self._checks_guard = True
        try:  # 配置是"全量快照"：先全部取消，再精确勾选配置里的信号。
            for row in range(self.signal_model.rowCount()):
                self._apply_state_down(self.signal_model.item(row), Qt.CheckState.Unchecked)
        finally:
            self._checks_guard = False
        restored = missed = 0
        self._checks_guard = True
        try:
            for ch_key, messages in (selected or {}).items():
                try:
                    channel = int(ch_key)
                except (TypeError, ValueError):
                    continue
                for message, signals in (messages or {}).items():
                    for signal in signals or []:
                        item = known.get((channel, str(message), str(signal)))
                        if item is None:
                            missed += 1
                        else:
                            item.setCheckState(Qt.CheckState.Checked)
                            restored += 1
        finally:
            self._checks_guard = False
        # 显式重建已勾选缓存，杜绝恢复阶段 _checked_keys_cache 与树节点漂移
        if self._sig_item_by_key:
            self._checked_keys_cache = {
                k for k, item in self._sig_item_by_key.items()
                if self._is_checkable(item) and item.checkState() == Qt.CheckState.Checked
            }
        self._cascade_checks()
        self.signal_proxy.refresh_checked_rows()
        self._refresh_dbc_label()
        self._sync_select_all_checkbox()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self.last_restore = {"restored": restored, "missed": missed}
        return restored, missed

    def _restore_external_key_checks(self, keys: list[str]) -> int:
        """按保存的 ``ext/`` key 精确勾选外部表格信号。

        外部信号默认不勾选（见 ``external_signal_tree._checked_from_snapshot``），
        工程/预设恢复时必须按已保存的 key 精确补勾，否则已选的外部曲线会丢失。
        时间列不是信号叶子，不参与这里。
        """
        ext_keys = [
            str(k) for k in (keys or [])
            if external_signal_tree.is_external_key(k)
        ]
        if not ext_keys:
            return 0
        restored = 0
        prev = self._checks_guard
        self._checks_guard = True
        try:
            cache = self._checked_keys_cache
            for key in ext_keys:
                item = self._find_signal_item(key)
                if item is None:
                    continue
                if item.checkState() != Qt.CheckState.Checked:
                    item.setCheckState(Qt.CheckState.Checked)
                restored += 1
                if cache is not None:
                    cache.add(key)
        finally:
            self._checks_guard = prev
        self._cascade_checks()
        self._sync_selected_panel()
        return restored

    def _resolve_pending_restore_selection(
        self, pending: dict
    ) -> tuple[dict, list[str], dict[str, bool], dict]:
        """综合活动标签页快照、顶层 selected 与 preview.visible，推导恢复目标勾选与顺序。"""
        prev_cfg = pending.get("preview")
        prev_cfg = dict(prev_cfg) if isinstance(prev_cfg, dict) else {}
        active_tab = self.active_view_tab() if self._view_tabs else None
        active_ps = dict(active_tab.plot_settings) if (active_tab and active_tab.plot_settings) else {}
        effective_ps = active_ps or prev_cfg

        saved_order: list[str] = []
        if active_tab is not None and active_tab.selected_keys:
            saved_order = list(dict.fromkeys(str(k) for k in active_tab.selected_keys if k))
        if not saved_order:
            raw_order = effective_ps.get("selected_order") or effective_ps.get("order") or prev_cfg.get("selected_order") or prev_cfg.get("order")
            if isinstance(raw_order, list):
                saved_order = list(dict.fromkeys(str(k) for k in raw_order if k))
        if not saved_order:
            raw_vis = effective_ps.get("visible") or prev_cfg.get("visible")
            if isinstance(raw_vis, list):
                saved_order = list(dict.fromkeys(str(k) for k in raw_vis if k))

        saved_pre_vis: dict[str, bool] = {}
        if active_tab is not None and active_tab.pre_load_visible:
            saved_pre_vis = {str(k): bool(v) for k, v in active_tab.pre_load_visible.items()}
        elif isinstance(prev_cfg.get("pre_load_visible"), dict):
            saved_pre_vis = {str(k): bool(v) for k, v in prev_cfg["pre_load_visible"].items()}
        elif isinstance(effective_ps.get("visible"), list) and saved_order:
            vis_set = {str(k) for k in effective_ps["visible"] if k}
            saved_pre_vis = {k: (k in vis_set) for k in saved_order}

        # 优先使用活动标签页的信号集；若为空再回退顶层 selected，最后回退 saved_order
        target_sel: dict = {}
        if active_tab is not None and active_tab.selected_keys:
            target_sel = view_tabs.selection_dict_from_keys(active_tab.selected_keys)
        if not target_sel and isinstance(pending.get("selected"), dict) and pending.get("selected"):
            target_sel = dict(pending["selected"])
        if not target_sel and saved_order:
            target_sel = view_tabs.selection_dict_from_keys(saved_order)
        return target_sel, saved_order, saved_pre_vis, effective_ps

    def _apply_pending_restore(self, pending: dict, *, from_scan: bool = False) -> None:
        """在 DBC 或 BLF/MDF 解析完成后统一执行工作区/预设勾选与视图配置恢复。"""
        target_sel, saved_order, saved_pre_vis, effective_ps = (
            self._resolve_pending_restore_selection(pending)
        )
        if saved_order:
            self._selected_order = list(saved_order)
        if saved_pre_vis:
            self._pre_load_visible = dict(saved_pre_vis)
        restored, missed = self._restore_selection(target_sel)
        restored += self._restore_external_key_checks(saved_order)
        if effective_ps and hasattr(self, "preview_workspace"):
            self.preview_workspace.apply_plot_settings(effective_ps)
        # 纯外部数据工程：恢复勾选的外部信号要重新增量载入空会话（默认不再全选）。
        try:
            if hasattr(self, "preview_workspace") and self.preview_workspace.has_data():
                self._sync_external_session_signals()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 恢复外部信号到预览会话失败：%s", exc)
        self.refresh_export_formula_panel()
        # 若 DBC 先完成而 BLF/MDF 扫描仍在进行且有未匹配信号（如 MDF ch9999），挂起待扫描结束二次补全
        if not from_scan and missed > 0 and (self._is_blf_scanning() or (self.entries and not self._blf_scan_channels)):
            self._pending_scan_restore = {
                "selected": target_sel,
                "order": list(saved_order),
                "pre_vis": dict(saved_pre_vis),
                "preview": effective_ps,
            }
        else:
            self._pending_scan_restore = None
        if pending.get("is_workspace_restore"):
            self._notify(
                f"已恢复上次工作区：文件 {len(self.entries)} 个 · DBC {len(self.dbc_by_channel)} 个 · 已选 {restored} 个信号",
                level="info", toast=True)
        else:
            message = (f"配置「{pending.get('name', '')}」已加载："
                       f"DBC {len(self.dbc_by_channel)} 个"
                       f"（缺失 {len(self.missing_dbc_channels)} 个）、恢复信号 {restored} 个")
            if missed:
                message += f"（{missed} 个未匹配）"
            if pending.get("skipped"):
                message += f"；已跳过 {pending['skipped']} 个无法解析的配置"
            if pending.get("warnings"):
                message += f"；参数已修正：{'；'.join(pending['warnings'])}"
            self._notify(message, level="success", toast=True)

    # ------------------------------------------------------------- 扫描 ----
    def _spawn(self, worker: Worker, on_progress, on_ok, on_failed, on_done) -> None:
        """统一接线：进度/成功/失败/线程结束四个信号全部转回主线程。"""
        worker.progress.connect(on_progress)
        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_failed)
        worker.finished.connect(on_done)
        worker.start()

    def _mark_dbc_nodes_status(self, status: str, channels: set[int] | None = None) -> None:
        """更新树中 DBC 节点的当前状态文案（支持限定指定通道集合）。"""
        pal = theme_tokens.current()
        prev = self._checks_guard
        self._checks_guard = True
        try:
            for row in range(self.signal_model.rowCount()):
                ch_item = self.signal_model.item(row)
                if ch_item is None:
                    continue
                ch_num = int(ch_item.data(CH_ROLE) or 0)
                if channels is not None and ch_num not in channels:
                    continue
                for idx in range(ch_item.rowCount()):
                    sub = ch_item.child(idx)
                    if sub is None or sub.data(NODE_ROLE) != NODE_DBC:
                        continue
                    dbc_path = str(sub.data(DBC_PATH_ROLE) or "")
                    fname = os.path.basename(dbc_path) if dbc_path else sub.text().split("   ")[0]
                    sub.setText(f"{fname}   {status}")
                    if status == DBC_STATUS_PARSING:
                        sub.setForeground(QColor(pal.accent))
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.accent))
                    elif status == DBC_STATUS_FAIL:
                        sub.setForeground(QColor(pal.error))
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.error))
                    else:
                        sub.setData(None, Qt.ItemDataRole.ForegroundRole)
                        sub.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.accent))
        finally:
            self._checks_guard = prev
        self.signal_view.viewport().update()

    def _sync_parse_toggle_buttons(self) -> None:
        """同步 BLF 与 DBC 两栏顶部的 ▶（开始解析）/ ■（红色停止解析）图标按钮状态。"""
        pal = theme_tokens.current()
        locked = self._is_export_or_preview_busy()
        blf_running = self._is_blf_scanning()
        dbc_running = self._is_dbc_parsing()
        stop_color = "#EF4444"

        for btn in (getattr(self, "btn_blf_parse_toggle", None),
                    getattr(self, "btn_queue_parse_toggle", None)):
            if btn is None:
                continue
            btn.setProperty("parsing", blf_running)
            if blf_running:
                btn.setIcon(ui_icons.icon("stop", size=11, color=stop_color))
                btn.setToolTip("停止解析 BLF 文件")
                btn.setEnabled(True)
            else:
                btn.setIcon(ui_icons.icon("play", size=12, color=pal.accent))
                btn.setToolTip("开始解析 BLF 文件（手动触发，可与 DBC 并行）")
                btn.setEnabled(KERNEL_READY and bool(self.entries) and not locked)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        has_dbc = bool(self.dbc_by_channel or self._collect_dbc_by_channel())
        for btn in (getattr(self, "preview_btn_rescan", None),
                    getattr(self, "btn_convert_dbc_parse", None)):
            if btn is None:
                continue
            btn.setProperty("parsing", dbc_running)
            if dbc_running:
                btn.setIcon(ui_icons.icon("stop", size=11, color=stop_color))
                btn.setToolTip("停止解析 DBC")
                btn.setEnabled(True)
            else:
                btn.setIcon(ui_icons.icon("play", size=12, color=pal.accent))
                btn.setToolTip("开始解析全部 DBC 信号（右键单个 DBC 可单独解析）")
                btn.setEnabled(KERNEL_READY and has_dbc and not locked)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _rebuild_channel_summary(self) -> None:
        """把独立的 BLF 观测结果与 DBC 解析结果合并为统一的 ``self.channel_summary``。"""
        merged: dict[str, dict] = {}
        all_channels = sorted(set(self._blf_scan_channels.keys()) | set(self._dbc_parse_channels.keys()))
        for ch in all_channels:
            blf_ch = self._blf_scan_channels.get(ch) or {}
            dbc_ch = self._dbc_parse_channels.get(ch) or {}
            if blf_ch.get("source_type") == "mdf" or ch == MDF_VIRTUAL_CHANNEL:
                msgs = list(blf_ch.get("messages") or [])
                if msgs:
                    merged[str(ch)] = {
                        "dbc": None,
                        "dbc_error": None,
                        "dbc_note": blf_ch.get("dbc_note"),
                        "source_type": "mdf",
                        "start_time": blf_ch.get("start_time"),
                        "start_time_source": blf_ch.get("start_time_source"),
                        "messages": msgs,
                    }
                continue
            blf_msgs_by_id: dict[int, dict] = {
                int(m.get("id", 0)): dict(m)
                for m in (blf_ch.get("messages") or [])
            }
            dbc_msgs_by_id: dict[int, dict] = {
                int(m.get("id", 0)): dict(m)
                for m in (dbc_ch.get("messages") or [])
            }
            dbc_error = dbc_ch.get("dbc_error")
            dbc_path = dbc_ch.get("dbc") or self.dbc_by_channel.get(ch)
            dbc_note = dbc_ch.get("dbc_note")

            messages_out: list[dict] = []
            if not dbc_error:
                # 合并所有 DBC 报文（附带 BLF 真实帧数/周期）以及仅在 BLF 中出现的未定义报文。
                all_ids = sorted(set(dbc_msgs_by_id.keys()) | set(blf_msgs_by_id.keys()))
                for mid in all_ids:
                    dm = dbc_msgs_by_id.get(mid)
                    bm = blf_msgs_by_id.get(mid)
                    if dm is not None and bm is not None:
                        item = dict(dm)
                        item["frame_count"] = int(bm.get("frame_count", 0) or 0)
                        item["cycle_ms"] = bm.get("cycle_ms")
                        item["is_fd"] = bool(bm.get("is_fd", item.get("is_fd", False)))
                        messages_out.append(item)
                    elif dm is not None:
                        messages_out.append(dict(dm, frame_count=0))
                    elif bm is not None:
                        messages_out.append(dict(bm))
            merged[str(ch)] = {
                "dbc": dbc_ch.get("dbc") if ch in self._dbc_parse_channels else None,
                "dbc_error": dbc_error,
                "dbc_note": dbc_note,
                "messages": messages_out,
            }
        self.channel_summary = merged

    def _toggle_parse_blf(self) -> None:
        if self._is_blf_scanning():
            self.stop_parse_blf()
        else:
            self.start_parse_blf()

    def _toggle_parse_dbc(self) -> None:
        if self._is_dbc_parsing():
            self.stop_parse_dbc()
        else:
            self.start_parse_dbc()

    def start_parse_blf(self) -> None:
        """手动开始解析 BLF 文件（独立线程，绝不阻塞 DBC 解析或操作）。"""
        if not KERNEL_READY:
            self._notify(KERNEL_MISSING_TEXT, level="warning")
            return
        if not self.entries:
            self._notify("请先添加至少一个 BLF 文件")
            return
        if self._is_export_or_preview_busy():
            self._notify("当前正在转换或预览，请稍候")
            return
        if self._is_blf_scanning():
            return
        self._mark_all(STATUS_PARSING)
        self._begin_determinate("正在解析 BLF…")
        if hasattr(self, "lbl_blf_side_badge"):
            self.lbl_blf_side_badge.setText("0%")
        self._notify(f"开始并行扫描 {len(self.entries)} 个 BLF 文件…")
        # 仅扫描 BLF（不传 DBC），与独立 DBC 解析线程完全解耦、真正并行。
        self.scan_worker = Worker("scan", blf_paths=[e.path for e in self.entries],
                                  dbc_map={}, parent=self)
        self._spawn(self.scan_worker, self._on_scan_progress, self._on_scan_ok,
                    self._on_scan_failed, self._on_scan_thread_done)
        self._refresh_action_state()

    def stop_parse_blf(self, *, silent: bool = False) -> None:
        """立即请求停止正在运行的 BLF 解析任务。"""
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.cancel()
            if not silent:
                self._notify("正在停止 BLF 解析…")
        self._refresh_action_state()

    def start_parse_dbc(self, channels: list[int] | None = None) -> None:
        """手动解析全部或指定通道的 DBC（独立 off-GIL 线程，与 BLF 扫描真正并行）。"""
        if not KERNEL_READY:
            self._notify(KERNEL_MISSING_TEXT, level="warning")
            return
        if self._is_export_or_preview_busy():
            self._notify("当前正在转换或预览，请稍候")
            return
        merged_dbc = dict(self.dbc_by_channel)
        merged_dbc.update(self._collect_dbc_by_channel())
        if channels is not None:
            target_set = {int(c) for c in channels}
            target_dbc = {ch: path for ch, path in merged_dbc.items() if ch in target_set}
            if not target_dbc:
                self._notify("该通道尚未绑定 DBC 文件")
                return
            self._dbc_parse_target_channels = sorted(target_dbc.keys())
        else:
            if not merged_dbc:
                self._notify("请先添加至少一个 DBC 文件")
                return
            target_dbc = merged_dbc
            self._dbc_parse_target_channels = None
        if self._is_dbc_parsing():
            self._notify("正在解析 DBC，请稍候或点击 ■ 停止")
            return
        self._check_snapshot = self._capture_checks()
        self._mark_dbc_nodes_status(
            DBC_STATUS_PARSING,
            set(target_dbc.keys()) if channels is not None else None,
        )
        label = (f"正在解析 Ch{self._dbc_parse_target_channels[0]} 的 DBC…"
                 if self._dbc_parse_target_channels and len(self._dbc_parse_target_channels) == 1
                 else f"正在解析 {len(target_dbc)} 个 DBC 文件…")
        self._notify(label)
        self.dbc_worker = Worker("parse_dbc", dbc_map=target_dbc, parent=self)
        self._spawn(self.dbc_worker, lambda _p: None, self._on_dbc_parse_ok,
                    self._on_dbc_parse_failed, self._on_dbc_thread_done)
        self._refresh_action_state()

    def stop_parse_dbc(self) -> None:
        """停止正在进行的 DBC 解析。"""
        if self.dbc_worker is not None and self.dbc_worker.isRunning():
            self.dbc_worker.cancel()
            self._notify("正在停止 DBC 解析…")
        self._refresh_action_state()

    def start_parse_signals(self) -> None:
        """同时触发 BLF 与 DBC 并行解析（兼容 F5 快捷键 / 配置加载 / 旧接口）。"""
        if not KERNEL_READY:
            self._notify(KERNEL_MISSING_TEXT, level="warning")
            return
        merged_dbc = dict(self.dbc_by_channel)
        merged_dbc.update(self._collect_dbc_by_channel())
        if not self.entries and not merged_dbc:
            self._notify("请先添加 BLF 或绑定 DBC")
            return
        if merged_dbc and not self._is_dbc_parsing():
            self.start_parse_dbc()
        if self.entries and not self._is_blf_scanning():
            self.start_parse_blf()

    def _on_dbc_parse_ok(self, report: dict) -> None:
        channels_in = report.get("channels") or {}
        if self._dbc_parse_target_channels is None:
            # 全量解析：仅保留当前仍绑定的通道结果
            self._dbc_parse_channels.clear()
        for ch_key, info in channels_in.items():
            if str(ch_key).isdigit():
                self._dbc_parse_channels[int(ch_key)] = dict(info)
        self._rebuild_channel_summary()
        self._populate_signal_tree()
        self._check_snapshot = None
        pending, self._pending_restore = self._pending_restore, None
        if pending is not None:
            self._apply_pending_restore(pending, from_scan=False)
        else:
            count_ch = len(channels_in)
            err_ch = sum(1 for v in channels_in.values() if v.get("dbc_error"))
            if err_ch:
                self._notify(f"DBC 解析完成：{count_ch - err_ch}/{count_ch} 个成功，{err_ch} 个失败",
                             level="warning", toast=True)
            else:
                self._notify(f"DBC 解析完成（{count_ch} 个通道），可勾选信号并点击「开始预览」")
        self._sync_preview_start_state()

    def _on_dbc_parse_failed(self, message: str) -> None:
        self._check_snapshot = None
        target = set(self._dbc_parse_target_channels) if self._dbc_parse_target_channels else None
        cancelled = getattr(self.dbc_worker, "error_code", None) == "CANCELLED"
        if cancelled:
            self._mark_dbc_nodes_status(DBC_STATUS_PENDING, target)
            self._notify("已停止 DBC 解析")
            return
        self._mark_dbc_nodes_status(DBC_STATUS_FAIL, target)
        self._notify(f"DBC 解析失败：{message}", level="error", toast=True)

    def _on_dbc_thread_done(self) -> None:
        worker = self.dbc_worker
        self.dbc_worker = None
        self._dbc_parse_target_channels = None
        if worker is not None:
            worker.deleteLater()
        self._refresh_action_state()

    def _on_scan_progress(self, payload: dict) -> None:
        """BLF 扫描进度：优先按字节级 bytes_done/bytes_total 驱动平滑进度条。"""
        done, total = int(payload.get("done", 0) or 0), int(payload.get("total", 0) or 0)
        frames = int(payload.get("frames_done", 0) or 0)
        bytes_done = int(payload.get("bytes_done", 0) or 0)
        bytes_total = int(payload.get("bytes_total", 0) or 0)
        file_path = payload.get("file")
        pv = self._pv
        if total > 0 or bytes_total > 0:
            pv["active"] = True
            pv["busy"] = False
            pv["done"], pv["total"], pv["frames"] = done, total, frames
            if file_path:
                pv["file"] = str(file_path)
            if bytes_total > 0:
                value = int(round(100.0 * bytes_done / bytes_total))
                if done >= total and total > 0:
                    value = 100
                meta_txt = (f"{human_size(bytes_done)} / {human_size(bytes_total)} · "
                            f"文件 {done}/{total} · {frames:,} 帧")
            else:
                value = 100 if (total > 0 and done >= total) else int(100 * done / max(1, total))
                meta_txt = f"文件 {done}/{total} · 本文件已扫 {frames:,} 帧"
            value = max(self.progress_bar.value(), max(0, min(100, value)))
            pv["value"] = value
            pv["label_override"] = (f"BLF 扫描中 · {os.path.basename(str(file_path))}"
                                    if file_path else "BLF 扫描中")
            pv["meta_override"] = meta_txt
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(value)
            self._render_progress()
            if hasattr(self, "lbl_blf_side_badge"):
                self.lbl_blf_side_badge.setText(f"{value}%")
                self.lbl_blf_side_badge.setToolTip(f"BLF 扫描进度 {value}%（{meta_txt}）")
        if file_path:
            self._set_file_status(str(file_path), STATUS_PARSING)

    def _on_scan_ok(self, report: dict) -> None:
        for info in report.get("files") or []:
            path = str(info.get("path", ""))
            entry = self.entry_by_path.get(path) or next(
                (e for e in self.entries if e.name == os.path.basename(path)), None)
            if entry is None:
                continue
            if info.get("ok"):
                entry.apply_status(STATUS_DONE)
            else:
                entry.apply_status(STATUS_FAILED, str(info.get("error") or "扫描失败"))
        self._blf_scan_channels.clear()
        for ch_key, ch_info in (report.get("channels") or {}).items():
            if str(ch_key).isdigit():
                self._blf_scan_channels[int(ch_key)] = dict(ch_info)
        if isinstance(report.get("time_bounds"), dict):
            self._scan_time_bounds = dict(report["time_bounds"])
        self._refresh_slice_timeline_bounds()
        self._check_snapshot = self._capture_checks()
        self._rebuild_channel_summary()
        self._populate_signal_tree()
        self._check_snapshot = None
        # 纯 MDF / 无 DBC 恢复场景，或 DBC 先完成时未匹配的扫描通道：在此补全恢复勾选
        if self._pending_restore is not None and not self.dbc_by_channel and not self._is_dbc_parsing():
            pending, self._pending_restore = self._pending_restore, None
            self._apply_pending_restore(pending, from_scan=True)
        elif self._pending_scan_restore is not None:
            scan_restore, self._pending_scan_restore = self._pending_scan_restore, None
            if scan_restore.get("order"):
                self._selected_order = list(scan_restore["order"])
            if scan_restore.get("pre_vis"):
                self._pre_load_visible = dict(scan_restore["pre_vis"])
            self._restore_selection(scan_restore.get("selected") or {})
            if scan_restore.get("preview") and hasattr(self, "preview_workspace"):
                self.preview_workspace.apply_plot_settings(scan_restore["preview"])
        # Step 13 A4：解析终态必须明确停在 100%，不能被 `_on_scan_thread_done` 复位。
        self._progress_timer.stop()
        pv = self._pv
        pv["active"] = True
        pv["finished"] = True
        pv["busy"] = False
        pv["value"] = 100
        pv["label_override"] = None
        pv["meta_override"] = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.lbl_progress_status.setText("BLF 解析完成")
        self.lbl_progress_status.setToolTip("BLF 解析完成")
        self.lbl_progress_meta.setText("100%")
        self._set_progress_state("done")
        if hasattr(self, "lbl_blf_side_badge"):
            self.lbl_blf_side_badge.setText(str(len(self.entries)))
        if self.entries:
            ok_count = sum(1 for e in self.entries if e.status == STATUS_DONE)
            self._notify(f"BLF 解析完成：{ok_count}/{len(self.entries)} 个文件可用")
        self._sync_preview_start_state()

    def _on_scan_failed(self, message: str) -> None:
        cancelled = getattr(self.scan_worker, "error_code", None) == "CANCELLED"
        if hasattr(self, "lbl_blf_side_badge"):
            self.lbl_blf_side_badge.setText(str(len(self.entries)))
        if cancelled:
            self._mark_all(STATUS_PENDING)
            self._progress_idle()
            self._notify("已停止 BLF 解析")
            return
        self._mark_all(STATUS_FAILED, message)
        self._progress_idle()
        self._notify(f"BLF 解析失败：{message}", level="error", toast=True)

    def _on_scan_thread_done(self) -> None:
        worker = self.scan_worker
        self.scan_worker = None
        if worker is not None:
            worker.deleteLater()
        if hasattr(self, "lbl_blf_side_badge"):
            self.lbl_blf_side_badge.setText(str(len(self.entries)))
        if self.convert_worker is None or not self.convert_worker.isRunning():
            if not self._pv.get("finished"):
                self._progress_idle()
        self._refresh_action_state()

    # ------------------------------------------------- 信号树构建/勾选 ----
    @staticmethod
    def _signal_item_key(item: QStandardItem | None) -> str | None:
        if item is None or item.data(NODE_ROLE) != NODE_SIGNAL:
            return None
        stored = item.data(KEY_ROLE)
        if stored:
            return str(stored)  # 外部台架数据信号：ext/<source_id>/<slug>
        ch = item.data(CH_ROLE)
        msg = item.data(MSG_ROLE)
        sig = item.data(SIG_ROLE)
        if ch is None or not msg or not sig:
            return None
        return f"ch{int(ch)}/{msg}/{sig}"

    def _make_node(self, text: str, node_type: str, match_text: str, tooltip: str = "",
                   *, tristate: bool = False, checkable: bool = True,
                   channel: int | None = None, message: str | None = None,
                   signal: str | None = None, dbc_path: str | None = None) -> QStandardItem:
        """统一构造树节点；``checkable=False`` 用于只作展示的 DBC 节点。"""
        item = QStandardItem(text)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if checkable:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
            if tristate:
                flags |= Qt.ItemFlag.ItemIsAutoTristate
        item.setFlags(flags)
        if checkable:
            item.setCheckState(Qt.CheckState.Checked)
        item.setData(node_type, NODE_ROLE)
        item.setData(match_text, TEXT_ROLE)
        if channel is not None:
            item.setData(int(channel), CH_ROLE)
        if message is not None:
            item.setData(message, MSG_ROLE)
        if signal is not None:
            item.setData(signal, SIG_ROLE)
        if dbc_path is not None:
            item.setData(dbc_path, DBC_PATH_ROLE)
        if tooltip:
            item.setToolTip(tooltip)
        return item

    def _capture_checks(self) -> dict[str, set]:
        """记录解析前的勾选：``(通道, 报文, 信号)`` 集合 + 已知节点集合。"""
        checked_signals: set = set()
        checked_messages: set = set()
        known_signals: set = set()
        known_messages: set = set()
        checked_keys: set = set()
        known_keys: set = set()
        for row in range(self.signal_model.rowCount()):
            channel_item = self.signal_model.item(row)
            channel = int(channel_item.data(CH_ROLE) or 0)
            for msg_item in self._iter_messages(channel_item):
                name = str(msg_item.data(MSG_ROLE) or "")
                mkey = (channel, name)
                known_messages.add(mkey)
                if msg_item.rowCount() == 0:
                    if msg_item.checkState() == Qt.CheckState.Checked:
                        checked_messages.add(mkey)
                    continue
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    skey = (channel, name, str(sig_item.data(SIG_ROLE) or ""))
                    known_signals.add(skey)
                    if sig_item.checkState() == Qt.CheckState.Checked:
                        checked_signals.add(skey)
                    full_key = self._signal_item_key(sig_item)
                    if full_key:
                        known_keys.add(full_key)
                        if sig_item.checkState() == Qt.CheckState.Checked:
                            checked_keys.add(full_key)
        return {"checked_signals": checked_signals, "checked_messages": checked_messages,
                "known_signals": known_signals, "known_messages": known_messages,
                "checked_keys": checked_keys, "known_keys": known_keys}

    def _build_message_item(self, channel: int, msg: dict, snapshot: dict) -> QStandardItem:
        """构造一个报文节点及其信号子节点（填充转换元数据列与预览色点角色）。"""
        name = str(msg.get("name", "?"))
        cycle = msg.get("cycle_ms")
        frame_count = int(msg.get("frame_count", 0) or 0)
        id_hex = str(msg.get("id_hex", "") or "")
        tips = [f"报文：{name}", f"ID：{id_hex}", f"帧数：{frame_count:,}"]
        if cycle:
            tips.append(f"周期：约 {float(cycle):.1f} ms")
        if msg.get("is_fd"):
            tips.append("CAN FD")
        msg_id = msg.get("id")
        msg_match = f"{name} {id_hex} {msg_id if msg_id is not None else ''}".strip()
        msg_item = self._make_node(
            name, NODE_MESSAGE, msg_match, "\n".join(tips),
            tristate=True, channel=channel, message=name)
        msg_item.setData(frame_count, MSG_FRAMES_ROLE)
        if id_hex and cycle:
            meta_str = f"{id_hex} · {float(cycle):.1f} ms"
        elif id_hex:
            meta_str = id_hex
        elif cycle:
            meta_str = f"{float(cycle):.1f} ms"
        else:
            meta_str = ""
        msg_item.setData(meta_str or None, RIGHT_META_ROLE)
        msg_item.setData(f"{frame_count:,}", RIGHT_FRAMES_ROLE)

        mkey = (channel, name)
        known_messages = snapshot.get("known_messages") or set()
        known_signals = snapshot.get("known_signals") or set()
        checked_signals = snapshot.get("checked_signals") or set()
        checked_messages = snapshot.get("checked_messages") or set()
        for sig in msg.get("signals") or []:
            sig_name = str(sig.get("name", "?"))
            unit = (sig.get("unit") or "").strip()
            enum_values = sig.get("enum_values") if isinstance(sig.get("enum_values"), dict) else None
            sig_label = f"{sig_name}  [{unit}]" if unit else sig_name
            enum_search = " ".join(str(v) for v in enum_values.values()) if enum_values else ""
            sig_match = f"{sig_name} {unit} {enum_search}".strip()
            tip_lines = [
                f"信号：{sig_name}",
                f"位长：{sig.get('bit_len', '?')} bit",
                f"字节序：{sig.get('byte_order', '?')}",
                f"符号：{'有符号' if sig.get('is_signed') else '无符号'}",
                f"factor：{sig.get('factor', 1)}  offset：{sig.get('offset', 0)}",
            ]
            if enum_values:
                sorted_ev = sorted(enum_values.items(), key=lambda kv: int(kv[0]) if str(kv[0]).lstrip("-").isdigit() else 0)
                preview_ev = [f"  {k}: {v}" for k, v in sorted_ev[:12]]
                if len(sorted_ev) > 12:
                    preview_ev.append(f"  … 共 {len(sorted_ev)} 项状态定义")
                tip_lines.append("枚举状态 (VAL_)：\n" + "\n".join(preview_ev))
            sig_item = self._make_node(
                sig_label, NODE_SIGNAL, sig_match,
                "\n".join(tip_lines),
                channel=channel, message=name, signal=sig_name)
            sig_item.setData(None, PLOT_COLOR_ROLE)
            sig_item.setData(None, PLOT_VIS_ROLE)
            skey = (channel, name, sig_name)
            checked = skey in checked_signals or skey not in known_signals
            if mkey not in known_messages:
                checked = True  # 新报文默认全选
            sig_item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            msg_item.appendRow(sig_item)
        if msg_item.rowCount() == 0:
            state = Qt.CheckState.Checked
            if mkey in known_messages and mkey not in checked_messages:
                state = Qt.CheckState.Unchecked
            msg_item.setCheckState(state)
        return msg_item

    def _populate_signal_tree(self) -> None:
        """按 ``scan`` 返回的 ``channels`` 构建四级树：通道 → DBC → 报文 → 信号。

        DBC 解析失败只在通道 / DBC 节点上红字 + tooltip 展示，绝不弹窗。
        """
        snapshot = (
            self._check_snapshot
            if self._check_snapshot is not None
            else (self._capture_checks() if self.signal_model.rowCount() > 0 else {})
        )
        previous = self._checks_guard
        self._checks_guard = True
        self.signal_view.setUpdatesEnabled(False)
        try:
            self.signal_model.removeRows(0, self.signal_model.rowCount())
            channels = dict(self.channel_summary)
            keys = {int(k) for k in channels if str(k).isdigit()}
            keys |= {int(k) for k in self.dbc_by_channel}
            keys |= set(self.channel_slots)
            self.channel_slots |= {k for k in keys if k != MDF_VIRTUAL_CHANNEL}
            for channel in sorted(keys):
                ch_info = channels.get(str(channel))
                observed = ch_info is not None
                if ch_info is None:
                    ch_info = channels.get(channel)
                    observed = ch_info is not None
                ch_info = ch_info or {}
                is_mdf = (channel == MDF_VIRTUAL_CHANNEL or ch_info.get("source_type") == "mdf")
                if is_mdf:
                    if not (ch_info.get("messages") or []):
                        continue
                    start_t = ch_info.get("start_time") or ""
                    start_src = ch_info.get("start_time_source") or ""
                    tip_lines = ["INCA / MDF (.dat / .mdf / .mf4) 测量数据（无需 DBC）"]
                    if start_t:
                        tip_lines.append(f"启动时间：{start_t}")
                    if start_src:
                        tip_lines.append(f"时间来源：{start_src}")
                    mdf_exts = {
                        Path(e.path).suffix.lower()
                        for e in self.entries
                        if Path(e.path).suffix.lower() in (".dat", ".mdf", ".mf4")
                    }
                    mdf_tag = ".mf4" if mdf_exts == {".mf4"} else ".dat"
                    title = (
                        f"INCA / MDF ({mdf_tag})  ·  {start_t[:19]}"
                        if start_t
                        else f"INCA / MDF ({mdf_tag})"
                    )
                    pal = theme_tokens.current()
                    ch_item = self._make_node(
                        title, NODE_CHANNEL, f"INCA MDF DAT Ch{channel}",
                        "\n".join(tip_lines), tristate=True, channel=channel,
                    )
                    ch_font = QFont()
                    ch_font.setWeight(QFont.Weight.DemiBold)
                    ch_item.setFont(ch_font)
                    ch_item.setForeground(QColor(pal.accent))
                    for msg in ch_info.get("messages") or []:
                        if isinstance(msg, dict):
                            ch_item.appendRow(self._build_message_item(channel, msg, snapshot))
                    self.signal_model.appendRow(ch_item)
                    continue
                dbc_error = ch_info.get("dbc_error")
                dbc_path = ch_info.get("dbc") or self.dbc_by_channel.get(channel)
                is_missing = channel in self.missing_dbc_channels
                if dbc_error:
                    suffix = "（DBC 解析失败）"
                elif is_missing:
                    suffix = DBC_MISSING_SUFFIX
                elif not dbc_path and observed:
                    suffix = "（未绑定 DBC）"
                elif not dbc_path:
                    suffix = "（无帧观测）"
                else:
                    suffix = ""
                if dbc_error:
                    tip = str(dbc_error)
                elif is_missing:
                    tip = f"Ch{channel}\nDBC 文件不存在：{dbc_path or '（未记录路径）'}"
                elif dbc_path:
                    tip = f"Ch{channel}\nDBC：{dbc_path}"
                elif observed:
                    tip = f"Ch{channel}\n未绑定 DBC"
                else:
                    tip = (f"Ch{channel}\n该通道在当前 BLF 中没有帧，或尚未添加 BLF；\n"
                           "右键添加 DBC 后将自动扫描信号（也可按 F5 手动刷新）")
                pal = theme_tokens.current()
                ch_item = self._make_node(f"通道 Ch{channel}{suffix}", NODE_CHANNEL,
                                          f"Ch{channel}", tip, tristate=True, channel=channel)
                ch_font = QFont()
                ch_font.setWeight(QFont.Weight.DemiBold)
                ch_item.setFont(ch_font)
                if dbc_error or is_missing:
                    ch_item.setForeground(QColor(pal.error))
                elif not dbc_path and not observed:
                    ch_item.setForeground(QColor(pal.text_muted))
                if dbc_path:
                    parsed = bool(ch_info.get("dbc"))
                    dbc_note = ch_info.get("dbc_note")
                    status = (DBC_STATUS_FAIL if (dbc_error or is_missing) else
                              DBC_STATUS_OK if parsed else DBC_STATUS_PENDING)
                    node_tip = (str(dbc_error) if dbc_error else
                                f"{dbc_path}\nDBC 文件不存在" if is_missing
                                else f"{dbc_path}\n{status}")
                    node_status = status
                    if not (dbc_error or is_missing) and parsed and dbc_note:
                        node_status = f"{status}（已规范化）"
                        node_tip = f"{dbc_path}\n{status}\n规范化说明：{dbc_note}"
                    node = self._make_node(
                        f"{os.path.basename(str(dbc_path))}   {node_status}", NODE_DBC,
                        os.path.basename(str(dbc_path)), node_tip,
                        checkable=False, channel=channel, dbc_path=str(dbc_path))
                    if dbc_error or is_missing:
                        node.setForeground(QColor(pal.error))
                        node.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.error))
                    elif parsed:
                        node.setForeground(QColor(pal.success))
                        node.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.success))
                    else:
                        node.setIcon(ui_icons.icon("file-dbc", size=14, color=pal.accent))
                    ch_item.appendRow(node)
                    container = node
                else:
                    container = ch_item
                for msg in ch_info.get("messages") or []:
                    if isinstance(msg, dict):
                        container.appendRow(self._build_message_item(channel, msg, snapshot))
                self.signal_model.appendRow(ch_item)
            ext_group = external_signal_tree.build_external_group(
                self._make_node,
                self.external_sources.list_sources() if hasattr(self, "external_sources") else [],
                snapshot,
                lang=i18n.current_language(),
            )
            if ext_group is not None:
                self.signal_model.appendRow(ext_group)
            self._tree_plot_styled_keys.clear()
            for row in range(self.signal_model.rowCount()):
                ch_item = self.signal_model.item(row)
                for msg_item in self._iter_messages(ch_item):
                    self._recalc_parent(msg_item)
                self._recalc_parent(ch_item)
            self._rebuild_sig_item_index()
        finally:
            self._checks_guard = previous
            self.signal_view.setUpdatesEnabled(True)
        if hasattr(self, "preview_workspace") and self.preview_workspace.has_data():
            self._sync_plot_state_to_tree(
                self.preview_workspace.visible_keys(),
                self.preview_workspace.colors_by_key(),
            )
        self._refresh_dbc_label()
        self._refresh_dbc_filter_view()
        self._sync_selected_panel()
        self._refresh_frequent_suggestions()
        self._update_dbc_expand_button()
        self._update_external_expand_button()

    def _on_search_changed(self, text: str) -> None:
        if not self._filter_sync_guard and hasattr(self, "preview_search_edit"):
            self._filter_sync_guard = True
            try:
                if self.preview_search_edit.text() != text:
                    self.preview_search_edit.setText(text)
            finally:
                self._filter_sync_guard = False
        self._search_timer.start()

    def _on_preview_search_changed(self, text: str) -> None:
        if not self._filter_sync_guard:
            self._filter_sync_guard = True
            try:
                if self.search_edit.text() != text:
                    self.search_edit.setText(text)
            finally:
                self._filter_sync_guard = False
        self._search_timer.start()

    def _apply_search_filter(self) -> None:
        self.signal_proxy.set_keyword(self.search_edit.text())
        self._refresh_dbc_filter_view()

    def _backfill_observed_frames_from_stats(self, stats_items: list[dict] | None) -> bool:
        """把预览会话已实际观测到样本的报文计数回写到信号树，避免未手动扫描 BLF 时「有数据」筛选为空。"""
        if not stats_items:
            return False
        counts_by_msg: dict[tuple[int, str], int] = {}
        for item in stats_items:
            if not isinstance(item, dict):
                continue
            cnt = int(item.get("count") or 0)
            if cnt <= 0:
                t_arr = item.get("t")
                if isinstance(t_arr, (list, tuple)):
                    cnt = len(t_arr)
            if cnt <= 0:
                continue
            ch = item.get("channel")
            msg = str(item.get("message") or "").strip()
            if (ch is None or not msg) and item.get("key"):
                parts = str(item.get("key") or "").split("/", 2)
                if len(parts) == 3 and parts[0].startswith("ch") and parts[0][2:].isdigit():
                    ch = int(parts[0][2:])
                    msg = parts[1]
            if ch is None or not msg:
                continue
            mkey = (int(ch), msg)
            if cnt > counts_by_msg.get(mkey, 0):
                counts_by_msg[mkey] = cnt
        if not counts_by_msg:
            return False
        updated = False
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item is None:
                continue
            ch_val = ch_item.data(CH_ROLE)
            if ch_val is None:
                continue
            ch_int = int(ch_val)
            for msg_item in self._iter_messages(ch_item):
                mname = str(msg_item.data(MSG_ROLE) or "")
                obs = counts_by_msg.get((ch_int, mname), 0)
                if obs > 0 and int(msg_item.data(MSG_FRAMES_ROLE) or 0) <= 0:
                    msg_item.setData(obs, MSG_FRAMES_ROLE)
                    msg_item.setData(f"{obs:,}", RIGHT_FRAMES_ROLE)
                    updated = True
        for (ch_int, mname), obs in counts_by_msg.items():
            ch_info = self.channel_summary.get(str(ch_int))
            if isinstance(ch_info, dict):
                for m in ch_info.get("messages") or []:
                    if isinstance(m, dict) and str(m.get("name") or "") == mname:
                        if int(m.get("frame_count") or 0) <= 0:
                            m["frame_count"] = obs
        if updated and self.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA:
            self.signal_proxy._refilter()  # noqa: SLF001
        return updated

    def _backfill_observed_frames_from_preview(self) -> bool:
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return False
        stats_map = getattr(ws.canvas, "_stats", None) or {}
        if stats_map:
            return self._backfill_observed_frames_from_stats(list(stats_map.values()))
        session = getattr(ws.canvas, "_session", None)
        if session is not None and hasattr(session, "stats"):
            keys = [k for k in ws.canvas.keys() if not str(k).startswith("calc/")]
            if keys:
                try:
                    stats_rows = session.stats(keys) or []
                except Exception:  # noqa: BLE001
                    stats_rows = []
                if stats_rows:
                    ws.canvas.set_stats(stats_rows)
                    return self._backfill_observed_frames_from_stats(stats_rows)
        static_data = getattr(ws.canvas, "_static_data", None)
        if isinstance(static_data, dict):
            return self._backfill_observed_frames_from_stats(list(static_data.get("series") or []))
        return False

    def _refresh_dbc_filter_view(self) -> None:
        if self.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA:
            self._backfill_observed_frames_from_preview()
        if self.signal_proxy.has_active_filter():
            self.signal_view.expandAll()
        else:
            self.signal_view.collapseAll()
            self.signal_view.expandToDepth(0)
            for channel in sorted(self._collect_dbc_by_channel()):
                self._reveal_dbc_node(channel)
        self._update_dbc_expand_button()
        self._sync_select_all_checkbox()
        if (
            self.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA
            and self.signal_proxy.rowCount() == 0
            and self.entries
            and not self._blf_scan_channels
            and not self._is_blf_scanning()
        ):
            self._notify("尚未扫描 BLF 帧统计，可点击 BLF 栏 ▶ 扫描全部有数据信号，或先点击「开始预览」")

    # ---------------------------------------- 预览模式 Option A 树-画布联动 --
    def _source_item_from_view_index(self, index: QModelIndex) -> QStandardItem | None:
        if not index.isValid():
            return None
        src = (self.signal_proxy.mapToSource(index)
               if index.model() is self.signal_proxy else index)
        return self.signal_model.itemFromIndex(src)

    def _sync_plot_state_to_tree(
        self,
        visible_keys: set | None = None,
        color_map: dict | None = None,
    ) -> None:
        """把 PreviewWorkspace 的色值与显隐态写回信号树角色，刷新色点与眼睛图标。"""
        has_data = hasattr(self, "preview_workspace") and self.preview_workspace.has_data()
        if visible_keys is None:
            visible_keys = self.preview_workspace.visible_keys() if has_data else set()
        if color_map is None:
            color_map = self.preview_workspace.colors_by_key() if has_data else {}
        prev = self._checks_guard
        self._checks_guard = True
        try:
            items_map = self._sig_item_by_key
            if items_map:
                new_styled: set[str] = set()
                if has_data:
                    new_styled.update(color_map.keys())
                    new_styled.update(self._selected_order)
                dirty_keys = self._tree_plot_styled_keys | new_styled
                next_styled: set[str] = set()
                for key in dirty_keys:
                    sig_item = items_map.get(key)
                    if sig_item is None:
                        continue
                    if has_data and key in color_map:
                        new_col = color_map[key]
                        new_vis = key in visible_keys
                        next_styled.add(key)
                    elif has_data and sig_item.checkState() == Qt.CheckState.Checked:
                        new_col = None
                        new_vis = False
                        next_styled.add(key)
                    else:
                        new_col = None
                        new_vis = None
                    if sig_item.data(PLOT_COLOR_ROLE) != new_col:
                        sig_item.setData(new_col, PLOT_COLOR_ROLE)
                    if sig_item.data(PLOT_VIS_ROLE) != new_vis:
                        sig_item.setData(new_vis, PLOT_VIS_ROLE)
                self._tree_plot_styled_keys = next_styled
            else:
                for row in range(self.signal_model.rowCount()):
                    ch_item = self.signal_model.item(row)
                    if ch_item is None:
                        continue
                    for msg_item in self._iter_messages(ch_item):
                        for idx in range(msg_item.rowCount()):
                            sig_item = msg_item.child(idx)
                            if sig_item is None or sig_item.data(NODE_ROLE) != NODE_SIGNAL:
                                continue
                            key = self._signal_item_key(sig_item)
                            if has_data and key and key in color_map:
                                new_col, new_vis = color_map[key], (key in visible_keys)
                            elif has_data and sig_item.checkState() == Qt.CheckState.Checked:
                                new_col, new_vis = None, False
                            else:
                                new_col, new_vis = None, None
                            if sig_item.data(PLOT_COLOR_ROLE) != new_col:
                                sig_item.setData(new_col, PLOT_COLOR_ROLE)
                            if sig_item.data(PLOT_VIS_ROLE) != new_vis:
                                sig_item.setData(new_vis, PLOT_VIS_ROLE)
        finally:
            self._checks_guard = prev
        self.signal_view.viewport().update()
        if hasattr(self, "selected_panel"):
            ws = getattr(self, "preview_workspace", None)
            known_set = set(ws.canvas.keys()) if (ws is not None and has_data) else set()
            ls_map = ws.line_styles_by_key() if (ws is not None and has_data) else None
            load_set = ws.loading_keys() if (ws is not None and has_data) else set()
            grp_map = ws.group_map_for_legend() if (ws is not None and hasattr(ws, "group_map_for_legend")) else None
            # 共轴组关系变化（新建/重命名/移出/解除/删信号）时重建图例层级，避免只在旧条目上改角色导致分组栏缺失或残留
            grp_sig = tuple(
                sorted((str(k), str(g[0]), str(g[1])) for k, g in (grp_map or {}).items())
            )
            if grp_sig != getattr(self, "_legend_group_sig", None):
                self._legend_group_sig = grp_sig
                self._sync_selected_panel()
                return
            unit_map = (
                {k: ws.canvas.effective_unit(k) for k in self._selected_order}
                if (ws is not None and hasattr(ws.canvas, "effective_unit") and ws.canvas.unit_overrides())
                else None
            )
            self.selected_panel.update_visuals(
                visible_keys if has_data else {k for k in self._selected_order if self._pre_load_visible.get(k, True)},
                color_map if has_data else self._pre_load_color_map(),
                session_active=has_data,
                session_known_keys=known_set,
                line_style_map=ls_map,
                loading_keys=load_set,
                group_map=grp_map,
                unit_map=unit_map,
            )

    def _pre_load_color_map(self) -> dict[str, str]:
        ws = getattr(self, "preview_workspace", None)
        pid = ws.palette_id() if (ws is not None and hasattr(ws, "palette_id")) else color_palettes.DEFAULT_PALETTE_ID
        mode = theme_tokens.get_mode()
        return {
            key: color_palettes.color_and_pen_for_index(pid, idx, mode)[0]
            for idx, key in enumerate(self._selected_order)
        }

    def _catalog_signal_keys(self) -> list[str]:
        """收集当前信号树中全部可用信号 key（优先走 O(1) 哈希索引）。"""
        if self._sig_item_by_key:
            return list(self._sig_item_by_key.keys())
        keys: list[str] = []
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item is None:
                continue
            for msg_item in self._iter_messages(ch_item):
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    if sig_item is None or sig_item.data(NODE_ROLE) != NODE_SIGNAL:
                        continue
                    key = self._signal_item_key(sig_item)
                    if key:
                        keys.append(key)
        return keys

    def _refresh_frequent_suggestions(self) -> None:
        bar = getattr(self, "frequent_signals_bar", None)
        if bar is None:
            return
        if not self._show_frequent_signals_enabled:
            bar.set_feature_enabled(False)
            return
        bar.set_feature_enabled(True)
        if self._sig_item_by_key:
            excluded = set(self._selected_order)
            items = self._signal_history.suggest(
                [],
                exclude_keys=excluded,
                limit=8,
                catalog_set=self._sig_item_by_key,
                by_sig_name=self._catalog_by_sig_name,
            )
            bar.set_suggestions(items)
            return
        catalog = self._catalog_signal_keys()
        if not catalog:
            bar.set_suggestions([])
            return
        excluded = set(self._selected_order)
        items = self._signal_history.suggest(catalog, exclude_keys=excluded, limit=8)
        bar.set_suggestions(items)

    def _on_frequent_signal_clicked(self, key: str) -> None:
        if not key:
            return
        self._signal_history.record([key], weight=1.0)
        self._on_signals_dragged_in([key], -1)
        self._refresh_frequent_suggestions()

    def _on_frequent_signal_dismissed(self, key: str) -> None:
        self._signal_history.dismiss(key)
        self._refresh_frequent_suggestions()
        self._notify("已隐藏该常用信号建议", level="info", toast=True)

    def _on_frequent_bar_hide_requested(self) -> None:
        self._show_frequent_signals_enabled = False
        theme_tokens.save_ui_prefs({"show_frequent_signals": False})
        if hasattr(self, "frequent_signals_bar"):
            self.frequent_signals_bar.set_feature_enabled(False)
        if hasattr(self, "chk_frequent_signals"):
            self._settings_sync_guard = True
            try:
                self.chk_frequent_signals.setChecked(False)
            finally:
                self._settings_sync_guard = False
        self._notify("已关闭常用信号建议（可在全局设置重新开启）", level="info", toast=True)

    def _on_ref_line_deleted(self, line: object) -> None:
        """删除参考线后在 Toast 通知栏提供一键撤销。"""
        if not isinstance(line, ReferenceLine):
            return
        desc = line.label.strip() or f"Y={line.value:g}"
        self._notify(
            f"已删除参考线「{desc}」",
            level="info",
            toast=True,
            action_text="撤销",
            on_action=lambda ln=line: self._undo_delete_ref_line(ln),
        )

    def _undo_delete_ref_line(self, line: ReferenceLine) -> None:
        if hasattr(self, "preview_workspace"):
            self.preview_workspace.add_reference_line(line)
            self._notify("已恢复参考线", level="success", toast=True)

    def _find_signal_item(self, key: str) -> QStandardItem | None:
        """按 ``ch{ch}/{msg}/{sig}`` 精确查找树中的信号节点（优先走 O(1) 哈希索引）。"""
        if not key:
            return None
        hit = self._sig_item_by_key.get(key)
        if hit is not None:
            return hit
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item is None:
                continue
            for msg_item in self._iter_messages(ch_item):
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    if self._signal_item_key(sig_item) == key:
                        return sig_item
        return None

    def _all_checked_signal_entries(self) -> list[dict]:
        """收集树中全部已勾选信号并按 ``self._selected_order`` 稳定排序（优先 O(|checked|) 索引）。"""
        by_key: dict[str, dict] = {}
        tree_order: list[str] = []
        if self._sig_item_by_key and self._checked_keys_cache is not None:
            order_map = self._sig_order_index
            meta_map = self._sig_meta_by_key
            for key in sorted(self._checked_keys_cache, key=lambda k: order_map.get(k, 10**9)):
                meta = meta_map.get(key)
                if meta is None or key in by_key:
                    continue
                ch, msg_name, sig_name, unit = meta
                by_key[key] = {
                    "key": key,
                    "channel": ch,
                    "message": msg_name,
                    "signal": sig_name,
                    "unit": unit,
                }
                tree_order.append(key)
        else:
            for row in range(self.signal_model.rowCount()):
                ch_item = self.signal_model.item(row)
                if ch_item is None:
                    continue
                ch = int(ch_item.data(CH_ROLE) or 0)
                for msg_item in self._iter_messages(ch_item):
                    msg_name = str(msg_item.data(MSG_ROLE) or "")
                    for idx in range(msg_item.rowCount()):
                        sig_item = msg_item.child(idx)
                        if sig_item is None or sig_item.data(NODE_ROLE) != NODE_SIGNAL:
                            continue
                        if sig_item.checkState() != Qt.CheckState.Checked:
                            continue
                        key = self._signal_item_key(sig_item)
                        if not key or key in by_key:
                            continue
                        sig_name = str(sig_item.data(SIG_ROLE) or "")
                        text = sig_item.text()
                        unit = ""
                        if "[" in text and text.endswith("]"):
                            unit = text[text.rfind("[") + 1:-1].strip()
                        by_key[key] = {
                            "key": key,
                            "channel": ch,
                            "message": msg_name,
                            "signal": sig_name,
                            "unit": unit,
                        }
                        tree_order.append(key)

        # 合入当前工作区注册的计算信号（ƒ），使其在「已选信号」栏与普通信号统一排序、显隐、配色
        ws = getattr(self, "preview_workspace", None)
        if ws is not None and hasattr(ws, "computed_specs"):
            for spec in ws.computed_specs():
                if spec.key not in by_key:
                    by_key[spec.key] = {
                        "key": spec.key,
                        "channel": 0,
                        "message": "计算信号",
                        "signal": spec.name,
                        "unit": spec.unit,
                        "computed": True,
                        "expr": spec.expr,
                        "missing_reason": ws.computed_error(spec.key),
                    }
                    tree_order.append(spec.key)

        kept = [k for k in self._selected_order if k in by_key]
        kept_set = set(kept)
        for k in tree_order:
            if k not in kept_set:
                kept.append(k)
                kept_set.add(k)
        self._selected_order = kept
        # 清理已取消勾选的预加载显隐记录；新增信号按默认可见规则初始化
        for k in list(self._pre_load_visible):
            if k not in kept_set:
                self._pre_load_visible.pop(k, None)
        cur_vis_count = sum(1 for k in kept if self._pre_load_visible.get(k, False))
        for k in kept:
            if k not in self._pre_load_visible:
                if cur_vis_count < WORKSPACE_DEFAULT_MAX_VISIBLE:
                    self._pre_load_visible[k] = True
                    cur_vis_count += 1
                else:
                    self._pre_load_visible[k] = False
        return [by_key[k] for k in kept]

    def _sync_selected_panel(self) -> None:
        """同步独立「已选信号」栏与工具栏/空态「开始预览」状态。"""
        if not hasattr(self, "selected_panel"):
            return
        entries = self._all_checked_signal_entries()
        ws = getattr(self, "preview_workspace", None)
        has_data = bool(ws is not None and ws.has_data())
        if has_data:
            existing_keys = {e["key"] for e in entries}
            vis_now = ws.visible_keys()
            meta_map = getattr(ws.canvas, "_signal_meta", {}) or {}
            # 仅兜底「画布上当前可见、但尚未出现在已勾选列表里」的曲线（避免把用户刚取消勾选并隐藏的信号重新拉回已选栏）
            for k in ws.canvas.keys():
                if k in existing_keys or k not in vis_now:
                    continue
                meta = meta_map.get(k) or {}
                parts = str(k).split("/", 2)
                ch_fallback = int(parts[0][2:]) if (len(parts) >= 1 and parts[0].startswith("ch") and parts[0][2:].isdigit()) else 0
                entries.append({
                    "key": k,
                    "channel": int(meta.get("channel") or ch_fallback),
                    "message": str(meta.get("message") or (parts[1] if len(parts) >= 2 else "")),
                    "signal": str(meta.get("signal") or (parts[2] if len(parts) >= 3 else k)),
                    "unit": str(meta.get("unit") or ""),
                    "computed": bool(meta.get("computed") or str(k).startswith("calc/")),
                })
                existing_keys.add(k)
        vis_keys = ws.visible_keys() if has_data else set()
        color_map = ws.colors_by_key() if has_data else self._pre_load_color_map()
        ls_map = ws.line_styles_by_key() if has_data else {}
        load_set = ws.loading_keys() if has_data else set()
        grp_map = ws.group_map_for_legend() if (ws is not None and hasattr(ws, "group_map_for_legend")) else {}
        known_keys = set(ws.canvas.keys()) if has_data else set()
        unit_overrides = ws.canvas.unit_overrides() if (ws is not None and hasattr(ws.canvas, "unit_overrides")) else {}
        items: list[dict] = []
        for entry in entries:
            key = entry["key"]
            grp = grp_map.get(key)
            eff_entry = {**entry, "unit": unit_overrides[key]} if key in unit_overrides else entry
            if has_data:
                in_session = key in known_keys
                items.append({
                    **eff_entry,
                    "color": color_map.get(key, ""),
                    "line_style": ls_map.get(key, "line"),
                    "visible": key in vis_keys,
                    "pending": not in_session,
                    "loading": key in load_set,
                    "group_name": grp[0] if grp else "",
                    "group_color": grp[1] if grp else "",
                })
            else:
                items.append({
                    **eff_entry,
                    "color": color_map.get(key, ""),
                    "line_style": "line",
                    "visible": bool(self._pre_load_visible.get(key, True)),
                    "pending": False,
                    "loading": False,
                    "group_name": grp[0] if grp else "",
                    "group_color": grp[1] if grp else "",
                })
        self.selected_panel.set_items(items, session_active=has_data)
        panel = getattr(self, "external_data_panel", None)
        if panel is not None and hasattr(panel, "sync_checked_keys"):
            panel.sync_checked_keys(set(self._checked_keys_cache or ()))
        self._sync_preview_start_state()

    def _sync_preview_start_state(self) -> None:
        """同步 PreviewWorkspace 的「开始预览 / 刷新预览」按钮及空态引导文案。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None:
            return
        loading_preview = bool(
            self.plot_worker is not None
            and self.plot_worker.isRunning()
            and self._plot_action in ("preview", "preview_static")
        )
        ws.set_preview_ready_state(
            len(self.entries),
            len(self._selected_order),
            kernel_ready=KERNEL_READY,
            busy=self._is_export_or_preview_busy(),
            loading_preview=loading_preview,
        )

    def _sync_preview_after_batch_check(
        self,
        *,
        changed_keys: list[str] | None = None,
        checked: bool | None = None,
    ) -> None:
        """把左侧勾选状态作为唯一的「当前视图已选」来源，同步画布、图例、标签与读数。

        勾选 = 加入当前视图；取消勾选 = 移出当前视图（不只是隐藏）。
        眼睛仅切换波形可见性；已加载会话/缓存不因取消勾选而销毁。
        """
        ws = getattr(self, "preview_workspace", None)
        if ws is None:
            return
        self._all_checked_signal_entries()
        ordered = list(self._selected_order)
        if ws.has_data():
            if ws._session is not None:  # noqa: SLF001
                self._snapshot_active_tab()
            synced = ws.sync_selected_keys_incremental(self.build_selection(), ordered)
            if not synced:
                if not ordered:
                    ws.clear_session()
                else:
                    # 优先通过共享 PlotSession 增量同步（零重解析直接绘制，适用于新建标签页与跨页添信号）
                    ws.mark_inputs_stale("已勾选新信号，点击「刷新预览」以将其载入波形画布。")
        self._sync_plot_state_to_tree()
        self._sync_selected_panel()
        if ws.has_data() and not ws.canvas.keys():
            self._refresh_empty_tab_quick_picker()

    def _on_signal_eye_clicked(self, index: QModelIndex) -> None:
        """点击右侧眼睛：仅切换曲线在画布的显隐（Option A：绝不改动导出勾选框）。"""
        item = self._source_item_from_view_index(index)
        key = self._signal_item_key(item)
        if not key or not self.preview_workspace.has_data():
            return
        if key in self.preview_workspace.canvas._visible:  # noqa: SLF001
            cur_vis = self.preview_workspace.is_signal_visible(key)
            self.preview_workspace.set_signal_visible(key, not cur_vis)
        else:
            # 该信号在打开会话后才被勾选：刷新会话将其纳入缓存，同时保留现有手动显隐
            vis_set = self.preview_workspace.visible_keys()
            ordered_vis = [k for k in self.preview_workspace.canvas.keys() if k in vis_set]
            for k in vis_set:
                if k not in ordered_vis:
                    ordered_vis.append(k)
            preferred = list(dict.fromkeys([*ordered_vis, key]))
            self._pending_eye_key = key
            self.start_plot_preview(preferred_visible=preferred)

    def _on_signal_hovered(self, index: QModelIndex) -> None:
        """悬停信号行时高亮对应波形曲线。"""
        if self._workspace_mode != "preview" or not self.preview_workspace.has_data():
            return
        if not index.isValid():
            self.preview_workspace.set_highlight_key("")
            return
        item = self._source_item_from_view_index(index)
        key = self._signal_item_key(item)
        self.preview_workspace.set_highlight_key(key or "")

    def _on_signal_double_clicked(self, index: QModelIndex) -> None:
        """双击 DBC 树信号：快速切换选中 / 取消选中并同步至「已选信号」栏。"""
        item = self._source_item_from_view_index(index)
        if item is None or item.data(NODE_ROLE) != NODE_SIGNAL:
            return
        if not self._is_checkable(item):
            return
        key = self._signal_item_key(item)
        will_check = item.checkState() != Qt.CheckState.Checked
        if will_check and key:
            self._pre_load_visible[key] = True
        item.setCheckState(Qt.CheckState.Checked if will_check else Qt.CheckState.Unchecked)

    def _on_signals_dragged_in(self, keys: list[str], insert_row: int = -1) -> None:
        """从 DBC 信号树拖入「已选信号」栏或曲线画布：自动勾选并插入目标位置。"""
        clean_keys = list(dict.fromkeys(str(k) for k in (keys or []) if k))
        if not clean_keys:
            return
        matched: list[str] = []
        self._checks_guard = True
        try:
            for key in clean_keys:
                sig_item = self._find_signal_item(key)
                if sig_item is None or not self._is_checkable(sig_item):
                    continue
                sig_item.setCheckState(Qt.CheckState.Checked)
                self._pre_load_visible[key] = True
                matched.append(key)
        finally:
            self._checks_guard = False
        if not matched:
            return
        self._cascade_checks()
        # 调整顺序：按拖放位置插入
        rest = [k for k in self._selected_order if k not in set(matched)]
        if 0 <= insert_row <= len(rest):
            self._selected_order = rest[:insert_row] + matched + rest[insert_row:]
        else:
            self._selected_order = rest + matched
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_action_state()

        ws = self.preview_workspace
        if ws.has_data():
            known = set(ws.canvas.keys())
            in_session = [k for k in matched if k in known]
            missing = [k for k in matched if k not in known]
            if in_session:
                ws.set_signals_visible(in_session, True)
                ws.reorder_keys([k for k in self._selected_order if k in known])
            if missing:
                synced = ws.sync_selected_keys_incremental(
                    self.build_selection(),
                    list(self._selected_order),
                )
                if not synced:
                    ws.mark_inputs_stale(
                        f"已拖入 {len(missing)} 个新信号，点击「刷新预览」以载入波形。"
                    )
        self._sync_plot_state_to_tree()
        self._sync_selected_panel()
        self._signal_history.record(matched, weight=0.6)
        self._refresh_frequent_suggestions()
        self._notify(f"已添加 {len(matched)} 个信号至已选列表")

    def _on_selected_visibility_toggled(self, key: str, visible: bool) -> None:
        """「已选信号」栏勾选框：切换曲线在画布上的显隐（不取消 DBC 勾选）。"""
        if not key:
            return
        ws = self.preview_workspace
        if ws.has_data():
            if key in ws.canvas._visible:  # noqa: SLF001
                ws.set_signal_visible(key, bool(visible))
            elif visible:
                # 尚未载入当前会话的新信号：点击勾选框时引导或立即刷新将其载入
                self._pre_load_visible[key] = True
                vis_set = ws.visible_keys()
                ordered_vis = [k for k in self._selected_order if k in vis_set]
                preferred = list(dict.fromkeys([*ordered_vis, key]))
                self.start_plot_preview(preferred_visible=preferred)
        else:
            self._pre_load_visible[key] = bool(visible)
            self._sync_selected_panel()

    def _on_selected_all_visibility_toggled(self, visible: bool) -> None:
        ws = self.preview_workspace
        if ws.has_data():
            ws.set_all_visible(bool(visible))
        else:
            for k in self._selected_order:
                self._pre_load_visible[k] = bool(visible)
            self._sync_selected_panel()

    def _on_selected_remove_requested(self, keys: list[str]) -> None:
        """从「已选信号」栏移出（同步取消 DBC 信号树勾选，并从画布隐藏；支持 Toast 一键撤销）。"""
        remove_set = {str(k) for k in (keys or []) if k}
        if not remove_set:
            return
        prev_order = list(self._selected_order)
        prev_vis = dict(self._pre_load_visible)
        removed_ordered = [k for k in prev_order if k in remove_set] or list(remove_set)
        removed_calc_specs: dict[str, dict] = {}
        if hasattr(self, "preview_workspace"):
            existing_calcs = {s.key: s for s in self.preview_workspace.computed_specs()}
            for key in remove_set:
                if key.startswith("calc/") and key in existing_calcs:
                    removed_calc_specs[key] = dict(existing_calcs[key].to_dict())

        self._checks_guard = True
        try:
            for key in remove_set:
                if key.startswith("calc/"):
                    if hasattr(self, "preview_workspace"):
                        self.preview_workspace.remove_computed_signal(key)
                    self._pre_load_visible.pop(key, None)
                    continue
                sig_item = self._find_signal_item(key)
                if sig_item is not None and self._is_checkable(sig_item):
                    sig_item.setCheckState(Qt.CheckState.Unchecked)
                self._pre_load_visible.pop(key, None)
        finally:
            self._checks_guard = False
        self._selected_order = [k for k in self._selected_order if k not in remove_set]
        self._cascade_checks()
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_action_state()
        self._sync_preview_after_batch_check(changed_keys=list(remove_set), checked=False)
        self.refresh_export_formula_panel()

        def _undo_remove() -> None:
            self._checks_guard = True
            try:
                for key in removed_ordered:
                    if key.startswith("calc/"):
                        spec_dict = removed_calc_specs.get(key)
                        if spec_dict and hasattr(self, "preview_workspace"):
                            spec = computed_expr.ComputedSignalSpec.from_dict(spec_dict)
                            if spec is not None:
                                self.preview_workspace.register_computed_signal(spec)
                        continue
                    sig_item = self._find_signal_item(key)
                    if sig_item is not None and self._is_checkable(sig_item):
                        sig_item.setCheckState(Qt.CheckState.Checked)
            finally:
                self._checks_guard = False
            restored_order: list[str] = []
            current_set = set(self._selected_order) | set(removed_ordered)
            for k in prev_order:
                if k in current_set and k not in restored_order:
                    restored_order.append(k)
            for k in self._selected_order + removed_ordered:
                if k not in restored_order:
                    restored_order.append(k)
            self._selected_order = restored_order
            for k in removed_ordered:
                if k in prev_vis:
                    self._pre_load_visible[k] = prev_vis[k]
            self._cascade_checks()
            self.signal_proxy.refresh_checked_rows()
            self._sync_select_all_checkbox()
            self._refresh_action_state()
            self._sync_preview_after_batch_check(changed_keys=list(removed_ordered), checked=True)
            self.refresh_export_formula_panel()
            self._notify("已撤销移出信号", level="info", toast=True, duration_ms=2500)

        if len(removed_ordered) == 1:
            short = removed_ordered[0].rsplit("/", 1)[-1]
            msg = f"已移出信号「{short}」"
        else:
            msg = f"已移出 {len(removed_ordered)} 个信号"
        self._notify(
            msg,
            level="info",
            toast=True,
            action_text="撤销",
            on_action=_undo_remove,
            duration_ms=5000,
        )

    def _on_selected_clear_all(self) -> None:
        self._selected_order.clear()
        self._pre_load_visible.clear()
        self.uncheck_all_items()

    def _on_selected_color_changed(self, key: str, color: str) -> None:
        if self.preview_workspace.has_data():
            self.preview_workspace.set_signal_color(key, color)

    def _on_selected_signal_clicked(self, key: str) -> None:
        if self.preview_workspace.has_data():
            self.preview_workspace.select_signal(key)

    def _on_selected_signal_hovered(self, key: str) -> None:
        if self.preview_workspace.has_data():
            self.preview_workspace.set_highlight_key(key or "")

    def _on_selected_double_clicked(self, key: str) -> None:
        """在「已选信号」栏双击：已载入则独奏/还原曲线，未载入则在 DBC 树中定位。"""
        if not key:
            return
        ws = self.preview_workspace
        if ws.has_data() and key in ws.canvas._visible:  # noqa: SLF001
            ws.solo_signal(key)
        else:
            self._locate_signal_in_tree(key)

    def _on_selected_order_changed(self, new_order: list[str]) -> None:
        self._selected_order = list(dict.fromkeys(str(k) for k in (new_order or []) if k))
        ws = self.preview_workspace
        if ws.has_data():
            known = set(ws.canvas.keys())
            ordered = [k for k in self._selected_order if k in known]
            for k in ws.canvas.keys():
                if k not in ordered:
                    ordered.append(k)
            ws.reorder_keys(ordered)

    def _collect_export_computed_entries(self, *, log_errors: bool = True) -> list[tuple[object, str]]:
        """收集真实导出会写入的 (spec, payload) 对；start_convert 与列表快照共用同一口径。"""
        ws = getattr(self, "preview_workspace", None)
        specs = list(ws.computed_specs()) if (ws is not None and hasattr(ws, "computed_specs")) else []
        export_enabled = bool(
            hasattr(self, "chk_export_computed") and self.chk_export_computed.isChecked()
        )
        return export_formula_panel.collect_export_computed_entries(
            specs,
            self._catalog_signal_keys() if export_enabled else [],
            export_enabled=export_enabled,
            log_errors=log_errors,
            log_warning=logger.warning,
        )

    def export_formula_snapshot(self) -> dict:
        """当前工作区公式列表的纯数据快照（面板只消费此快照，不接触内部状态）。"""
        ws = getattr(self, "preview_workspace", None)
        specs = list(ws.computed_specs()) if (ws is not None and hasattr(ws, "computed_specs")) else []
        export_enabled = bool(
            hasattr(self, "chk_export_computed") and self.chk_export_computed.isChecked()
        )
        error_for_key = ws.computed_error if (ws is not None and hasattr(ws, "computed_error")) else None
        return export_formula_panel.build_export_formula_snapshot(
            specs,
            export_enabled=export_enabled,
            catalog_keys=self._catalog_signal_keys() if export_enabled else [],
            error_for_key=error_for_key,
        )

    def refresh_export_formula_panel(self, *, sync_estimate: bool = True) -> None:
        """刷新导出公式面板（Bug4 编辑/删除/画布入口的统一同步钩子）。"""
        panel = getattr(self, "export_formula_panel", None)
        if panel is None:
            return
        panel.set_snapshot(self.export_formula_snapshot())
        if sync_estimate:
            self._sync_export_estimate()

    def _available_signals_for_computed(self) -> list[dict]:
        """收集可供计算公式引用的信号列表（已选信号优先置顶，其次为当前 DBC 全部信号）。"""
        seen: set[str] = set()
        items: list[dict] = []
        for entry in self._all_checked_signal_entries():
            k = str(entry.get("key") or "")
            if k and k not in seen:
                seen.add(k)
                items.append(entry)
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item is None:
                continue
            ch = int(ch_item.data(CH_ROLE) or 0)
            for msg_item in self._iter_messages(ch_item):
                msg_name = str(msg_item.data(MSG_ROLE) or "")
                for idx in range(msg_item.rowCount()):
                    sig_item = msg_item.child(idx)
                    if sig_item is None or sig_item.data(NODE_ROLE) != NODE_SIGNAL:
                        continue
                    key = self._signal_item_key(sig_item)
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    sig_name = str(sig_item.data(SIG_ROLE) or "")
                    text = sig_item.text()
                    unit = text[text.rfind("[") + 1:-1].strip() if ("[" in text and text.endswith("]")) else ""
                    items.append({
                        "key": key,
                        "channel": ch,
                        "message": msg_name,
                        "signal": sig_name,
                        "unit": unit,
                    })
        # Stage C (C1): 同步纳入已加载的外部台架 Excel / CSV 信号，支持跨源公式与试算
        if hasattr(self, "external_sources"):
            ext_catalog = {
                str(es.get("key")): es for es in self.external_sources.catalog_entries()
                if es.get("key")
            }
            for it in items:
                es = ext_catalog.get(str(it.get("key")))
                if es is not None:
                    # 信号树来源的条目补上 source_kind / source_id / count，公式面板靠它分组
                    for field, value in es.items():
                        it.setdefault(field, value)
            seen_keys = {it["key"] for it in items}
            for key, es in ext_catalog.items():
                if key not in seen_keys:
                    items.append(es)
                    seen_keys.add(key)
        return items

    def _open_computed_signal_dialog(self, existing_key: str | None = None) -> None:
        ws = getattr(self, "preview_workspace", None)
        if ws is None:
            return
        avail = self._available_signals_for_computed()
        if not avail:
            self._notify("请先加载 DBC 并解析信号，再创建计算信号", level="warning", toast=True)
            return
        existing = ws.computed_spec(existing_key) if existing_key else None
        preview_fn = (
            ws._session.preview_computed_signal  # noqa: SLF001
            if (ws._session is not None and hasattr(ws._session, "preview_computed_signal"))  # noqa: SLF001
            else None
        )
        dlg = computed_expr.ComputedSignalDialog(
            available_signals=avail,
            existing=existing,
            preview_fn=preview_fn,
            parent=self,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            spec = dlg.current_spec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        cat_keys = [s["key"] for s in avail]
        ok, err = ws.register_computed_signal(spec, catalog_keys=cat_keys)
        if spec.key not in self._selected_order:
            self._selected_order.append(spec.key)
        self._pre_load_visible[spec.key] = True
        self._sync_selected_panel()
        self.refresh_export_formula_panel()
        if ok:
            if spec.key in getattr(ws, "_pending_computed_keys", set()):
                self._notify(
                    f"计算信号「ƒ {spec.name}」已保存，正在后台增量加载依赖信号…",
                    level="info",
                    toast=True,
                )
            else:
                verb = "已更新" if existing is not None else "已添加"
                self._notify(f"计算信号「ƒ {spec.name}」{verb}", level="success", toast=True)
        else:
            self._notify(f"计算信号「ƒ {spec.name}」已保存，但暂无法求值：{err}", level="warning", toast=True)

    def _delete_computed_signal(self, key: str) -> None:
        if not key:
            return
        ws = getattr(self, "preview_workspace", None)
        if ws is not None:
            ws.remove_computed_signal(key)
        self._selected_order = [k for k in self._selected_order if k != key]
        self._pre_load_visible.pop(key, None)
        self._sync_selected_panel()
        self.refresh_export_formula_panel()
        self._notify("已删除计算信号", level="info", toast=True)

    def _locate_signal_in_tree(self, key: str) -> None:
        sig_item = self._find_signal_item(key)
        if sig_item is None:
            return
        src_idx = self.signal_model.indexFromItem(sig_item)
        if not src_idx.isValid():
            return
        proxy_idx = self.signal_proxy.mapFromSource(src_idx)
        if not proxy_idx.isValid():
            # 清除过滤以确保节点可见
            self.search_edit.clear()
            self._search_timer.stop()
            self.signal_proxy.set_filter_mode(DbcFilterMode.ALL)
            self._apply_search_filter()
            proxy_idx = self.signal_proxy.mapFromSource(src_idx)
        if not proxy_idx.isValid():
            return
        parent = proxy_idx.parent()
        while parent.isValid():
            self.signal_view.expand(parent)
            parent = parent.parent()
        self.signal_view.setCurrentIndex(proxy_idx)
        self.signal_view.scrollTo(proxy_idx, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _on_item_changed(self, item: QStandardItem) -> None:
        """勾选联动：向下广播，向上重算父节点三态，并同步已选信号栏与已加载画布显隐。"""
        if self._checked_keys_cache is not None and item is not None and item.data(NODE_ROLE) == NODE_SIGNAL:
            skey = self._signal_item_key(item)
            if skey and skey in self._sig_checkable_keys:
                if item.checkState() == Qt.CheckState.Checked:
                    self._checked_keys_cache.add(skey)
                else:
                    self._checked_keys_cache.discard(skey)
        if self._checks_guard:
            return
        state = item.checkState()
        self._checks_guard = True
        try:
            if state != Qt.CheckState.PartiallyChecked:
                for row in range(item.rowCount()):
                    self._apply_state_down(item.child(row), state)
            parent = item.parent()
            while parent is not None:
                self._recalc_parent(parent)
                parent = parent.parent()
        finally:
            self._checks_guard = False
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_action_state()

        # 预览模式勾选联动：已加载会话时同步显隐；未加载会话时绝不自动导入 BLF
        if (self._workspace_mode == "preview" and hasattr(self, "preview_workspace")
                and state != Qt.CheckState.PartiallyChecked):
            is_checked = (state == Qt.CheckState.Checked)
            if item.data(NODE_ROLE) == NODE_SIGNAL:
                affected = [item]
            else:
                affected = list(self._collect_signal_items(item))
            keys = [k for k in (self._signal_item_key(s) for s in affected) if k]
            if keys and self.preview_workspace.has_data():
                self._sync_preview_after_batch_check(changed_keys=keys, checked=is_checked)
        self._sync_selected_panel()

    def _iter_visible_items(self, parent=QModelIndex()):
        """按代理模型递归产出「当前未被搜索过滤」的树节点（D2 的可见行）。"""
        for row in range(self.signal_proxy.rowCount(parent)):
            index = self.signal_proxy.index(row, 0, parent)
            item = self.signal_model.itemFromIndex(self.signal_proxy.mapToSource(index))
            if item is None:
                continue
            yield item
            yield from self._iter_visible_items(index)

    @staticmethod
    def _collect_signal_items(item: QStandardItem):
        """递归产出节点下全部信号叶子（跨过不可勾选的 DBC 容器）。"""
        for row in range(item.rowCount()):
            child = item.child(row)
            if child.data(NODE_ROLE) == NODE_SIGNAL:
                yield child
            else:
                yield from MainWindow._collect_signal_items(child)

    def _visible_signal_items(self) -> list[QStandardItem]:
        """当前可见（未被搜索/筛选过滤）范围内的叶子信号，绝不越界包含被隐藏的同级信号。"""
        seen: set[int] = set()
        result: list[QStandardItem] = []
        for item in self._iter_visible_items():
            kind = item.data(NODE_ROLE)
            if kind == NODE_SIGNAL or (kind == NODE_MESSAGE and item.rowCount() == 0):
                key = id(item)
                if key not in seen:
                    seen.add(key)
                    result.append(item)
        return result

    def _visible_signal_states(self) -> tuple[int, int]:
        """返回当前可见信号叶子的 ``(已勾选数, 总数)``（无过滤时直接 O(1) 读取缓存）。"""
        if self._sig_item_by_key and not self.signal_proxy.has_active_filter():
            if self._checked_keys_cache is not None:
                return len(self._checked_keys_cache), len(self._sig_checkable_keys)
            total = 0
            checked = 0
            for item in self._sig_item_by_key.values():
                if not self._is_checkable(item):
                    continue
                total += 1
                if item.checkState() == Qt.CheckState.Checked:
                    checked += 1
            return checked, total
        signals = self._visible_signal_items()
        checked = sum(1 for item in signals
                      if item.checkState() == Qt.CheckState.Checked)
        return checked, len(signals)

    def _sync_select_all_checkbox(self) -> None:
        """全选只看可见项；两栏「已选」显示全局已勾选信号数。"""
        checkbox = getattr(self, "chk_select_all", None)
        checked, total = self._visible_signal_states()
        if checkbox is not None:
            if total and checked == total:
                state = Qt.CheckState.Checked
            elif checked == 0:
                state = Qt.CheckState.Unchecked
            else:
                state = Qt.CheckState.PartiallyChecked
            checkbox.blockSignals(True)
            try:
                checkbox.setTristate(True)
                checkbox.setCheckState(state)
                i18n.set_text(checkbox, f"全选（{checked}/{total}）")
            finally:
                checkbox.blockSignals(False)
        global_checked = len(self._checked_keys_cache or ())
        self._dbc_filter_controls.set_selected_count(global_checked)
        self._sync_export_estimate(checked=global_checked)

    def _set_visible_checked(self, checked: bool) -> None:
        """只修改当前可见叶子信号的勾选态，然后向上重算父节点三态（绝不误伤隐藏信号）。"""
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        leaves = self._visible_signal_items()
        changed_keys = [k for k in (self._signal_item_key(item) for item in leaves) if k]
        self._checks_guard = True
        try:
            for item in leaves:
                if self._is_checkable(item):
                    item.setCheckState(state)
        finally:
            self._checks_guard = False
        self._cascade_checks()
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._refresh_action_state()
        self._sync_preview_after_batch_check(changed_keys=changed_keys, checked=bool(checked))

    def _on_select_all_clicked(self, checked: bool) -> None:
        """三态复选框点击：部分/未选 → 全选；全选 → 全不选。"""
        if self._checks_guard:
            return
        self._set_visible_checked(bool(checked))
        checked_count, total = self._visible_signal_states()
        if checked:
            self._notify(f"已全选当前可见信号（{checked_count}/{total}）")
        else:
            self._notify(f"已全不选当前可见信号（当前仍选中 {checked_count}/{total}）")

    def _apply_state_down(self, item: QStandardItem, state: Qt.CheckState) -> None:
        """向下广播勾选；DBC 等不可勾选容器只递归、不写状态。"""
        if self._is_checkable(item):
            item.setCheckState(state)
        for row in range(item.rowCount()):
            self._apply_state_down(item.child(row), state)

    def _checkable_states(self, item: QStandardItem) -> list[Qt.CheckState]:
        """收集所有可勾选后代的勾选态（跨越不可勾选的 DBC 容器）。"""
        states: list[Qt.CheckState] = []
        for row in range(item.rowCount()):
            child = item.child(row)
            if self._is_checkable(child):
                states.append(child.checkState())
            else:
                states.extend(self._checkable_states(child))
        return states

    def _recalc_parent(self, parent: QStandardItem) -> None:
        """按可勾选后代重算父节点三态（通道跨 DBC 聚合其下全部报文）。"""
        if not self._is_checkable(parent):
            return
        states = self._checkable_states(parent)
        if not states:
            return
        unique = set(states)
        target = next(iter(unique)) if len(unique) == 1 else Qt.CheckState.PartiallyChecked
        if parent.checkState() != target:
            parent.setCheckState(target)

    def _sync_resample_hint(self) -> None:
        """取消“分表”且未选择重采样频率时显示提示，同时渐进披露重采样/填充子组。"""
        wide_mode = not self.chk_split.isChecked()
        hz = RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1]
        need_warn = wide_mode and (hz is None)
        self.lbl_merge_warning.setVisible(need_warn)
        if hasattr(self, "_resample_group"):
            self._resample_group.setVisible(wide_mode)
        self.combo_resample.setEnabled(wide_mode)
        self.combo_resample.setProperty("warnHint", "true" if need_warn else "false")
        style = self.combo_resample.style()
        style.unpolish(self.combo_resample); style.polish(self.combo_resample)
        self._sync_fill_hint()
        self._sync_convert_params_summary()

    def _fill_policy(self) -> str:
        """当前下拉选中的填充方式（`hold` / `linear` / `none`）。"""
        index = max(0, self.combo_fill.currentIndex())
        return FILL_CHOICES[index][1]

    def _fill_default_policy(self) -> str:
        """本路径的默认填充方式：拆表 / 网格 → hold；原时序宽表 → none。"""
        if self.chk_split.isChecked():
            return "hold"
        hz = RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1]
        return "hold" if hz is not None else "none"

    def _set_fill_policy(self, policy: str) -> None:
        """程序化切换填充方式（抑制 currentIndexChanged 造成的“用户已设置”误判）。"""
        index = FILL_INDEX.get(policy, FILL_INDEX["hold"])
        if self.combo_fill.currentIndex() == index:
            return
        self._fill_guard = True
        try:
            self.combo_fill.setCurrentIndex(index)
        finally:
            self._fill_guard = False

    def _on_fill_changed(self, _index: int) -> None:
        """用户手动切换填充方式：记住选择并刷新联动控件。"""
        if self._fill_guard:
            return
        self._fill_touched = True
        self._sync_fill_hint()

    def _sync_fill_hint(self) -> None:
        """按「拆表 / 网格 / 原时序」三态刷新填充下拉与最大保持时长输入。"""
        split = self.chk_split.isChecked()
        hz = RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1]
        grid = (not split) and hz is not None

        model = self.combo_fill.model()
        none_item = model.item(FILL_INDEX["none"]) if hasattr(model, "item") else None
        if none_item is not None:
            none_item.setEnabled(not grid)

        if not split and not self._fill_touched:
            self._set_fill_policy(self._fill_default_policy())
        elif grid and self._fill_policy() == "none":
            self._set_fill_policy("hold")

        self.combo_fill.setEnabled(not split)
        self.combo_fill.setToolTip(FILL_SPLIT_TOOLTIP if split else FILL_TOOLTIP)
        hold = (not split) and self._fill_policy() == "hold"
        self.spin_fill_gap.setEnabled(hold)
        style = self.spin_fill_gap.style()
        style.unpolish(self.spin_fill_gap); style.polish(self.spin_fill_gap)

    def check_visible_items(self) -> None:
        """把当前过滤结果中可见的通道/报文/信号全部勾选（复选框与自检共用）。"""
        self._set_visible_checked(True)
        count, total = self._visible_signal_states()
        self._notify(f"已勾选当前可见信号（{count}/{total}）")

    def _check_subtree(self, item: QStandardItem | None) -> int:
        """兼容旧调用：勾选一个子树并返回可勾选节点数（新代码走可见集合）。"""
        if item is None:
            return 0
        count = 0
        if self._is_checkable(item):
            item.setCheckState(Qt.CheckState.Checked)
            count = 1
        return count + sum(self._check_subtree(item.child(row)) for row in range(item.rowCount()))

    def uncheck_all_items(self) -> None:
        """全不选**整棵树**（不只是当前可见行；配置加载清场用）。"""
        self._checks_guard = True
        try:
            for row in range(self.signal_model.rowCount()):
                self._apply_state_down(self.signal_model.item(row), Qt.CheckState.Unchecked)
        finally:
            self._checks_guard = False
        self._cascade_checks()
        self.signal_proxy.refresh_checked_rows()
        self._sync_select_all_checkbox()
        self._notify("已清空全部勾选（此时启动转换将不会导出任何信号）")
        self._refresh_action_state()
        self._sync_preview_after_batch_check(checked=False)

    def _cascade_checks(self) -> None:
        """兜底：重算所有父节点勾选态（全选 / 全不选 / 配置恢复之后调用）。"""
        previous = self._checks_guard
        self._checks_guard = True
        try:
            for row in range(self.signal_model.rowCount()):
                channel_item = self.signal_model.item(row)
                for msg_item in self._iter_messages(channel_item):
                    self._recalc_parent(msg_item)
                self._recalc_parent(channel_item)
        finally:
            self._checks_guard = previous

    # --------------------------------------------------- 转换参数/启动 -----
    def build_selection(self) -> dict[str, dict[str, list[str]]]:
        """按当前勾选生成 ``selected``（INTERFACE §1.1；空 dict = 全选；优先 O(|checked|) 索引）。"""
        if self._sig_item_by_key and self._checked_keys_cache is not None:
            selection: dict[str, dict[str, list[str]]] = {}
            order_map = self._sig_order_index
            meta_map = self._sig_meta_by_key
            for key in sorted(self._checked_keys_cache, key=lambda k: order_map.get(k, 10**9)):
                if external_signal_tree.is_external_key(key):
                    continue  # 外部台架数据不进入 BLF→DBC 转换选择，由 external_sources 独立加载
                meta = meta_map.get(key)
                if meta is None:
                    continue
                ch, msg_name, sig_name, _unit = meta
                ch_key = str(ch) if ch else ""
                selection.setdefault(ch_key, {}).setdefault(msg_name, []).append(sig_name)
            return selection
        selection = {}
        for row in range(self.signal_model.rowCount()):
            ch_item = self.signal_model.item(row)
            if ch_item.checkState() == Qt.CheckState.Unchecked:
                continue
            if external_signal_tree.is_external_key(ch_item.data(KEY_ROLE)) or int(ch_item.data(CH_ROLE) or 0) < 0:
                continue
            ch_key = str(ch_item.data(CH_ROLE) or "")
            msgs: dict[str, list[str]] = {}
            for msg_item in self._iter_messages(ch_item):
                if msg_item.checkState() == Qt.CheckState.Unchecked:
                    continue
                signals = [str(msg_item.child(x).data(SIG_ROLE) or "")
                           for x in range(msg_item.rowCount())
                           if msg_item.child(x).checkState() != Qt.CheckState.Unchecked]
                if signals:
                    msgs[str(msg_item.data(MSG_ROLE) or "")] = signals
            if msgs:
                selection[ch_key] = msgs
        return selection

    def _on_convert_button_clicked(self) -> None:
        """原地变形主按钮点击：完成态打开输出目录，运行态忽略，空闲态启动转换。"""
        if self.btn_convert.state() == "done" and self._last_output_path:
            self._open_last_output()
            return
        if self.btn_convert.state() == "running":
            return
        if self.btn_convert.isEnabled():
            self.start_convert()

    def _refresh_action_state(self) -> None:
        converting = bool(self.convert_worker and self.convert_worker.isRunning())
        locked = self._is_export_or_preview_busy()
        busy = self._is_busy()
        has_input = bool(self.entries) or bool(self.dbc_by_channel)
        is_done = self.btn_convert.state() == "done" and bool(self._last_output_path)
        self.btn_convert.setEnabled(
            converting or is_done or (KERNEL_READY and bool(self.entries) and not locked)
        )
        hint = (KERNEL_MISSING_TEXT if not KERNEL_READY else
                "点击打开输出目录" if is_done else
                "正在并行解码与导出…" if converting else
                "请先添加至少一个 .blf 文件" if not self.entries else
                "预览取数中…" if locked else "并行解码全部 BLF 并按选择导出结果（Ctrl+Enter）")
        self.btn_convert.setToolTip(hint)
        self.btn_parse.setEnabled(KERNEL_READY and has_input and not locked)
        self._act_rescan.setEnabled(KERNEL_READY and has_input and not locked)
        self.act_clear_dbc.setEnabled(not locked and not self._is_dbc_parsing() and bool(self.dbc_by_channel))
        has_selection = bool(self.build_selection()) if KERNEL_READY else False
        plot_ready = KERNEL_READY and bool(self.entries) and has_selection and not locked
        plot_hint = (KERNEL_MISSING_TEXT if not KERNEL_READY else
                     "请先添加至少一个 .blf 文件" if not self.entries else
                     "任务进行中…" if locked else
                     "请先勾选至少一个信号" if not has_selection else
                     "用抽稀后的 min/max 包络预览已勾选信号（不丢峰）")
        for action in (self.act_preview, self.act_export_html):
            action.setEnabled(plot_ready)
            action.setToolTip(plot_hint)
        for action in (self.act_save_config, self.act_load_config, self.act_delete_config,
                       self.act_import_config, self.act_export_config):
            action.setEnabled(not locked)
        # BLF 解析中同样允许添加/删除/清空 BLF，以及添加/拖入/解析 DBC；仅导出与预览构建期间锁定。
        for widget in (self.btn_remove_selected, self.btn_clear_files):
            widget.setEnabled(bool(self.entries) and not locked)
        if hasattr(self, "btn_blf_side_sort"):
            self.btn_blf_side_sort.setEnabled(bool(self.entries) and not locked)
        if hasattr(self, "btn_blf_side_clear"):
            self.btn_blf_side_clear.setEnabled(bool(self.entries) and not locked)
        self.act_add_blf.setEnabled(not locked)
        self.btn_add_blf_dashed.setEnabled(not locked)
        self.btn_blf_accordion_add.setEnabled(not locked)
        if hasattr(self, "btn_blf_empty_add"):
            self.btn_blf_empty_add.setEnabled(not locked)
        if hasattr(self, "preview_btn_add_dbc"):
            self.preview_btn_add_dbc.setEnabled(not locked)
        self.file_tree.set_drops_enabled(not locked)
        if hasattr(self, "blf_side_list"):
            self.blf_side_list.set_drops_enabled(not locked)
        if hasattr(self, "signal_view"):
            self.signal_view.set_drops_enabled(not locked)
        if hasattr(self, "btn_cancel_task"):
            self.btn_cancel_task.setVisible(busy)
            self.btn_cancel_task.setEnabled(busy)
        self._sync_parse_toggle_buttons()
        self._sync_blf_selection_buttons()
        self._sync_preview_start_state()

    def cancel_current_task(self) -> None:
        """中止当前运行中的扫描 / DBC 解析 / 转换 / 预览取数任务。"""
        cancelled_any = False
        for worker in (self.convert_worker, self.scan_worker, self.dbc_worker, self.plot_worker):
            if worker is not None and worker.isRunning():
                worker.cancel()
                cancelled_any = True
        if cancelled_any:
            self.btn_cancel_task.setEnabled(False)
            if hasattr(self, "preview_workspace") and hasattr(self.preview_workspace, "btn_cancel_preview"):
                self.preview_workspace.btn_cancel_preview.setEnabled(False)
                if self.plot_worker is not None and self.plot_worker.isRunning():
                    self.preview_workspace.set_preview_loading_progress(
                        max(0.05, self.progress_bar.value() / 100.0), "正在取消…"
                    )
            self.lbl_progress_status.setText("正在取消任务…")
            self._notify("正在取消任务，等待当前批次安全退出…")

    def _set_last_output(self, path: str | None, *, is_file: bool = False,
                         label: str = "打开输出目录") -> None:
        self._last_output_path = path
        self._last_output_is_file = bool(is_file)
        if hasattr(self, "btn_open_output"):
            visible = bool(path and os.path.exists(path))
            self.btn_open_output.setText(label)
            self.btn_open_output.setToolTip(str(path or ""))
            self.btn_open_output.setVisible(visible)

    def _open_last_output(self) -> None:
        target = self._last_output_path
        if not target or not os.path.exists(target):
            self._notify("目标路径已不存在", level="warning", toast=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target).resolve())))

    def start_convert(self, out_dir: str | None = None) -> None:
        """启动转换；``out_dir`` 为 ``None`` 时弹出目录选择框（自检传入临时目录跳过）。"""
        if not KERNEL_READY:
            if not self.quiet_dialogs:
                QMessageBox.warning(self, "内核未就绪", KERNEL_MISSING_TEXT)
            return
        selection = self.build_selection()
        if not self.entries or not selection:
            if not self.quiet_dialogs:
                QMessageBox.warning(self, "缺少输入或信号",
                                    "请先添加 .blf 文件，并在右侧勾选要导出的报文/信号。")
            return
        time_start_abs_s, time_end_abs_s = self._export_abs_time_range()
        if time_start_abs_s is not None and time_end_abs_s is not None:
            if time_end_abs_s <= time_start_abs_s:
                if not self.quiet_dialogs:
                    QMessageBox.warning(
                        self, "时间范围无效",
                        "截取结束绝对时间必须晚于起始绝对时间。"
                    )
                return
            time_start_s, time_end_s = None, None
        else:
            time_start_s, time_end_s = self._export_time_range()
            if (time_start_s is not None and time_end_s is not None
                    and time_end_s <= time_start_s):
                if not self.quiet_dialogs:
                    QMessageBox.warning(
                        self, "时间范围无效",
                        f"截取结束时间（{time_end_s:.3f} s）必须大于起始时间（{time_start_s:.3f} s）。"
                    )
                return
        computed_payloads: list[str] = [
            payload for _spec, payload in self._collect_export_computed_entries()
        ]
        if out_dir is None:
            first_src = self.entries[0].path if self.entries else None
            if hasattr(self, "export_out_dir"):
                out_dir = export_defaults.resolve_output_dir(
                    self.export_out_dir.rule(), self.export_out_dir.custom_dir(), first_src
                )
        if out_dir is None:
            default_out = self._pref_dir("last_out_dir", str(Path(self.entries[0].path).parent))
            out_dir = QFileDialog.getExistingDirectory(self, "选择输出目录", default_out)
        if not out_dir:
            return
        self._remember_dir("last_out_dir", out_dir)
        self._signal_history.record(self._selection_keys(selection), weight=1.0)
        config = {
            "blf_paths": [e.path for e in self.entries],
            "dbc_by_channel": self._merged_dbc_map(),
            "selected": selection,
            "split_by_message": bool(self.chk_split.isChecked()),
            "resample_hz": RESAMPLE_CHOICES[max(0, self.combo_resample.currentIndex())][1],
            "export_format": FORMAT_CHOICES[max(0, self.combo_format.currentIndex())][1],
            "out_dir": out_dir,
            "temp_dir": os.path.join(out_dir, ".fast_blf_tmp"),
            "excel_row_limit": 1_000_000,
            "memory_budget_mb": 1536,
            # Step 7c：时间列口径是 INTERFACE §1.1 的必填字段，不能漏。
            "time_format": TIME_FORMAT_CHOICES[max(0, self.combo_time_format.currentIndex())][1],
            # Step 14：填充方式与最大保持时长（0 → None）；不再写兼容字段 `ffill`。
            "fill_policy": self._fill_policy(),
            "ffill_max_gap_ms": self._fill_gap_ms(),
            # v1.0 / v1.1：可选时间范围截取（相对秒或绝对 Unix 秒，None 表示不限）。
            "time_start_s": time_start_s,
            "time_end_s": time_end_s,
            "time_start_abs_s": time_start_abs_s,
            "time_end_abs_s": time_end_abs_s,
            "decode_enum_text": bool(getattr(self, "chk_decode_enum_text", None) and self.chk_decode_enum_text.isChecked()),
            "computed_signals": computed_payloads or None,
            # Step 22：日志路径交给 Rust 侧写 phase 2 预检与 panic（窗口化 exe 必看）。
            "log_path": str(log_path()),
        }
        logger.info("convert start files=%d split=%s resample_hz=%s format=%s "
                    "time_format=%s fill=%s budget_mb=%s",
                    len(config["blf_paths"]), config["split_by_message"],
                    config["resample_hz"], config["export_format"],
                    config["time_format"], config["fill_policy"],
                    config["memory_budget_mb"])
        self.last_report = None
        self.last_error = None
        self._mark_all(STATUS_PARSING)
        self._begin_progress(selection)
        self.lbl_status.setText("任务已启动，正在并行解码…")
        self.convert_worker = Worker("convert", config=config, parent=self)
        self._spawn(self.convert_worker, self._on_convert_progress, self._on_convert_ok,
                    self._on_convert_failed, self._on_convert_thread_done)
        self._refresh_action_state()

    # ------------------------------------------------ 进度区（Step 7c） ----
    def _new_progress_state(self) -> dict:
        """进度区的一次任务状态（转换 / 扫描各一份，结束后保留最后一次结果）。"""
        return {
            "active": False, "finished": False, "busy": True, "phase": None, "stage": None,
            "done": 0, "total": 0, "file": None, "frames": 0, "value": None,
            "rate": 0.0, "rate_unit": "帧/s", "rate_file": None, "rate_frames": 0,
            "rate_at": 0.0, "started": 0.0, "done_files": set(), "bytes_done": 0,
            "bytes_total": 0, "est_total_frames": 0.0, "label_override": None,
            "meta_override": None,
            "done_exact": True, "phase1_complete": False,
        }

    def _set_progress_state(self, state: str) -> None:
        """给进度区两个标签打 ``state`` 动态属性（QSS 据此着色）并重刷样式。"""
        for widget in (self.lbl_progress_status, self.lbl_progress_meta):
            widget.setProperty("state", state)
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)

    def _progress_idle(self) -> None:
        """待命态：复位隐藏进度条与原地变形按钮。"""
        self._progress_timer.stop()
        self._pv = self._new_progress_state()
        self._set_last_output(None)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.lbl_progress_status.setText(PROGRESS_IDLE_TEXT)
        self.lbl_progress_status.setToolTip("")
        self.lbl_progress_meta.setText(PROGRESS_IDLE_META)
        self._set_progress_state("idle")
        if hasattr(self, "btn_convert"):
            self.btn_convert.set_idle("开始转换")

    def _begin_busy(self, text: str) -> None:
        """不确定态（busy）：解析信号等无 ``frames_done`` 的任务，进度条必须已经在动。"""
        self._progress_timer.stop()
        self._set_last_output(None)
        pv = self._new_progress_state()
        self._pv = pv
        pv["active"] = True
        pv["busy"] = True
        pv["started"] = time.monotonic()
        pv["label_override"] = text
        self._busy_pos = 0
        self._busy_step = 8
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._set_progress_state("working")
        self._render_progress()
        self._progress_timer.start()

    def _begin_determinate(self, text: str) -> None:
        """确定态（Step 13 A1）：解析信号按文件级 ``done/total`` 推进。"""
        self._progress_timer.stop()
        self._set_last_output(None)
        pv = self._new_progress_state()
        self._pv = pv
        pv["active"] = True
        pv["busy"] = True
        pv["started"] = time.monotonic()
        pv["label_override"] = text
        self._busy_pos = 0
        self._busy_step = 8
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._set_progress_state("working")
        self._render_progress()
        self._progress_timer.start()

    def _begin_progress(self, selection: dict) -> None:
        """进入转换工作态：重置状态机并把主转换按钮原地变形为进度条。"""
        self._progress_timer.stop()
        self._set_last_output(None)
        pv = self._new_progress_state()
        self._pv = pv
        pv["active"] = True
        pv["busy"] = True
        pv["phase"] = 1
        pv["stage"] = "decode"
        pv["started"] = time.monotonic()
        pv["bytes_total"] = sum(int(e.size) for e in self.entries)
        pv["est_total_frames"] = self._known_frames(selection)
        self._busy_pos = 0
        self._busy_step = 8
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._set_progress_state("working")
        if hasattr(self, "btn_convert"):
            self.btn_convert.set_progress(0.02, "转换中 0%")
        self._render_progress()
        self._progress_timer.start()

    def _known_frames(self, selection: dict) -> float:
        """从 ``scan`` 结果里取"被选中报文"的观测帧总数（用于文件内百分比/字节估算）。"""
        total = 0.0
        found = False
        for ch_key, info in (self.channel_summary or {}).items():
            messages = {str(m.get("name")): m for m in (info.get("messages") or [])}
            names = (list((selection or {}).get(str(ch_key), {}).keys())
                     if selection else list(messages.keys()))
            for name in names:
                msg = messages.get(str(name))
                if msg is None:
                    continue
                total += float(msg.get("frame_count") or 0)
                found = True
        return total if found else 0.0

    def _entry_size(self, path: str | None) -> int:
        """BLF 文件大小（列表里已知）；找不到返回 0。"""
        if not path:
            return 0
        entry = self.entry_by_path.get(path) or next(
            (e for e in self.entries if e.name == os.path.basename(str(path))), None)
        return int(entry.size) if entry is not None else 0

    def _current_file_fraction(self, frames: int) -> float | None:
        """当前文件的帧占比估算：``frames_done / (全局预期帧数 × 文件字节占比)``。"""
        pv = self._pv
        if frames <= 0 or pv["est_total_frames"] <= 0 or pv["bytes_total"] <= 0 or not pv["file"]:
            return None
        size = self._entry_size(str(pv["file"]))
        if size <= 0:
            return None
        expected = pv["est_total_frames"] * size / pv["bytes_total"]
        if expected <= 0:
            return None
        return max(0.0, min(0.99, frames / expected))

    def _progress_percent(self, phase: int, done: int, total: int, frames: int) -> int | None:
        """单条进度条的加权映射（Step 19 A1）。"""
        if total <= 0:
            return None
        if phase == 1:
            within = self._current_file_fraction(frames) or 0.0
            fraction = (done + within) / total
            fraction = max(0.0, min(1.0, fraction))
            raw = _PHASE1_SHARE * fraction
        else:
            fraction = max(0.0, min(1.0, done / total))
            raw = _PHASE1_SHARE + _PHASE2_SHARE * fraction
        raw = max(0.0, min(float(_PROGRESS_RUNNING_MAX), raw * 100.0))
        return int(round(raw))

    def _bytes_progress_text(self) -> str | None:
        """``412 MB / 1.2 GB``；含文件内估算或无法精确归属时前面加 ``≈``。"""
        pv = self._pv
        total = int(pv["bytes_total"])
        if total <= 0:
            return None
        if pv["phase1_complete"] or (pv["phase"] == 1 and pv["total"] > 0
                                     and pv["done"] >= pv["total"]):
            return f"{human_size(total)} / {human_size(total)}"
        within = self._current_file_fraction(int(pv["frames"]))
        if within is not None and pv["file"]:
            estimated = int(pv["bytes_done"] + self._entry_size(str(pv["file"])) * within)
            return f"≈ {human_size(min(total, estimated))} / {human_size(total)}"
        if pv["bytes_done"]:
            prefix = "" if pv["done_exact"] else "≈ "
            return f"{prefix}{human_size(int(pv['bytes_done']))} / {human_size(total)}"
        return f"≈ 0 B / {human_size(total)}"

    def _update_rate(self, file_path, frames: int, now: float) -> None:
        """速率 = ``frames_done`` 差值 / 回调间隔（GUI 侧按 ``time.monotonic`` 算）。"""
        pv = self._pv
        path = str(file_path) if file_path else None
        if path != pv["rate_file"]:
            pv["rate_file"] = path
            pv["rate_frames"] = frames
            pv["rate_at"] = now
            pv["rate"] = 0.0
            return
        interval = now - pv["rate_at"]
        if interval < 0.4:
            return
        delta = frames - pv["rate_frames"]
        if delta < 0:
            pv["rate_frames"] = frames
            pv["rate_at"] = now
            return
        rate = delta / interval
        pv["rate_frames"] = frames
        pv["rate_at"] = now
        if pv["est_total_frames"] > 0 and pv["bytes_total"] > 0:
            bytes_per_frame = pv["bytes_total"] / pv["est_total_frames"]
            pv["rate"] = rate * bytes_per_frame / 1_000_000.0
            pv["rate_unit"] = "MB/s"
        else:
            pv["rate"] = rate
            pv["rate_unit"] = "帧/s"

    def _rate_text(self) -> str:
        pv = self._pv
        if pv["rate"] <= 0:
            return ""
        if pv["rate_unit"] == "MB/s":
            return f"≈ {pv['rate']:.0f} MB/s"
        return f"{pv['rate']:,.0f} 帧/s"

    def _render_progress(self) -> None:
        """把状态机同步到隐藏镜像控件，并实时镜像到 ProgressButton。"""
        pv = self._pv
        if not pv["active"]:
            return
        if pv["label_override"]:
            status = str(pv["label_override"])
        else:
            elapsed = (time.monotonic() - pv["started"]) if pv["started"] else 0.0
            parts: list[str] = []
            if pv["phase"]:
                parts.append(_PHASE_HEADINGS.get(int(pv["phase"]),
                                                 f"阶段 {int(pv['phase'])}/2"))
            else:
                parts.append(PHASE_STAGE_LABELS.get(str(pv["stage"] or ""), "处理中"))
            if pv["total"] > 0:
                parts.append(f"{pv['done']}/{pv['total']} 文件")
            if pv["file"]:
                parts.append(os.path.basename(str(pv["file"])))
            parts.append(f"已 {int(pv['frames']):,} 帧")
            rate = self._rate_text()
            if rate:
                parts.append(rate)
            parts.append(f"已用 {fmt_duration(elapsed)}")
            status = " · ".join(parts)
        self.lbl_progress_status.setText(status)
        self.lbl_progress_status.setToolTip(status)
        percent = pv["value"]
        if pv.get("meta_override"):
            self.lbl_progress_meta.setText(str(pv["meta_override"]))
        else:
            percent_text = f"{percent}%" if percent is not None else "—"
            bytes_text = self._bytes_progress_text()
            self.lbl_progress_meta.setText(f"{percent_text} · {bytes_text}" if bytes_text
                                           else percent_text)
        if percent is not None and not pv["busy"]:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(max(self.progress_bar.value(), int(percent)))
        if (self.convert_worker is not None and self.convert_worker.isRunning()
                and hasattr(self, "btn_convert")):
            cur = self.progress_bar.value()
            self.btn_convert.set_progress(cur / 100.0, f"转换中 {cur}%")
        if (self.plot_worker is not None and self.plot_worker.isRunning()
                and self._plot_action == "preview_static"
                and hasattr(self, "preview_workspace")):
            cur = max(5, min(95, self.progress_bar.value()))
            self.preview_workspace.set_preview_loading_progress(
                cur / 100.0, f"解码中 {cur}%"
            )

    def _on_progress_tick(self) -> None:
        """200ms 心跳：busy 时推进进度条，并刷新已用时长。"""
        pv = self._pv
        if not pv["active"] or pv["finished"]:
            return
        if pv["busy"] or pv["value"] is None:
            self._busy_pos += self._busy_step
            if self._busy_pos >= _BUSY_SWEEP_MAX:
                self._busy_pos = _BUSY_SWEEP_MAX
                self._busy_step = -abs(self._busy_step)
            elif self._busy_pos <= 0:
                self._busy_pos = 0
                self._busy_step = abs(self._busy_step)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(self._busy_pos)
        self._render_progress()

    def _on_convert_progress(self, payload: dict) -> None:
        """进度回调（已转发回主线程）：刷新进度状态与文件状态 → 原样记录 payload。"""
        now = time.monotonic()
        phase = int(payload.get("phase", 1) or 1)
        stage = str(payload.get("stage") or "")
        done = int(payload.get("done", 0) or 0)
        total = int(payload.get("total", 0) or 0)
        frames = int(payload.get("frames_done", 0) or 0)
        file_path = payload.get("file")
        pv = self._pv
        pv["active"] = True
        pv["finished"] = False
        pv["label_override"] = None
        if file_path:
            pv["file"] = str(file_path)
        previous_done = pv["done"]
        if phase == 1 and total > 0 and done > previous_done:
            if done - previous_done == 1 and pv["file"]:
                pv["done_files"].add(str(pv["file"]))
            else:
                pv["done_exact"] = False
        if phase == 1 and total > 0 and done >= total:
            pv["phase1_complete"] = True
        pv["phase"], pv["stage"], pv["done"], pv["total"], pv["frames"] = \
            phase, stage, done, total, frames
        if pv["phase1_complete"]:
            pv["bytes_done"] = pv["bytes_total"]
        elif pv["done_exact"]:
            pv["bytes_done"] = sum(self._entry_size(p) for p in pv["done_files"])
        else:
            pv["bytes_done"] = int(pv["bytes_total"] * done / max(1, total))
        self._update_rate(file_path, frames, now)
        pv["busy"] = total <= 0
        pv["value"] = self._progress_percent(phase, done, total, frames)
        self._render_progress()
        if self.progress_hook is not None:
            self.progress_hook(dict(payload))
        label = str(payload.get("message")
                    or PHASE_FALLBACK.get(stage, "处理中"))
        if total > 0 and "(" not in label:
            label = f"{label} ({done}/{total})"
        heading = _PHASE_HEADINGS.get(phase) or f"阶段 {phase}/2"
        self.lbl_status.setText(f"{heading}：{label}")
        if file_path:
            self._set_file_status(str(file_path), STATUS_PARSING)
        if phase == 2 or stage in ("merge", "export"):
            for entry in self.entries:
                if entry.status == STATUS_PARSING:
                    entry.apply_status(STATUS_MERGING)

    def _finish_progress_ok(self, report: dict) -> None:
        """成功：进度条满格 + 按钮变绿为「打开输出目录」+ Toast 提示。"""
        self._progress_timer.stop()
        pv = self._pv
        pv["active"] = True
        pv["finished"] = True
        pv["busy"] = False
        pv["value"] = 100
        pv["label_override"] = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        tables = report.get("tables") or []
        elapsed = float(report.get("elapsed_s", 0.0) or 0.0)
        paths = [str(t.get("path", "")) for t in tables if t.get("path")]
        out_dir = os.path.dirname(paths[0]) if paths else None
        out_display = paths[0] if paths and len(set(paths)) == 1 else (out_dir or "（无输出）")
        text = (f"✓ 完成：{len(tables)} 张表 · 用时 {fmt_duration(elapsed)} · "
                f"输出：{out_display}")
        if report.get("downgraded"):
            text += "（Excel 超限，已自动降级为 CSV，数据未截断）"
        self.lbl_progress_status.setText(text)
        self.lbl_progress_status.setToolTip(f"{text}\n{report.get('downgrade_reason') or ''}".strip())
        self.lbl_progress_meta.setText(f"100% · {human_size(int(pv['bytes_total']))}"
                                       if pv["bytes_total"] else "100%")
        self._set_progress_state("success")
        self._set_last_output(out_dir, is_file=False, label="打开输出目录")
        if hasattr(self, "btn_convert"):
            self.btn_convert.set_done("打开输出目录", auto_reset_ms=10_000)
        self._notify(
            f"转换完成：{len(tables)} 张表 · 用时 {fmt_duration(elapsed)}",
            level="success",
            toast=True,
            action_text="打开目录" if out_dir else "",
            on_action=self._open_last_output if out_dir else None,
            duration_ms=5500,
        )

    def _finish_progress_failed(self, message: str) -> None:
        """失败：写回兼容错误态、按钮回待命并弹出 ToastBanner 红字提示（不弹窗）。"""
        self._progress_timer.stop()
        self._set_last_output(None)
        pv = self._pv
        pv["active"] = True
        pv["finished"] = True
        pv["busy"] = False
        pv["value"] = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        text = f"✗ {message}"
        if "BAD_TIME_HEADER" in message:
            text += ("｜文件头缺少有效墙钟时间：请改用「相对时间（秒/毫秒）」"
                     "或「Unix 时间戳（秒）」")
        self.lbl_progress_status.setText(text)
        self.lbl_progress_status.setToolTip(text)
        self.lbl_progress_meta.setText("失败")
        self._set_progress_state("error")
        if hasattr(self, "btn_convert"):
            self.btn_convert.set_idle("开始转换")
        self._notify(text, level="error", toast=True, duration_ms=6500)

    def _set_file_status(self, file_path: str, status: str) -> None:
        entry = self.entry_by_path.get(file_path) or next(
            (e for e in self.entries if e.name == os.path.basename(file_path)), None)
        if entry is not None and entry.status != status:
            entry.apply_status(status)

    def _on_convert_ok(self, report: dict) -> None:
        """成功回调：精确按 report['errors'] 标红失败文件，其余标完成。"""
        self.last_report = report
        errors, warnings = report.get("errors") or [], report.get("warnings") or []
        failed_map: dict[str, str] = {}
        for err_item in errors:
            if not isinstance(err_item, dict):
                continue
            fpath = str(err_item.get("file") or "")
            detail = f"{err_item.get('code', '')} {err_item.get('message', '')}".strip() or "处理失败"
            if fpath:
                failed_map[fpath] = detail
                failed_map[os.path.basename(fpath)] = detail
        for entry in self.entries:
            err_msg = failed_map.get(entry.path) or failed_map.get(entry.name)
            if err_msg is not None:
                entry.apply_status(STATUS_FAILED, err_msg)
            elif entry.status in (STATUS_PARSING, STATUS_MERGING):
                entry.apply_status(STATUS_DONE)
        tables, rows = report.get("tables") or [], int(report.get("total_rows", 0) or 0)
        elapsed, fmt_used = float(report.get("elapsed_s", 0.0) or 0.0), report.get("format_used", "")
        self._finish_progress_ok(report)
        self.lbl_status.setText(f"完成：{len(tables)} 个子表 / {rows:,} 行 / {elapsed:.1f}s")
        logger.info("convert done ok=True rows=%d tables=%d warnings=%d elapsed_s=%.2f",
                    rows, len(tables), len(warnings), elapsed)
        if report.get("downgraded") and not self.quiet_dialogs:
            paths = [str(t.get("path", "")) for t in tables if t.get("path")]
            out_display = paths[0] if paths and len(set(paths)) == 1 else (
                os.path.dirname(paths[0]) if paths else "（无输出）")
            reason = str(report.get("downgrade_reason") or "Excel 行数超过上限，已自动降级为 CSV。")
            QMessageBox.warning(
                self, "已自动降级为 CSV",
                f"Excel 单表行数超过上限，已自动降级为 CSV 输出，数据未截断。\n\n"
                f"原因：{reason}\n\n实际输出格式：{fmt_used}\n"
                f"子表数量：{len(tables)}\n总行数：{rows:,}\n耗时：{elapsed:.1f} 秒\n"
                f"输出位置：{out_display}")
        for line in warnings:
            logger.warning("[fast_blf_core] 警告：%s", line)
        if errors:
            first = errors[0]
            self._notify(
                f"有 {len(errors)} 个文件失败：{os.path.basename(str(first.get('file', '')))} "
                f"{first.get('code', '')} {first.get('message', '')}",
                level="warning", toast=True, duration_ms=6000)
        self._alert_if_background()

    def _on_convert_failed(self, message: str) -> None:
        """失败/取消回调：取消回待命，失败发红字 ToastBanner（不弹窗）。"""
        cancelled = getattr(self.convert_worker, "error_code", None) == "CANCELLED"
        if cancelled:
            self.last_error = None
            for entry in self.entries:
                if entry.status in (STATUS_PARSING, STATUS_MERGING):
                    entry.apply_status(STATUS_PENDING)
            self._progress_idle()
            self._notify("已取消转换任务", level="info", toast=True)
            return
        self.last_error = message
        for entry in self.entries:
            if entry.status in (STATUS_PARSING, STATUS_MERGING, STATUS_PENDING):
                entry.apply_status(STATUS_FAILED, message)
        self._finish_progress_failed(message)
        self.lbl_status.setText(f"转换失败：{message}")
        logger.error("[fast_blf_core] 转换失败：%s（code=%s）", message,
                     getattr(self.convert_worker, "error_code", None))

    def _on_convert_thread_done(self) -> None:
        worker = self.convert_worker
        self.convert_worker = None
        if worker is not None:
            worker.deleteLater()
        if not self._pv.get("finished"):
            self._progress_idle()
        self._refresh_action_state()

    # ------------------------------------------- 嵌入波形预览 / HTML 报告 ----
    def _current_time_format(self) -> str:
        """界面「时间列格式」下拉的当前口径（预览 / 报告与导出口径一致）。"""
        index = max(0, self.combo_time_format.currentIndex())
        return TIME_FORMAT_CHOICES[index][1]

    def _merged_dbc_map(self) -> dict[int, str]:
        """``self.dbc_by_channel`` 与树里实际绑定的并集（互为兜底）。"""
        merged = {int(k): str(v) for k, v in self.dbc_by_channel.items()}
        merged.update(self._collect_dbc_by_channel())
        return merged

    def _series_config(self, selection: dict, time_format: str,
                       buckets: int = 2000) -> dict:
        """构造 ``series_for_plot`` 的 config（§1.3：在 convert config 之上多 ``buckets``）。"""
        return {
            "blf_paths": [entry.path for entry in self.entries],
            "dbc_by_channel": self._merged_dbc_map(),
            "selected": selection,
            "time_format": time_format,
            "buckets": int(buckets),
            "log_path": str(log_path()),
        }

    def _plot_guard(self) -> tuple[bool, dict]:
        """预览 / 导出的前置检查：不满足时静默反馈（不弹窗），返回 ``(是否继续, selection)``。"""
        if not KERNEL_READY:
            self._notify(KERNEL_MISSING_TEXT, level="warning", toast=True)
            return False, {}
        if not self.entries:
            self._notify("请先添加至少一个 .blf 文件", level="warning", toast=True)
            return False, {}
        selection = self.build_selection()
        if not selection:
            self._notify("请先勾选至少一个信号", level="warning", toast=True)
            return False, {}
        return True, selection

    def start_plot_preview(
        self,
        selection: dict | None = None,
        *,
        preferred_visible: list[str] | None = None,
    ) -> None:
        """在 Worker 线程打开 ``PlotSession``，载入主窗口嵌入的 PreviewWorkspace 并切至预览模式。"""
        if self.plot_worker is not None and self.plot_worker.isRunning():
            self._notify("取数进行中，请稍候…")
            return
        allowed, current = self._plot_guard()
        if not allowed:
            return
        if selection is None and (
            len(self._view_tabs) > 1
            or (hasattr(self, "preview_workspace") and self.preview_workspace.computed_specs())
        ):
            union_sel = self._union_selection_across_tabs()
            effective_sel = union_sel or current
            self._active_tab_keys_for_open = list(self._selected_order) or self._selection_keys(current)
        else:
            effective_sel = selection or current
            self._active_tab_keys_for_open = None
        selected_keys = self._selection_keys(effective_sel)
        if (not self.quiet_dialogs and selection is None
                and preferred_visible is None and len(selected_keys) > 50):
            answer = QMessageBox.question(
                self,
                "确认加载大量信号",
                f"当前已勾选 {len(selected_keys)} 个信号。\n\n"
                "一次性建缓存与解码大量信号可能耗时较长或占用较多内存；"
                "建议先在左侧「已选信号」栏精简后再预览。\n\n"
                "确定继续加载这批信号吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._plot_selection = effective_sel
        self._signal_history.record(selected_keys, weight=1.2)
        self._plot_action = "preview"
        self._plot_out_path = None
        self._plot_time_format = self._current_time_format()
        if preferred_visible is not None:
            self._plot_preferred_visible = list(dict.fromkeys(str(k) for k in preferred_visible if k))
        else:
            self._plot_preferred_visible = None
            self._pending_eye_key = None
        if self._workspace_mode != "preview":
            self.switch_workspace("preview", animate=True)
        if not self._sidebar_pinned and self._preview_sidebar_open:
            self._set_preview_sidebar_open(False, animate=True)

        # 智能增量刷新：若已有活跃会话且 BLF / DBC / 缓存配置均未变，直接复用 PlotSession
        # 仅对新增/移除信号增量加载，避免重复解析 DBC、重建金字塔或与旧后台预取抢 KeyLock
        ws = getattr(self, "preview_workspace", None)
        cur_cfg = self._preview_session_config(effective_sel, self._plot_time_format)
        last_cfg = getattr(self, "_last_preview_config", None) or {}
        same_source = bool(
            ws is not None
            and ws._session is not None  # noqa: SLF001
            and last_cfg
            and list(last_cfg.get("blf_paths") or []) == list(cur_cfg.get("blf_paths") or [])
            and dict(last_cfg.get("dbc_by_channel") or {}) == dict(cur_cfg.get("dbc_by_channel") or [])
            and str(last_cfg.get("cache_dir") or "") == str(cur_cfg.get("cache_dir") or "")
            and int(last_cfg.get("cache_budget_mb") or 0) == int(cur_cfg.get("cache_budget_mb") or 0)
        )
        if same_source:
            active_keys = (
                list(self._active_tab_keys_for_open)
                if self._active_tab_keys_for_open
                else (list(self._selected_order) or self._selection_keys(current) or selected_keys)
            )
            active_set = set(active_keys)
            ordered_selected = [k for k in self._selected_order if k in active_set]
            for k in active_keys:
                if k not in ordered_selected:
                    ordered_selected.append(k)
            refresh_pref_vis = self._plot_preferred_visible
            if refresh_pref_vis is None:
                old_canvas_keys = set(ws.canvas.keys())
                old_vis_keys = set(ws.visible_keys())
                # 保留已有曲线的显隐状态；仅对本次新增勾选的信号遵循预加载可见性（避免刷新时把隐藏曲线全部强行翻开）
                computed_vis: list[str] = []
                for k in ordered_selected:
                    if k in old_canvas_keys:
                        if k in old_vis_keys:
                            computed_vis.append(k)
                    elif self._pre_load_visible.get(k, True):
                        computed_vis.append(k)
                if computed_vis or old_vis_keys:
                    refresh_pref_vis = computed_vis
            if ws.sync_selected_keys_incremental(
                effective_sel, ordered_selected, preferred_visible=refresh_pref_vis
            ):
                self._last_preview_config = cur_cfg
                self._plot_preferred_visible = None
                self._pending_eye_key = None
                self._active_tab_keys_for_open = None
                self._sync_selected_panel()
                self._notify(f"已增量刷新预览（{len(ordered_selected)} 个信号）")
                return

        # 若需要重建会话，先关闭旧会话以立刻中止可能正在持 KeyLock 的旧后台预取线程
        if ws is not None and ws._session is not None:  # noqa: SLF001
            ws._release_previous_session()  # noqa: SLF001
        self._launch_preview_session_worker()

    def _close_preview_window(self) -> None:
        """清空嵌入预览工作区的当前会话（释放 PlotSession 句柄）。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None:
            return
        try:
            if ws.has_data() and getattr(ws, "_error_code", None) is None:
                self._preview_view_settings = ws.plot_settings()
            ws.clear_session()
        except RuntimeError:
            pass
        self._sync_selected_panel()

    @staticmethod
    def _selection_keys(selection: dict | None) -> list[str]:
        """把 ``selected`` 按用户勾选顺序展开成 ``ch{ch}/{msg}/{sig}`` 列表。"""
        keys: list[str] = []
        for channel, messages in (selection or {}).items():
            if not isinstance(messages, dict):
                continue
            for message, signals in messages.items():
                for signal in (signals or []):
                    keys.append(f"ch{channel}/{message}/{signal}")
        return list(dict.fromkeys(keys))

    def _preview_session_config(self, selection: dict, time_format: str) -> dict:
        """``open_plot_session`` 的 config（§1.4）。"""
        cache_dir = (Path(self.preview_cache_dir).expanduser() if self.preview_cache_dir
                     else Path(tempfile.gettempdir()) / "fblf_preview_cache")
        return {
            "blf_paths": [entry.path for entry in self.entries],
            "dbc_by_channel": self._merged_dbc_map(),
            "selected": selection,
            "time_format": time_format,
            "temp_dir": tempfile.gettempdir(),
            "cache_dir": str(cache_dir),
            "cache_budget_mb": int(self.preview_cache_budget_mb),
            "log_path": str(log_path()),
        }

    def _launch_preview_session_worker(self) -> None:
        """A4：打开会话在 Worker 线程里做，带确定进度（progress_cb）。"""
        selection = self._plot_selection or {}
        time_format = self._plot_time_format or self._current_time_format()
        config = self._preview_session_config(selection, time_format)
        selected_keys = self._selection_keys(selection)
        selected_set = set(selected_keys)
        # 外部台架信号（ext/…）不在 BLF→DBC selection 里，但已勾选的外部信号
        # 必须继续作为首屏可见候选，避免导入 BLF 重建会话后外部曲线消失。
        selected_set.update(
            k for k in (getattr(self, "_checked_keys_cache", None) or set())
            if external_signal_tree.is_external_key(k)
        )
        tab_scope = self._active_tab_keys_for_open
        if tab_scope:
            ordered_selected = [k for k in tab_scope if k in selected_set]
        else:
            ordered_selected = [k for k in self._selected_order if k in selected_set]
            for k in selected_keys:
                if k not in ordered_selected:
                    ordered_selected.append(k)
        if self._plot_preferred_visible is not None:
            initial_keys = [k for k in self._plot_preferred_visible if k in selected_set]
        else:
            pre_vis = [k for k in ordered_selected if self._pre_load_visible.get(k, False)]
            initial_keys = pre_vis if pre_vis else ordered_selected[:WORKSPACE_DEFAULT_MAX_VISIBLE]
        # 流式提前预览：边建大容量磁盘缓存边向画布推送首屏信号的降采样曲线
        # （ext/… 外部信号此刻尚未载入会话，不能交给 Rust 侧校验）
        config["preview_keys"] = [
            k for k in initial_keys if not external_signal_tree.is_external_key(k)
        ][:WORKSPACE_DEFAULT_MAX_VISIBLE]
        self._preview_saved_statuses = {
            e.path: (STATUS_PENDING if e.status == STATUS_PARSING else e.status)
            for e in self.entries
        }
        self._begin_determinate("正在打开预览会话（缓存命中则秒开）…")
        self._notify("正在准备预览帧缓存…")
        if hasattr(self, "preview_workspace"):
            self.preview_workspace.set_preview_loading_progress(0.02, "加载中…")
        self.plot_worker = Worker("session", config=config,
                                  initial_keys=initial_keys, parent=self)
        self._spawn(self.plot_worker, self._on_plot_progress,
                    self._on_plot_ok, self._on_plot_failed, self._on_plot_thread_done)
        self._refresh_action_state()

    def start_export_html(self, selection: dict | None = None) -> None:
        """导出离线自包含 HTML 报告：先选落盘文件，再在 Worker 线程取数并渲染。"""
        if self.plot_worker is not None and self.plot_worker.isRunning():
            self._notify("取数进行中，请稍候…")
            return
        allowed, current = self._plot_guard()
        if not allowed:
            return
        selection = selection or current
        default_dir = self._pref_dir(
            "last_out_dir",
            str(Path(self.entries[0].path).parent) if self.entries else str(Path.cwd()),
        )
        default_name = report_builder.default_report_name()
        if self.quiet_dialogs:
            target = str(Path(tempfile.mkdtemp(prefix="fblf_report_")) / default_name)
        else:
            target, _filter = QFileDialog.getSaveFileName(
                self, "导出离线 HTML 报告", str(Path(default_dir) / default_name),
                "HTML 报告 (*.html);;所有文件 (*)")
        if not target:
            self._notify("已取消导出 HTML 报告")
            return
        if not target.lower().endswith(".html"):
            target += ".html"
        self._remember_dir("last_out_dir", target)
        self._plot_selection = selection
        self._plot_action = "export"
        self._plot_out_path = target
        self._plot_time_format = self._current_time_format()
        self._launch_export_html_worker()

    def _launch_export_html_worker(self) -> None:
        """在后台 Worker 中完成抽稀与 HTML 渲染落盘。"""
        time_format = self._plot_time_format or self._current_time_format()
        config = self._series_config(self._plot_selection or {}, time_format, 2000)
        meta = self._collect_plot_meta(time_format)
        self._begin_busy("正在生成离线 HTML 报告…")
        self._notify("正在后台抽稀并渲染离线 HTML 报告…")
        headless = self.quiet_dialogs or QApplication.platformName() == "offscreen"
        self._html_export_dialog = ExportProgressDialog("导出离线交互报告 (HTML)", parent=self)
        self._html_export_dialog.set_busy("正在抽稀采样数据并生成 HTML…", str(self._plot_out_path or ""))
        if not headless:
            self._html_export_dialog.show()
        self.plot_worker = Worker(
            "export_html",
            config=config,
            report_meta=meta,
            report_out_path=self._plot_out_path,
            parent=self,
        )
        self._html_export_dialog.cancel_requested.connect(self.plot_worker.cancel)
        self._spawn(self.plot_worker, self._on_plot_progress,
                    self._on_plot_ok, self._on_plot_failed, self._on_plot_thread_done)
        self._refresh_action_state()

    def _launch_series_worker(self) -> None:
        """``series_for_plot`` 的一次性取数 Worker（不建缓存的降级预览）。"""
        buckets = 2000
        if self._plot_action == "preview_static" and hasattr(self, "preview_workspace"):
            try:
                buckets = self.preview_workspace.canvas.waveform_pixel_budget()
            except RuntimeError:
                buckets = 2000
        config = self._series_config(self._plot_selection or {}, self._plot_time_format
                                     or self._current_time_format(), buckets)
        self._begin_busy("正在解码并抽稀（min/max 包络）…")
        if hasattr(self, "preview_workspace"):
            self.preview_workspace.set_preview_loading_progress(0.05, "无缓存加载中…")
        self._notify("正在准备画图数据…")
        self.plot_worker = Worker("series", config=config, parent=self)
        self._spawn(self.plot_worker, self._on_plot_progress,
                    self._on_plot_ok, self._on_plot_failed, self._on_plot_thread_done)
        self._refresh_action_state()

    def _on_plot_progress(self, payload: dict) -> None:
        if self._plot_action == "preview":
            self._on_preview_progress(payload)
            return
        label = str(payload.get("message") or "正在抽稀…")
        self.lbl_progress_status.setText(f"正在准备画图数据… {label}")
        dlg = getattr(self, "_html_export_dialog", None)
        if dlg is not None and self._plot_action == "export":
            dlg.set_busy(label, str(self._plot_out_path or ""))

    def _on_preview_progress(self, payload: dict) -> None:
        """A4 / §2：``open_plot_session`` 的 progress_cb → 字节级平滑确定进度 + 排序/建索引阶段反馈。"""
        stage = str(payload.get("stage") or "cache")
        done = int(payload.get("done") or 0)
        total = int(payload.get("total") or 0)
        frames = int(payload.get("frames_done") or 0)
        bytes_done = int(payload.get("bytes_done") or 0)
        bytes_total = int(payload.get("bytes_total") or 0)
        file_path = payload.get("file")
        pv = self._pv
        pv["active"] = True
        pv["busy"] = False
        pv["finished"] = False
        pv["done"], pv["total"], pv["frames"] = done, total, frames
        if file_path:
            pv["file"] = str(file_path)

        if stage == "pyramid":
            value = max(self.progress_bar.value(), 95)
            btn_text = f"建立索引 {value}%"
            status_text = str(payload.get("message") or "正在建立曲线索引…")
        elif stage == "sort":
            sub_frac = (done / total) if total > 0 else 0.5
            value = max(self.progress_bar.value(), int(round(88 + 6 * min(1.0, sub_frac))))
            btn_text = f"排序缓存 {value}%"
            status_text = str(payload.get("message") or "正在排序缓存段…")
        else:
            if bytes_total > 0:
                frac = min(1.0, bytes_done / bytes_total)
                value = int(round(88.0 * frac))
                if total > 0 and done >= total:
                    value = 88
                btn_text = f"缓存 {value}% ({human_size(bytes_done)}/{human_size(bytes_total)})"
                status_text = f"准备预览缓存… {value}%（{human_size(bytes_done)}/{human_size(bytes_total)}）"
            elif total > 0:
                frac = min(1.0, done / total)
                value = int(round(88.0 * frac))
                btn_text = f"缓存 {value}%"
                status_text = f"准备预览缓存… ({done}/{total})"
            else:
                value = max(self.progress_bar.value(), 2)
                btn_text = f"加载中 {value}%"
                status_text = "准备预览缓存…"

        value = max(self.progress_bar.value(), max(0, min(99, value)))
        pv["value"] = value
        name = os.path.basename(str(file_path)) if file_path else ""
        pv["label_override"] = f"准备预览缓存 · {name}" if name else status_text
        pv["meta_override"] = (
            f"{human_size(bytes_done)}/{human_size(bytes_total)} · {frames:,} 帧"
            if bytes_total > 0 else f"文件 {done}/{total} · 已扫 {frames:,} 帧"
        )
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(value)
        self._render_progress()
        if hasattr(self, "preview_workspace"):
            self.preview_workspace.set_preview_loading_progress(value / 100.0, btn_text)
            partial = payload.get("partial_preview")
            if stage == "preview_chunk" and isinstance(partial, dict):
                live_msg = (
                    f"后台加载中 {value}%（{human_size(bytes_done)}/{human_size(bytes_total)}）· 曲线已提前显示并实时更新"
                    if bytes_total > 0
                    else f"后台加载中 {value}% · 曲线已提前显示并实时更新"
                )
                self.preview_workspace.update_streaming_preview(partial, notice_text=live_msg)
        self._notify(status_text)
        if file_path and stage == "cache":
            entry = self.entry_by_path.get(str(file_path)) or next(
                (e for e in self.entries if e.name == os.path.basename(str(file_path))), None)
            if entry is not None and entry.path not in self._preview_saved_statuses:
                self._preview_saved_statuses[entry.path] = (
                    STATUS_PENDING if entry.status == STATUS_PARSING else entry.status
                )
            self._set_file_status(str(file_path), STATUS_PARSING)

    def _restore_preview_file_statuses(self) -> None:
        """预览缓存构建结束 / 失败 / 取消时，把临时标记为 STATUS_PARSING 的文件恢复原状态。"""
        saved = self._preview_saved_statuses
        self._preview_saved_statuses = {}
        for entry in self.entries:
            if entry.status != STATUS_PARSING:
                continue
            prev = saved.get(entry.path)
            if prev and prev != STATUS_PARSING:
                entry.apply_status(prev)
            else:
                entry.apply_status(STATUS_PENDING)

    def _finish_plot_ok(self, text: str) -> None:
        self._progress_timer.stop()
        pv = self._pv
        pv["active"] = True
        pv["finished"] = True
        pv["busy"] = False
        pv["value"] = 100
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.lbl_progress_status.setText(text)
        self.lbl_progress_status.setToolTip(text)
        self.lbl_progress_meta.setText("100%")
        self._set_progress_state("success")

    def _finish_plot_failed(self, message: str) -> None:
        self._progress_timer.stop()
        pv = self._pv
        pv["active"] = True
        pv["finished"] = True
        pv["busy"] = False
        pv["value"] = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        text = f"✗ {message}"
        self.lbl_progress_status.setText(text)
        self.lbl_progress_status.setToolTip(text)
        self.lbl_progress_meta.setText("失败")
        self._set_progress_state("error")
        self._notify(f"画图 / 报告失败：{message}", level="error", toast=True, duration_ms=6000)
        logger.error("[fast_blf_core] 画图 / 报告失败：%s", message)

    def _collect_plot_meta(self, time_format: str) -> dict:
        """HTML 报告需要的界面上下文（文件清单 / DBC 绑定 / 版本 / 生成时间）。"""
        files = [{"path": entry.path, "size": entry.size,
                  "ok": entry.status != STATUS_FAILED, "error": entry.error}
                 for entry in self.entries]
        return {
            "title": "Fast BLF Converter · 数据预览报告",
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "version": core.version() if KERNEL_READY else "—",
            "theme": theme_tokens.get_mode(),
            "files": files,
            "dbc_by_channel": self._merged_dbc_map(),
            "channel_summary": dict(self.channel_summary or {}),
            "time_format": time_format,
            "annotations": (
                self.annotation_store.to_report()
                if hasattr(self, "annotation_store") else []
            ),
        }

    def _on_plot_ok(self, report: dict) -> None:
        if self._closing:
            if isinstance(report, dict) and report.get("session") is not None:
                try:
                    report["session"].close()
                except Exception:  # noqa: BLE001
                    pass
            return
        action = self._plot_action
        if action == "preview":
            self._restore_preview_file_statuses()
        if (isinstance(report, dict) and report.get("session") is not None
                and action != "preview"):
            try:
                report["session"].close()
            except Exception:  # noqa: BLE001
                pass
            self._progress_idle()
            return
        if action == "preview":
            if isinstance(report, dict) and report.get("session") is not None:
                self._open_preview_session(report)
                self._alert_if_background()
            else:
                self._finish_plot_failed("打开预览会话失败：内核返回为空")
            return
        if action == "export":
            dlg = getattr(self, "_html_export_dialog", None)
            self._html_export_dialog = None
            if not isinstance(report, dict) or not report.get("ok"):
                err_msg = str((report or {}).get("error") or "报告生成失败")
                if dlg is not None:
                    dlg.mark_failed(err_msg)
                self._finish_plot_failed(err_msg)
                return
            out_file = str(report.get("path") or self._plot_out_path or "")
            size_text = human_size(int(report.get("bytes") or 0))
            if dlg is not None:
                dlg.mark_done(out_file, f"离线 HTML 报告导出完成（{size_text}）")
                if self.quiet_dialogs or QApplication.platformName() == "offscreen":
                    dlg.close()
            self._finish_plot_ok(
                f"✓ 报告已导出：{os.path.basename(out_file)}（{size_text}）")
            self._set_last_output(out_file, is_file=True, label="打开报告")
            self._notify(
                f"报告已导出：{os.path.basename(out_file)}（{size_text}）",
                level="success",
                toast=True,
                action_text="打开报告",
                on_action=self._open_last_output,
                duration_ms=5500,
            )
            self._alert_if_background()
            return
        if not isinstance(report, dict) or not report.get("ok"):
            self._finish_plot_failed("取数失败：内核返回 ok=False")
            return
        if action == "preview_static":
            self._open_static_preview(report)
        else:
            self._progress_idle()

    def _on_plot_failed(self, message: str) -> None:
        if self._closing:
            return
        dlg = getattr(self, "_html_export_dialog", None)
        if dlg is not None and self._plot_action == "export":
            self._html_export_dialog = None
            dlg.mark_failed(str(message))
            if self.quiet_dialogs or QApplication.platformName() == "offscreen":
                dlg.close()
        if self._plot_action == "preview":
            self._restore_preview_file_statuses()
        if getattr(self.plot_worker, "error_code", None) == "CANCELLED":
            self._progress_idle()
            self._notify("已取消任务")
            return
        if self._plot_action == "preview" and (
                "CACHE_BUDGET_EXCEEDED" in str(message)
                or getattr(self.plot_worker, "error_code", None) == "CACHE_BUDGET_EXCEEDED"):
            self._open_preview_cache_error(str(message))
            return
        self._finish_plot_failed(message)

    def _on_plot_thread_done(self) -> None:
        worker = self.plot_worker
        self.plot_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._plot_action == "preview" or self._preview_saved_statuses:
            self._restore_preview_file_statuses()
        self._plot_preferred_visible = None
        self._pending_eye_key = None
        if not self._pv.get("finished"):
            self._progress_idle()
        self._plot_action = None
        self._refresh_action_state()

    # ------------------------------------------------- 嵌入预览生命周期 ----
    @staticmethod
    def _clean_core_message(message: str) -> str:
        text = str(message or "")
        for prefix in ("CoreError: ", "ValueError: "):
            if text.startswith(prefix):
                text = text[len(prefix):]
        return text.strip()

    def _open_preview_session(self, result: dict) -> None:
        """把 Worker 打开的 PlotSession 载入嵌入的 PreviewWorkspace。"""
        session = result.get("session")
        if self._closing:
            if session is not None:
                try:
                    session.close()
                except Exception:  # noqa: BLE001
                    pass
            return
        self._restore_preview_file_statuses()
        config = dict(result.get("config") or {})
        info = dict(result.get("info") or {})
        if session is None:
            self._finish_plot_failed("打开预览会话失败：session 为空")
            return
        budget = int(config.get("cache_budget_mb") or self.preview_cache_budget_mb)
        time_format = str(config.get("time_format") or self._current_time_format())
        preferred = self._plot_preferred_visible
        self._plot_preferred_visible = None
        self._pending_eye_key = None
        view_settings = dict(self._preview_view_settings)
        initial_keys = list(result.get("initial_keys") or [])
        if preferred is not None:
            selected_keys = self._selection_keys(config.get("selected") or {})
            allowed_pref = set(selected_keys) | {
                k for k in (getattr(self, "_checked_keys_cache", None) or set())
                if external_signal_tree.is_external_key(k)
            }
            valid_pref = [k for k in preferred if not selected_keys or k in allowed_pref]
            prev_order = list(view_settings.get("order") or [])
            view_settings["visible"] = valid_pref
            view_settings["order"] = list(dict.fromkeys([*prev_order, *valid_pref, *selected_keys]))
            if valid_pref:
                initial_keys = valid_pref
        elif not self._preview_settings_from_preset:
            view_settings = {key: value for key, value in view_settings.items()
                             if key not in ("visible", "order")}
        active_tab_keys = self._active_tab_keys_for_open
        self._active_tab_keys_for_open = None
        try:
            if hasattr(self, "external_sources") and self.external_sources.list_sources():
                self.external_sources.sync_all_to_session(session)
                self.external_data_panel.refresh(self.external_sources.list_sources())
                try:
                    info = session.info()  # 重新获取含外部信号的 info，供 allowed keys 使用
                except Exception:  # noqa: BLE001
                    pass
                ext_init = [
                    k for k in self._selected_order
                    if external_signal_tree.is_external_key(k)
                    and k in (getattr(self, "_checked_keys_cache", None) or set())
                ]
                if preferred is None and ext_init:
                    wanted = [k for k in ext_init if self._pre_load_visible.get(k, True)]
                    initial_keys = list(dict.fromkeys([*initial_keys, *wanted]))
            self.preview_workspace.set_session(
                session, info=info, stats=result.get("stats") or [], config=config,
                initial_keys=initial_keys,
                active_tab_keys=active_tab_keys,
                format_meta=result.get("format_meta") or {},
                settings=view_settings,
                time_format=time_format,
                cache_budget_mb=budget,
            )
        except Exception as exc:  # noqa: BLE001 - 失败必须释放会话句柄
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
            self._finish_plot_failed(f"预览工作区载入失败：{type(exc).__name__}: {exc}")
            return
        self._last_preview_config = config
        if hasattr(self, "external_sources") and self.external_sources.list_sources():
            self._populate_signal_tree()
            self._sync_external_session_signals()
        annotation_overlay = getattr(self, "annotation_overlay", None)
        if annotation_overlay is not None:
            annotation_overlay.clear_highlight()
        self._preview_view_settings = self.preview_workspace.plot_settings()
        # 画布与信号树对账：若画布已绘制普通曲线而树勾选为空（如恢复竞态或空选兜底），同步回信号树与 _selected_order
        canvas_plain_keys = [k for k in self.preview_workspace.canvas.keys() if not str(k).startswith("calc/")]
        if canvas_plain_keys and self._sig_item_by_key and not (self._checked_keys_cache or set()):
            matchable = [k for k in canvas_plain_keys if k in self._sig_item_by_key]
            if matchable:
                self._selected_order = list(dict.fromkeys([*matchable, *self._selected_order]))
                self._sync_tree_checks_to_keys(matchable)
        if self._workspace_mode != "preview":
            self.switch_workspace("preview", animate=True)
        if not self._sidebar_pinned and self._preview_sidebar_open:
            self._set_preview_sidebar_open(False, animate=True)
        count = len(self.preview_workspace.canvas.keys())
        hit = "缓存命中" if info.get("cache_hit") else "已建缓存"
        has_bg_prefetch = bool(
            info.get("prefetch_busy")
            or any(r.get("pending") for r in (result.get("stats") or []))
            or self.preview_workspace.loading_keys()
        )
        if has_bg_prefetch:
            self._finish_plot_ok(f"✓ 已缓存通道优先显示（{count} 个信号）· 其余通道正在后台补采…")
            self._notify("已缓存通道已优先显示，缺失报文正在后台补采，完成后自动刷新")
        else:
            self._finish_plot_ok(f"✓ 预览就绪：{count} 个信号 · {hit} · "
                                 f"首屏可见 {self.preview_workspace.canvas.visible_count()} 条")
            self._notify(f"预览就绪：{count} 个信号（{hit}）")
        self._sync_selected_panel()
        self._backfill_observed_frames_from_stats(result.get("stats") or [])
        if self.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA:
            self._refresh_dbc_filter_view()
        self._refresh_slice_timeline_bounds()

    def _open_static_preview(self, report: dict) -> None:
        """F1「不建缓存继续（较慢）」：一次性 ``series_for_plot`` 的降级预览。"""
        if self._closing:
            return
        time_format = self._plot_time_format or self._current_time_format()
        view_settings = (
            {key: value for key, value in self._preview_view_settings.items()
             if key not in ("visible", "order")}
            if not self._preview_settings_from_preset
            else self._preview_view_settings
        )
        self.preview_workspace.set_static_data(
            report, time_format=time_format,
            settings=view_settings, on_refetch=self._refetch_preview,
        )
        annotation_overlay = getattr(self, "annotation_overlay", None)
        if annotation_overlay is not None:
            annotation_overlay.clear_highlight()
        self._preview_view_settings = self.preview_workspace.plot_settings()
        if self._workspace_mode != "preview":
            self.switch_workspace("preview", animate=True)
        if not self._sidebar_pinned and self._preview_sidebar_open:
            self._set_preview_sidebar_open(False, animate=True)
        series = report.get("series") or []
        total = sum(int(item.get("count", 0) or 0) for item in series)
        buckets = int(report.get("buckets") or 0)
        self._finish_plot_ok(f"✓ 降级预览就绪（未建缓存）：{len(series)} 个信号 · "
                             f"{total:,} 个原始点 · {buckets} 桶")
        self._notify("降级预览已就绪（未建帧缓存）")
        self._sync_selected_panel()
        self._backfill_observed_frames_from_stats(series)
        if self.signal_proxy.filter_mode is DbcFilterMode.HAS_DATA:
            self._refresh_dbc_filter_view()

    def _open_preview_cache_error(self, message: str) -> None:
        """F1：``CACHE_BUDGET_EXCEEDED`` 在嵌入预览工作区内显示内联横幅，不弹窗。"""
        self.preview_workspace.show_cache_error(
            self._clean_core_message(message),
            code="CACHE_BUDGET_EXCEEDED",
            cache_budget_mb=self.preview_cache_budget_mb,
        )
        if self._workspace_mode != "preview":
            self.switch_workspace("preview", animate=True)
        if not self._sidebar_pinned and self._preview_sidebar_open:
            self._set_preview_sidebar_open(False, animate=True)
        self._finish_plot_failed("预览缓存预算不足（已在预览工作区内联提示，未弹窗）")

    # ------------------------------------------------- F1 三个动作 ----
    def _on_preview_budget_retry(self, budget: int) -> None:
        """F1-1：提高上限并重试。"""
        if not self._apply_cache_settings(int(budget), self.preview_cache_dir):
            self._notify(
                f"缓存上限 {budget} MiB 不在 "
                f"{preset_store.CACHE_BUDGET_MIN_MB}..{preset_store.CACHE_BUDGET_MAX_MB} 范围内",
                level="warning", toast=True)
            return
        if not self._plot_selection:
            self._notify("预览上下文已丢失，请重新选择信号刷新", level="warning", toast=True)
            return
        self._plot_action = "preview"
        self._launch_preview_session_worker()

    def _on_preview_reduce_selection(self) -> None:
        """F1-2：只预览更少报文——展开左侧信号树并提示减少勾选。"""
        self.preview_workspace.clear_session()
        if self._workspace_mode == "preview" and not self._preview_sidebar_open:
            self._set_preview_sidebar_open(True, animate=True)
        self.signal_view.setFocus()
        self._notify("请在左侧减少勾选的报文 / 信号，调整后点击「开始预览」重新加载",
                     level="info", toast=True)

    def _on_preview_no_cache(self) -> None:
        """F1-3：不建缓存继续（较慢）——一次性 ``series_for_plot`` 降级预览。"""
        self.preview_workspace.clear_session()
        if not self._plot_selection:
            self._notify("预览上下文已丢失，请重新选择信号刷新", level="warning", toast=True)
            return
        self._plot_action = "preview_static"
        self._plot_time_format = self._plot_time_format or self._current_time_format()
        self._launch_series_worker()

    def _on_preview_settings_changed(self, settings: dict) -> None:
        """模式 / 颜色 / 线型 / 可见性变化：主窗记住；保存预设时写进 JSON。"""
        if isinstance(settings, dict):
            self._preview_view_settings = dict(settings)

    def _refetch_preview(self, time_format: str) -> None:
        """降级预览才需要：切口径 → 重新走 ``series_for_plot``（会话模式不走这里）。"""
        if self.plot_worker is not None and self.plot_worker.isRunning():
            self._notify("取数进行中，请稍候再切换时间格式")
            return
        if not self._plot_selection:
            self._notify("预览上下文已丢失，请重新刷新预览")
            return
        self._plot_action = "preview_static"
        self._plot_time_format = time_format
        self._launch_series_worker()

    # ------------------------------------------------------ 拖拽/关闭 ------
    def _set_blf_drop_active(self, active: bool) -> None:
        """拖拽 BLF 进入窗口或 BLF 面板时展示清晰的高亮选中框与提示文案。"""
        val = bool(active)
        for widget in (
            getattr(self, "blf_panel", None),
            getattr(self, "btn_blf_empty_add", None),
            getattr(self, "blf_side_list", None),
            getattr(self, "file_tree", None),
        ):
            if widget is None:
                continue
            if bool(widget.property("dropActive")) != val:
                widget.setProperty("dropActive", val)
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()
        if hasattr(self, "btn_blf_empty_add"):
            self.btn_blf_empty_add.setText(
                "松开即可添加 .blf 日志文件" if val else "+ 添加或拖入 .blf 日志文件"
            )

    def _on_drop_channel_hovered(self, channel: object) -> None:
        if isinstance(channel, int) and channel > 0:
            self._notify(f"松开即可将 DBC 绑定到通道 Ch{channel}")

    def _sync_dbc_drag_hover(self, event) -> int | None:
        """拖拽 .dbc 经过窗口时，如光标落在信号树通道行内则实时高亮并选中悬停通道。"""
        if not event.mimeData().hasUrls():
            return None
        has_dbc = any(
            (url.toLocalFile() or "").lower().endswith(".dbc")
            for url in event.mimeData().urls()
        )
        if not has_dbc or not self.signal_view.isVisible():
            self.signal_view.clear_drop_hover()
            return None
        vp = self.signal_view.viewport()
        vp_pos = vp.mapFrom(self, event.position().toPoint())
        if vp.rect().contains(vp_pos):
            idx = self.signal_view.indexAt(vp_pos)
            if idx.isValid() and idx.data(NODE_ROLE) in (NODE_CHANNEL, NODE_DBC):
                return self.signal_view.highlight_drop_at_viewport_pos(vp_pos)
            self.signal_view.clear_drop_hover()
            return None
        self.signal_view.clear_drop_hover()
        return None

    def _handle_external_files_drop(
        self,
        paths: list[str],
        hovered_ch: int | None = None,
    ) -> bool:
        blf_or_dirs: list[str] = []
        dbc_paths: list[str] = []
        json_paths: list[str] = []
        ext_paths: list[str] = []
        fbc_paths: list[str] = []
        for local in paths:
            if not local:
                continue
            if os.path.isdir(local) or _is_log_file(local):
                blf_or_dirs.append(local)
            elif local.lower().endswith(".dbc"):
                dbc_paths.append(local)
            elif os.path.isfile(local) and project_session.is_fbc_project_path(local):
                fbc_paths.append(local)
            elif os.path.isfile(local) and external_data_panel.is_external_data_path(local):
                ext_paths.append(local)
            elif os.path.isfile(local) and local.lower().endswith(".json"):
                json_paths.append(local)
        handled = False
        if fbc_paths:
            handled = True
            self.open_fbc_project(fbc_paths[0])
            return handled
        if blf_or_dirs:
            self.add_blf_paths(blf_or_dirs)
            handled = True
        if ext_paths:
            self.import_external_data_paths(ext_paths)
            handled = True
        if dbc_paths:
            handled = True
            for idx_dbc, dbc_path in enumerate(dbc_paths):
                # 首个 DBC 若明确落在了某个通道/DBC 行则用该通道；否则弹出通道选择（默认首个未绑定通道，绝不误用旧 currentIndex 覆盖 Ch1）。
                target_ch: int | None = hovered_ch if idx_dbc == 0 else None
                if target_ch is None:
                    default_ch = self._next_unbound_channel()
                    if self.quiet_dialogs:
                        target_ch = default_ch
                    else:
                        ch_val, ok = QInputDialog.getInt(
                            self, "绑定拖入的 DBC",
                            f"将 {os.path.basename(dbc_path)} 绑定到哪个通道（1~64）？",
                            value=default_ch, min=1, max=64)
                        if ok:
                            target_ch = int(ch_val)
                if target_ch is not None:
                    self.bind_dbc_to_channel(target_ch, dbc_path)
        if json_paths:
            handled = True
            for jp in json_paths:
                try:
                    preset = preset_store.import_preset_file(jp)
                except preset_store.PresetError as exc:
                    self._notify(f"拖入的配置 JSON 无效：{exc}", level="warning", toast=True)
                    continue
                self.apply_preset(preset)
                self._notify(f"已拖入并应用配置「{preset.name}」", level="success", toast=True)
                break
        return handled

    # ------------------------------------------------------ 拖拽目标分流 ------
    def _drag_targets_for_event(self, event):
        """把一次拖拽按后缀分流到对应分组;忙碌/无 URL 时返回 None。"""
        if self._is_export_or_preview_busy() or not event.mimeData().hasUrls():
            return None
        return external_drop_routing.classify_drop_paths(
            [url.toLocalFile() for url in event.mimeData().urls()]
        )

    def _set_group_drop_active(self, group: str, active: bool) -> None:
        """给分组面板设置 QSS 高亮属性: group in {'other', 'dbc'}。"""
        widgets = {
            "other": (
                getattr(self, "external_side_panel", None),
                getattr(self, "external_scroll", None),
            ),
            "dbc": (getattr(self, "dbc_side_panel", None),),
        }.get(group, ())
        for widget in widgets:
            external_drop_routing.set_widget_drop_active(widget, active)

    def _sync_project_drop_overlay(self, show: bool) -> None:
        overlay = getattr(self, "_project_drop_overlay", None)
        if show:
            if overlay is None:
                overlay = external_drop_routing.ProjectDropOverlay(self)
                self._project_drop_overlay = overlay
            overlay.show_hint("松开鼠标,打开 .fbc 工程")
        elif overlay is not None:
            overlay.hide_hint()

    def _apply_drag_feedback(self, targets, event) -> None:
        """按分类结果刷新三个分组高亮、DBC 悬停通道与工程提示层。"""
        self._set_blf_drop_active(bool(targets.blf))
        self._set_group_drop_active("other", bool(targets.external))
        self._set_group_drop_active("dbc", bool(targets.dbc))
        self._sync_project_drop_overlay(bool(targets.fbc))
        if targets.dbc:
            self._sync_dbc_drag_hover(event)
        else:
            self.signal_view.clear_drop_hover()

    def _clear_drag_feedback(self) -> None:
        self._set_blf_drop_active(False)
        self._set_group_drop_active("other", False)
        self._set_group_drop_active("dbc", False)
        self._sync_project_drop_overlay(False)
        self.signal_view.clear_drop_hover()

    def _expand_sidebar_for_drag(self, targets) -> None:
        """预览模式下拖入时若目标分组折叠,自动展开以给出可见落点。"""
        if self._workspace_mode != "preview":
            return
        for attr, section in (("blf", "blf"), ("dbc", "dbc"), ("external", "other")):
            if getattr(targets, attr, False) and self._sidebar_collapsed.get(section):
                self.set_sidebar_section_collapsed(section, False)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        targets = self._drag_targets_for_event(event)
        if targets is None or not targets.any:
            self._clear_drag_feedback()
            event.ignore()
            return
        self._expand_sidebar_for_drag(targets)
        self._apply_drag_feedback(targets, event)
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        targets = self._drag_targets_for_event(event)
        if targets is None or not targets.any:
            self._clear_drag_feedback()
            event.ignore()
            return
        self._apply_drag_feedback(targets, event)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._clear_drag_feedback()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._clear_drag_feedback()
        if self._is_export_or_preview_busy() or not event.mimeData().hasUrls():
            event.ignore()
            return
        hovered_ch = self._sync_dbc_drag_hover(event)
        if hovered_ch is None:
            hovered_ch = self.signal_view.drop_hover_channel()
        self.signal_view.clear_drop_hover()
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.toLocalFile()]
        if paths:
            event.acceptProposedAction()
            # 异步调度文件扫描与弹窗，立即释放操作系统拖拽光标，杜绝卡死与短暂空白。
            QTimer.singleShot(0, lambda p=paths, c=hovered_ch: self._handle_external_files_drop(p, c))
        else:
            event.ignore()

    # ---------------------------------------- Stage C (C1–C5): 外部台架数据与 .fbc 工程 ----
    def add_external_data_dialog(self) -> None:
        start_dir = self._pref_dir("last_blf_dir", "")
        paths, _f = QFileDialog.getOpenFileNames(
            self,
            "添加其他数据文件（Excel / CSV）",
            start_dir,
            "其他数据 (*.xlsx *.xls *.csv *.tsv);;Excel (*.xlsx *.xls);;CSV (*.csv *.tsv);;所有文件 (*)",
        )
        if paths:
            self._remember_dir("last_blf_dir", paths[0])
            self.import_external_data_paths(paths)

    def _active_plot_session(self):
        ws = getattr(self, "preview_workspace", None)
        return getattr(ws, "_session", None) if ws is not None else None

    def _ensure_external_plot_session(self):
        """仅外部数据（尚无 BLF / DBC）时，建一个空 PlotSession 承载它。

        否则数据源会停在“待加载”，既看不到信号也画不出曲线。
        BLF / DBC 已存在时交由后续预览会话统一装载，这里不抢建。
        """
        sess = self._active_plot_session()
        if sess is not None:
            return sess
        if not KERNEL_READY or self.entries or self._merged_dbc_map():
            return None
        try:
            cache_dir = (Path(self.preview_cache_dir).expanduser() if self.preview_cache_dir
                         else Path(tempfile.gettempdir()) / "fblf_preview_cache")
            session = core.open_empty_plot_session(str(cache_dir))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 创建外部数据空会话失败：%s", exc)
            return None
        try:
            # 先把外部数据灌进会话，再取 info，这样 set_session 允许的外部 key 才完整。
            self.external_sources.sync_all_to_session(session)
            config = self._preview_session_config(self._plot_selection or {}, self._plot_time_format
                                                 or self._current_time_format())
            # 空会话默认 RelativeS；先对齐配置口径并探测真实范围/raw 基准/墙钟字符串，
            # 避免首屏 _full、_raw_min 与 unix_s 显示坐标错位（仅外部数据时没有 Worker 探测）。
            snapshot = plot_session_range.snapshot_session_range(
                session, str(config.get("time_format") or "relative_s"))
            # 仅外部数据的空会话：首次导入不自动勾选/绘制任何信号，由用户主动勾选；
            # 该标记让 PreviewWorkspace 不再用 "空 initial_keys 就全选 allowed" 的旧兜底。
            config["external_only"] = True
            self._open_preview_session({
                "session": session,
                # snapshot 的 info 只是 time_bounds()（范围字段），set_session 还需要
                # info.signals 来建立允许 key/信号元数据，这里必须用完整会话信息。
                "info": session.info(),
                "stats": [],
                "initial_keys": [],
                "config": config,
                "format_meta": (snapshot or {}).get("format_meta") or {},
            })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 外部数据空会话初始化失败：%s", exc)
        return self._active_plot_session()

    def _refresh_external_view(self, *, rebuild_tree: bool = True) -> None:
        """外部数据源变化后的统一 UI 同步：卡片 + 信号树 + 已选信号 + 画布增量。"""
        if not hasattr(self, "external_data_panel"):
            return
        self.external_data_panel.refresh(self.external_sources.list_sources())
        if rebuild_tree:
            self._populate_signal_tree()
        self._sync_external_session_signals()
        ws = getattr(self, "preview_workspace", None)
        if ws is not None and hasattr(ws, "refresh_session_range"):
            try:
                ws.refresh_session_range()
            except Exception as exc:  # noqa: BLE001 - 范围同步失败不能打断数据源操作
                logger.warning("[GUI] 同步会话时间范围失败：%s", exc)

    def _sync_external_session_signals(self) -> None:
        """把已勾选但尚未进入当前 PlotSession 的外部信号增量载入画布。"""
        ws = getattr(self, "preview_workspace", None)
        if ws is None or not ws.has_data():
            return
        self._sync_external_signal_metadata(ws)
        checked_known = getattr(self, "_checked_keys_cache", None) or set()
        ext_checked = [k for k in checked_known if external_signal_tree.is_external_key(k)]
        if not ext_checked:
            return
        try:
            known = set(ws.canvas.keys())
        except Exception:  # noqa: BLE001
            return
        missing = [k for k in ext_checked if k not in known]
        if not missing:
            return
        order = list(dict.fromkeys([*self._selected_order, *missing]))
        self._selected_order = order
        try:
            ok = ws.sync_selected_keys_incremental(self.build_selection(), list(order))
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            self._sync_plot_state_to_tree()
            self._sync_selected_panel()
        else:
            ws.mark_inputs_stale("已勾选外部信号，点击「刷新预览」以将其载入波形画布。")

    def _sync_external_signal_metadata(self, ws=None) -> None:
        """把外部数据面板的文件来源信息同步到画布（会话 info 本身不含这些字段）。"""
        ws = ws or getattr(self, "preview_workspace", None)
        if ws is None or not hasattr(ws, "set_signal_source_metadata"):
            return
        sources = getattr(self, "external_sources", None)
        entries = sources.catalog_entries() if sources is not None else []
        ws.set_signal_source_metadata(entries)

    def _on_external_panel_signal_toggled(self, key: str, checked: bool) -> None:
        """“其他数据”卡片内的复选框：转交给信号树勾选，走统一联动逻辑。"""
        item = self._find_signal_item(str(key))
        if item is None:
            return
        want = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        if item.checkState() != want:
            item.setCheckState(want)

    def _on_external_source_action(self, source_id: str) -> None:
        """待配置 / 错误状态行尾的紧凑操作标签：打开配置弹窗（错误时同时提示原因）。"""
        rec = self.external_sources.get(str(source_id))
        if rec is None:
            return
        if rec.status == "error" and rec.error_message:
            self._notify(rec.error_message, level="error", toast=True)
        if rec.status in ("pending", "error"):
            self.edit_external_recipe(str(source_id))

    def reload_external_source(self, source_id: str) -> bool:
        """右键「重新加载」：用当前配方重新读取文件并刷新会话/树。"""
        rec = self.external_sources.get(str(source_id))
        if rec is None:
            return False
        sess = self._active_plot_session()
        try:
            if sess is not None:
                self.external_sources.load_into_session(str(source_id), sess)
            elif rec.is_merged:
                # 合并组需要真实会话（无会话预解析只支持单文件）
                self._ensure_external_plot_session()
                sess = self._active_plot_session()
                if sess is not None:
                    self.external_sources.load_into_session(str(source_id), sess)
                else:
                    rec.status = "pending"
            else:
                res = external_source_preflight.refresh_record_without_session(rec)
                if not res.get("ok"):
                    self._notify(
                        f"重新解析外部数据 {Path(rec.path).name} 失败：{res.get('error')}",
                        level="error", toast=True,
                    )
        except Exception as exc:  # noqa: BLE001
            self._notify(
                f"重新解析外部数据 {Path(rec.path).name} 失败：{exc}",
                level="error", toast=True,
            )
        self._refresh_external_view()
        return True

    # ------------------------------------------- 第5项：手动多文件按时间合并
    def _on_external_merge_requested(self, source_ids) -> None:
        ids = [str(sid) for sid in (source_ids or [])]
        recs = [r for r in (self.external_sources.get(sid) for sid in ids) if r is not None]
        if len(recs) < 2:
            self._notify(
                "请先多选 2 个及以上外部数据文件（Ctrl/⌘/Shift 点击卡片）",
                level="warning", toast=True,
            )
            return
        en = i18n.current_language() == "en"
        res = external_merge.run_merge_dialog(self, recs, en=en)
        if not res:
            return
        self.merge_external_sources(
            res["source_ids"],
            policy=res["policy"],
            gap_threshold_s=res["gap_threshold_s"],
        )

    def merge_external_sources(
        self,
        source_ids: list[str],
        *,
        policy: str = "prefer_later",
        gap_threshold_s: float = 1.0,
    ) -> bool:
        """把多选的外部文件按时间拼接为一个主条目（对话框确认后走这里）。"""
        sess = self._active_plot_session()
        try:
            rec = self.external_sources.merge_sources(
                [str(s) for s in source_ids], sess,
                policy=str(policy), gap_threshold_s=float(gap_threshold_s),
            )
        except Exception as exc:  # noqa: BLE001
            self._notify(f"按时间合并失败：{exc}", level="error", toast=True)
            self._refresh_external_view()
            return False
        try:
            self.external_data_panel.clear_selection()
        except Exception:  # noqa: BLE001
            pass
        self._refresh_external_view()
        self._notify(
            f"已按时间合并 {len(rec.merged_from)} 段为「{rec.title()}」",
            level="success", toast=True,
        )
        return True

    def split_external_source(self, source_id: str) -> list[str]:
        """右键「拆分回独立文件」：恢复各段独立条目并重新载入会话。"""
        sess = self._active_plot_session()
        try:
            ids = self.external_sources.split_merged(str(source_id), sess)
        except Exception as exc:  # noqa: BLE001
            self._notify(f"拆分失败：{exc}", level="error", toast=True)
            return []
        self._refresh_external_view()
        self._notify(f"已拆分为 {len(ids)} 个独立文件", level="success", toast=True)
        return ids

    def remove_merged_segment(self, source_id: str, seg_source_id: str) -> bool:
        """右键「移除单段」：从合并组里剔除一段并重算合并结果。"""
        sess = self._active_plot_session()
        try:
            self.external_sources.remove_merged_segment(
                str(source_id), str(seg_source_id), sess
            )
        except Exception as exc:  # noqa: BLE001
            self._notify(f"移除分段失败：{exc}", level="error", toast=True)
            return False
        self._refresh_external_view()
        return True

    def import_external_data_paths(
        self,
        paths: list[str],
        *,
        auto_recipe: bool = True,
    ) -> list[str]:
        """导入一个或多个外部 .xlsx/.csv 文件：唯一命中已保存配方时直接导入，否则打开 C2 预览。"""
        imported_ids: list[str] = []
        sess = self._active_plot_session()
        for raw in paths:
            p = str(Path(raw).expanduser().resolve())
            try:
                insp = core.inspect_external_table(p, None, external_import_dialog.MAX_PREVIEW_ROWS)
            except Exception as exc:  # noqa: BLE001
                self._notify(f"无法读取外部数据文件 {Path(p).name}：{exc}", level="error", toast=True)
                continue
            recipe = None
            if auto_recipe:
                status, matched, _reason = external_recipes.match_recipes_for_inspect(insp)
                if status == "unique" and matched:
                    recipe = matched[0]
            if recipe is None:
                if self.quiet_dialogs:
                    recipe = external_recipes.make_default_recipe_from_inspect(insp)
                    recipe["time_config"]["format"] = "auto"
                else:
                    dlg = external_import_dialog.ExternalImportDialog(file_path=p, parent=self)
                    try:
                        if dlg.exec() != QDialog.DialogCode.Accepted:
                            continue
                        try:
                            recipe = dlg.build_recipe()
                        except Exception as exc:  # noqa: BLE001
                            self._notify(f"外部数据配置无效：{exc}", level="warning", toast=True)
                            continue
                    finally:
                        dlg.setParent(None)
                        dlg.deleteLater()
            sid = self.external_sources.new_source_id(p)
            rec = external_data_panel.ExternalSourceRecord(
                source_id=sid,
                path=p,
                recipe=recipe,
                file_sha256=str(insp.get("file_sha256") or ""),
                sheet_name=recipe.get("sheet_name"),
            )
            try:
                self.external_sources.add_or_update(rec, session=sess)
            except Exception as exc:  # noqa: BLE001
                self._notify(f"加载外部数据 {Path(p).name} 失败：{exc}", level="error", toast=True)
                continue
            imported_ids.append(sid)
        if imported_ids and self._active_plot_session() is None:
            self._ensure_external_plot_session()
        if imported_ids and self._active_plot_session() is None:
            # BLF/DBC 条目已存在但尚未打开预览会话：先做一次真实解析校验，
            # 让「待配置」立刻变成已解析（信号可见），而不是静默等待后续预览。
            for sid in imported_ids:
                rec = self.external_sources.get(sid)
                if rec is not None and rec.status == "pending":
                    res = external_source_preflight.refresh_record_without_session(rec)
                    if not res.get("ok"):
                        self._notify(
                            f"加载外部数据 {Path(rec.path).name} 失败：{res.get('error')}",
                            level="error", toast=True,
                        )
        self._refresh_external_view()
        if imported_ids:
            if self._workspace_mode == "preview" and self._sidebar_collapsed.get("other"):
                self.set_sidebar_section_collapsed("other", False)
            self._notify(f"已导入 {len(imported_ids)} 份其他数据", level="success", toast=True)
        return imported_ids

    def edit_external_recipe(self, source_id: str) -> bool:
        rec = self.external_sources.get(source_id)
        if rec is None:
            return False
        dlg = external_import_dialog.ExternalImportDialog(
            file_path=rec.path,
            initial_recipe=rec.recipe,
            parent=self,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            rec.recipe = dlg.build_recipe()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        rec.sheet_name = rec.recipe.get("sheet_name")
        sess = self._active_plot_session()
        if sess is None:
            sess = self._ensure_external_plot_session()
        if sess is not None:
            try:
                self.external_sources.load_into_session(source_id, sess)
            except Exception as exc:  # noqa: BLE001
                self._notify(
                    f"重新解析外部数据 {Path(rec.path).name} 失败：{exc}",
                    level="error", toast=True,
                )
        else:
            # 没有可用的 PlotSession（例如 BLF 条目已加入但尚未预览）时，
            # 立即用 Rust 核心同一套解析校验配方并刷新卡片状态/信号列表。
            res = external_source_preflight.refresh_record_without_session(rec)
            if not res.get("ok"):
                self._notify(
                    f"重新解析外部数据 {Path(rec.path).name} 失败：{res.get('error')}",
                    level="error", toast=True,
                )
        self._refresh_external_view()
        return True

    def adjust_external_offset(self, source_id: str) -> bool:
        rec = self.external_sources.get(source_id)
        if rec is None:
            return False
        sess = self._active_plot_session()
        ref_sigs = [s for s in self._available_signals_for_computed() if s.get("source_kind") != "external"]
        ext_sigs = [s for s in self.external_sources.catalog_entries() if s.get("source_id") == source_id]
        dlg = external_align_dialog.ExternalAlignDialog(
            source_name=Path(rec.path).name,
            current_offset_s=rec.time_offset_s,
            ref_signals=ref_sigs,
            ext_signals=ext_sigs,
            session=sess,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        self.external_sources.set_offset(source_id, dlg.offset_seconds(), session=sess)
        self._refresh_external_view()
        return True

    def remove_external_source(self, source_id: str) -> bool:
        ok = self.external_sources.remove(source_id, session=self._active_plot_session())
        self._refresh_external_view()
        return ok

    def clear_external_sources(self) -> bool:
        """清空全部其他数据源（标题栏「···」菜单）。"""
        sources = self.external_sources.list_sources()
        if not sources:
            return False
        self.external_sources.clear(session=self._active_plot_session())
        self._refresh_external_view()
        self._notify(f"已清空 {len(sources)} 份其他数据", level="info", toast=True)
        return True

    def _on_external_source_count_changed(self, count: int) -> None:
        """「其他数据」标题栏计数角标，与 BLF / DBC 分组的角标样式保持一致。"""
        badge = getattr(self, "lbl_external_side_badge", None)
        if badge is None:
            return
        badge.setText(str(count))
        if count:
            badge.setToolTip(f"已加载 {count} 份其他数据")
        else:
            badge.setToolTip("尚未添加其他数据")
        badge.setObjectName("panelBadge" if count else "panelSubtleBadge")
        badge.style().unpolish(badge)
        badge.style().polish(badge)
        self._update_external_expand_button()

    def save_fbc_project(
        self, path: str | None = None, *, force_dialog: bool = False
    ) -> Path | None:
        target = None if force_dialog else (path or self.current_fbc_path)
        if not target:
            start_dir = self._pref_dir("last_fbc_dir", self._pref_dir("last_blf_dir", ""))
            picked, _f = QFileDialog.getSaveFileName(
                self, i18n.tr("保存工程文件 (.fbc)"), start_dir,
                i18n.tr("Fast BLF 工程 (*.fbc)"),
            )
            if not picked:
                return None
            target = picked
        target = str(target)
        if not target.lower().endswith(".fbc"):
            target += ".fbc"
        ws = getattr(self, "preview_workspace", None)
        computed_dicts = [s.to_dict() for s in ws.computed_specs()] if ws is not None else []
        # 保存完整预览状态：包含多标签页（各页 selected_keys/pre_load_visible/plot_settings）、
        # 当前显隐、共轴组（axis_groups）、参考线、单位/小数覆盖与所选顺序，重开后才能恢复图例层级。
        view_state = self._collect_full_preview_settings() if ws is not None else {}
        view_state["selected_order"] = list(getattr(self, "_selected_order", []))
        ext_list = [r.to_dict() for r in self.external_sources.list_sources()]
        payload = project_session.build_fbc_project(
            project_path=target,
            blf_paths=[e.path for e in self.entries],
            dbc_by_channel=dict(self.dbc_by_channel),
            external_sources=ext_list,
            computed_signals=computed_dicts,
            variables=[],
            reference_lines=list(view_state.get("ref_lines") or []),
            view_state=view_state,
            annotations=self.annotation_store.to_payload(),
            app_version=core.version(),
        )
        saved = project_session.save_fbc_project(target, payload)
        self.current_fbc_path = str(saved)
        self._remember_dir("last_fbc_dir", str(saved))
        self._remember_recent_fbc(saved)
        self._notify(f"工程已保存：{saved.name}", level="success", toast=True)
        return saved

    def _restore_external_sources_from_snapshot(self, items: list[dict]) -> None:
        """Rebuild external sources from a saved project / workspace snapshot.

        Restoring must never abort the whole project load when one external
        file fails: keep the record (with its concrete error message) and let
        the next session attach retry it.
        """
        sess = self._active_plot_session()
        for ex in items:
            try:
                path = str(ex.get("resolved_path") or ex.get("path") or "")
                exists = os.path.isfile(path)
                merged_from: list[dict] = []
                for snap in (ex.get("merged_from") or []):
                    if not isinstance(snap, dict):
                        continue
                    snap_copy = dict(snap)
                    try:
                        snap_copy["recipe"] = external_recipes.validate_recipe(snap.get("recipe"))
                    except Exception:  # noqa: BLE001
                        continue
                    merged_from.append(snap_copy)
                rec = external_data_panel.ExternalSourceRecord(
                    source_id=str(ex["source_id"]),
                    path=path,
                    recipe=external_recipes.validate_recipe(ex.get("recipe")),
                    file_sha256=str(ex.get("sha256") or ex.get("file_sha256") or ""),
                    sheet_name=ex.get("sheet_name"),
                    origin_unix_s=ex.get("origin_unix_s"),
                    time_offset_s=float(ex.get("time_offset_s", 0.0)),
                    status="ready" if exists else "missing",
                    display_name=str(ex.get("display_name") or ""),
                    merged_from=merged_from,
                    merge_policy=str(ex.get("merge_policy") or "prefer_later"),
                    gap_threshold_s=float(ex.get("gap_threshold_s") or 1.0),
                    gaps=[list(g) for g in (ex.get("gaps") or [])],
                    segments_info=[dict(seg) for seg in (ex.get("segments_info") or []) if isinstance(seg, dict)],
                    start_s=(float(ex["start_s"]) if ex.get("start_s") is not None else None),
                    end_s=(float(ex["end_s"]) if ex.get("end_s") is not None else None),
                )
                self.external_sources.add_or_update(rec, session=sess)
            except Exception as exc:  # noqa: BLE001 - one bad source must not break project load
                logger.warning("[GUI] 恢复外部数据源失败：%s", exc)
                self._notify(f"恢复外部数据源失败：{exc}", level="warning", toast=True)
        if items and self._active_plot_session() is None:
            self._ensure_external_plot_session()
        self._refresh_external_view()

    def open_fbc_project(self, path: str) -> dict | None:
        try:
            loaded = project_session.load_fbc_project(path)
        except Exception as exc:  # noqa: BLE001
            self._notify(f"无法打开工程文件：{exc}", level="error", toast=True)
            return None
        self.current_fbc_path = loaded["project_path"]
        project = loaded.get("project") if isinstance(loaded.get("project"), dict) else {}
        view_state = project.get("view_state") if isinstance(project.get("view_state"), dict) else {}
        if view_state:
            # 先恢复预览设置（多标签页、显隐、共轴组、参考线、样式），随后在解析完成后补回勾选并套用活动页设置
            self._apply_preview_settings_snapshot(view_state)
            saved_order = list(dict.fromkeys(
                str(k) for k in (view_state.get("selected_order") or []) if k
            ))
            raw_tabs = view_state.get("tabs")
            if isinstance(raw_tabs, list) and raw_tabs and not saved_order:
                saved_order = list(self._selected_order)
            self._pending_restore = {
                "name": Path(path).stem,
                "selected": (
                    view_tabs.selection_dict_from_keys(saved_order) if saved_order else {}
                ),
                "preview": view_state,
                "skipped": 0,
                "warnings": [],
            }
        valid_blfs = [b["resolved_path"] for b in loaded["resolved_blfs"] if b["exists"]]
        if valid_blfs:
            self.clear_files()
            self.add_blf_paths(valid_blfs)
        valid_dbcs = {ch: d["resolved_path"] for ch, d in loaded["resolved_dbcs"].items() if d["exists"]}
        if valid_dbcs:
            self.apply_dbc_map(valid_dbcs)
        self.external_sources.clear(session=self._active_plot_session())
        self._restore_external_sources_from_snapshot(
            [{**ex, "exists": bool(ex.get("exists"))} for ex in loaded["resolved_externals"]]
        )
        self.annotation_store.load_payload(
            list(loaded["project"].get("annotations") or [])
        )
        annotation_overlay = getattr(self, "annotation_overlay", None)
        if annotation_overlay is not None:
            annotation_overlay.clear_highlight()
        self._remember_dir("last_fbc_dir", str(loaded["project_path"]))
        self._remember_recent_fbc(str(loaded["project_path"]))
        # 纯外部数据工程没有 BLF/DBC 解析回调来消费挂起的恢复；若当前没有在途解析则立即应用（勾选/共轴/预览设置）
        if (
            self._pending_restore is not None
            and not self._is_blf_scanning()
            and not self._is_dbc_parsing()
        ):
            pending, self._pending_restore = self._pending_restore, None
            try:
                self._apply_pending_restore(pending, from_scan=True)
            except Exception:  # noqa: BLE001
                self._pending_restore = pending
        if loaded["missing"]:
            self._notify(
                f"工程已打开，但有 {len(loaded['missing'])} 个源文件缺失，请重新定位后保存",
                level="warning",
                toast=True,
            )
        else:
            self._notify(f"已打开工程：{Path(path).name}", level="success", toast=True)
        return loaded

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._is_busy() and not self.quiet_dialogs:
            answer = QMessageBox.question(
                self, "任务正在运行",
                "当前有解析 / 转换 / 导出任务正在后台运行。\n\n确定要取消任务并关闭窗口吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._closing = True
        self._auto_parse_timer.stop()
        self._auto_preview_timer.stop()
        self._search_timer.stop()
        self._progress_timer.stop()
        if self._sidebar_anim is not None:
            self._sidebar_anim.stop()
            self._sidebar_anim = None
            if hasattr(self, "preview_workspace") and hasattr(self.preview_workspace, "set_layout_animating"):
                self.preview_workspace.set_layout_animating(False)
        if self._magic_overlay is not None:
            self._magic_overlay.cancel()
            self._magic_overlay = None
        if self._theme_wipe_overlay is not None:
            self._theme_wipe_overlay.cancel()
            self._theme_wipe_overlay = None
        if hasattr(self, "toast") and self.toast is not None:
            try:
                self.toast.dismiss(animate=False)
            except RuntimeError:
                pass
        for drawer_attr in ("convert_drawer", "settings_drawer"):
            drawer = getattr(self, drawer_attr, None)
            if drawer is not None:
                try:
                    drawer.close_drawer(animate=False)
                except RuntimeError:
                    pass
        if not self._suppress_workspace_save and self._restore_last_workspace_enabled:
            self.save_last_workspace()
        self._save_window_prefs()
        workers = (self.convert_worker, self.scan_worker, self.dbc_worker, self.plot_worker, self._update_worker)
        self.convert_worker = self.scan_worker = self.dbc_worker = self.plot_worker = self._update_worker = None
        for worker in workers:
            _reap_or_orphan_worker(worker, wait_ms=3000)
        if hasattr(self, "preview_workspace"):
            try:
                if hasattr(self, "event_search"):
                    self.event_search.shutdown()
                self.preview_workspace.shutdown()
            except RuntimeError:
                pass
        event.accept()


# --------------------------------------------------------------- 应用装配 ----
#: UI 字体候选：Windows 命中 YaHei UI，macOS 落到 PingFang SC（与 theme.qss 一致）。
#: 等宽字体候选（进度区右侧百分比/耗时）：Windows 命中 Consolas，macOS 落到 Menlo。
#: theme.qss 里的全局字体声明（加载时会被替换成本机可用的族，见 load_theme）。
#: theme.qss 里进度区的等宽字体声明（加载时同样替换成本机可用的族）。


















def build_main_window() -> MainWindow:
    """构造并显示主窗口（自检与正常运行共用）。"""
    window = MainWindow()
    window.show()
    return window












# --------------------------------------------- --selftest-fill（Step 14） ----






# ------------------------------------------- --selftest-progress（Step 7c） ----




























def _configure_stdio_utf8() -> None:
    """确保 Windows（尤其是英文 cp1252 CI 环境）打印中文自检/日志不触发 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


#: 保持 QApplication 引用存活直至 ``main()`` 调用 ``os._exit``，防止 ``_main_impl``
#: 返回时在 Windows 冻结态提前触发 ``~QApplication()`` 引发 ``0xC0000409``。
_APP_KEEPALIVE: QApplication | None = None


def _main_impl(argv: list[str] | None = None) -> int:
    global _APP_KEEPALIVE
    _configure_stdio_utf8()
    _set_windows_app_user_model_id()
    # Step 22：第一步就把日志落盘（早于 QApplication）：窗口化 exe 下 stderr 为 None，
    # 之后的任何异常 / 警告只有写进文件才可能被事后排查。
    try:
        setup_logging()
    except OSError as exc:
        logging.getLogger(LOGGER_NAME).warning("[GUI] 日志初始化失败：%s", exc)
    args = list(sys.argv if argv is None else argv)
    selftest = "--selftest" in args[1:]
    deep = "--selftest-deep" in args[1:]
    config_test = "--selftest-config" in args[1:]
    monotonic_test = "--selftest-progress-monotonic" in args[1:]
    progress_test = "--selftest-progress" in args[1:]
    parse_test = "--selftest-parse" in args[1:]
    fill_test = "--selftest-fill" in args[1:]
    plot_test = "--selftest-plot" in args[1:]
    plot_perf = "--selftest-plot-perf" in args[1:]
    dump_target = _dump_target(args[1:])
    platform_polish.configure_high_dpi_before_app()
    app = QApplication.instance() or QApplication(args)
    # QApplication.instance() 的静态返回类型是 QCoreApplication|QApplication，收窄一次，
    # 后面 setWindowIcon / setStyleSheet 这类 QApplication 专有 API 的类型检查才干净。
    assert isinstance(app, QApplication), "QApplication 构造失败"
    _APP_KEEPALIVE = app
    app.setApplicationName("Fast BLF Converter")
    app.setApplicationDisplayName("Fast BLF Converter")
    app.setStyle("Fusion")
    app.setAttribute(Qt.ApplicationAttribute.AA_DontShowShortcutsInContextMenus, False)
    font = _ui_font()
    platform_polish.configure_app_font(font)
    app.setFont(font)
    platform_polish.install_windows_window_polish(app)
    any_selftest = any((selftest, deep, config_test, monotonic_test, progress_test,
                        parse_test, fill_test, plot_test, plot_perf, dump_target is not None))
    initial_mode = theme_tokens.DARK_MODE if any_selftest else theme_tokens.load_saved_mode()
    load_theme(app, initial_mode)
    apply_app_icon(app, theme_mode=initial_mode)  # 按浅/深色主题加载对应窗口/任务栏/Dock 图标
    if config_test:
        return run_selftest_config()
    if fill_test:
        return run_selftest_fill()
    if monotonic_test:
        return run_selftest_progress_monotonic()
    if progress_test:
        return run_selftest_progress()
    if parse_test:
        return run_selftest_parse()
    if plot_perf:
        return run_selftest_plot_perf()
    if plot_test:
        return run_selftest_plot()
    if deep:
        return run_selftest_deep()
    if dump_target is not None:
        return run_dump_check_states(dump_target)
    window = build_main_window()
    logger.info("[GUI] 内核就绪：%s；版本：%s", '是' if KERNEL_READY else '否',
                core.version() if KERNEL_READY else '—')
    if not KERNEL_READY:
        print(f"[GUI] {KERNEL_MISSING_TEXT}")
    if selftest:
        # 冻结态（console=False）下 stdout/stderr 可能是 None，但只要被重定向就仍然可写。
        # 这里显式给出一条可 grep 的结论行：CI 与运维不能只依赖日志文件才能判断自检过没过。
        _ver = core.version() if (KERNEL_READY and core is not None) else "—"
        print(f"SELFTEST_OK version={_ver} kernel={'yes' if KERNEL_READY else 'no'}", flush=True)
        QTimer.singleShot(400, app.quit)
    else:
        window.lbl_status.setText("就绪：拖入 BLF 文件并在通道上右键「添加 DBC…」，再点击「解析信号」"
                                  if KERNEL_READY else KERNEL_MISSING_TEXT)
        QTimer.singleShot(80, window.maybe_restore_last_workspace)
        QTimer.singleShot(2500, window.maybe_auto_check_updates)
    rc = int(app.exec())
    _destroy_window(window)
    return rc


def main(argv: list[str] | None = None) -> int:
    """进程入口。

    退出时**强制终止**（``os._exit``）而不是走解释器正常关闭流程 —— 历史上出现过：
    打包态下 ``--selftest-config`` 在 CI 上迟迟不退出（残留 Qt/工作线程让 shutdown 阻塞），
    结果整轮 Windows 构建被挂住、白烧 CI 额度。GUI 程序在关闭窗口后也不需要 Python 的
    额外清理，硬退出是这里正确的语义。
    """
    code = 0
    try:
        code = _main_impl(argv)
    except BaseException as exc:  # noqa: BLE001 - 严禁异常逃逸至 PyInstaller 弹窗阻塞无头 CI
        if isinstance(exc, SystemExit):
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        else:
            logger.exception("[GUI] 未捕获顶层异常，进程将退出")
            try:
                if sys.stderr is not None:
                    sys.stderr.write(f"[GUI] FATAL: {type(exc).__name__}: {exc}\n")
            except Exception:  # noqa: BLE001
                pass
            code = 2
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - 关闭阶段不允许再抛
        pass
    shutdown_logging()
    os._exit(int(code))


if __name__ == "__main__":
    raise SystemExit(main())
