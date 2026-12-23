#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日志文件队列组件与纯头信息解析工具（``gui/blf_widgets.py``）。

包含：
* BLF / INCA DAT / MDF3 日志头起止时间解析与排序工具
* :class:`BlfFileEntry` — 单文件队列数据条目
* :class:`BlfFileTree` — 支持拖拽导入的多文件队列树
* :class:`_PreviewBlfList` — 左侧栏紧凑预览文件列表
* :class:`_ClickScrim` / :class:`_ElidedLabel` — 轻量交互遮罩与自动省略标签

所有组件均通过 Qt Signal 发出交互请求，不直接访问主窗口私有状态。
"""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QListWidget,
    QMenu,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    import icons as ui_icons  # type: ignore
    import theme_tokens  # type: ignore
except ImportError:
    from gui import icons as ui_icons  # type: ignore
    from gui import theme_tokens  # type: ignore

STATUS_PENDING, STATUS_PARSING, STATUS_MERGING, STATUS_DONE, STATUS_FAILED = (
    "待处理", "解析中", "合并中", "✓ 已完成", "✗ 失败",
)

#: 支持的日志文件后缀（Vector BLF + ETAS INCA DAT / ASAM MDF 3.x）。
LOG_FILE_EXTS = (".blf", ".dat", ".mdf", ".mf4")
#: INCA / MDF 3.x 在统一信号树中的专属虚拟通道号（与 Rust `mdf3::MDF_VIRTUAL_CHANNEL` 一致）。
MDF_VIRTUAL_CHANNEL = 100

BLF_SORT_MODES: list[tuple[str, str]] = [
    ("按录制时间升序（推荐）", "time_asc"),
    ("按文件名自然排序 (A→Z)", "name_asc"),
    ("按文件名降序 (Z→A)", "name_desc"),
    ("按文件大小降序", "size_desc"),
]


def _is_log_file(path: str) -> bool:
    return bool(path) and path.lower().endswith(LOG_FILE_EXTS)


def _status_color(status: str) -> QColor:
    pal = theme_tokens.current()
    mapping = {
        STATUS_PENDING: pal.text_secondary,
        STATUS_PARSING: pal.accent,
        STATUS_MERGING: pal.accent,
        STATUS_DONE: pal.success,
        STATUS_FAILED: pal.error,
    }
    return QColor(mapping.get(status, pal.text_primary))


def human_size(num_bytes: int) -> str:
    """把字节数格式化成便于阅读的字符串。"""
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def fmt_float(value: float, digits: int = 3) -> str:
    """去掉无意义的小数尾零（100ms 而不是 100.00ms）。"""
    return f"{value:.{digits}f}".rstrip("0").rstrip(".") or "0"


def fmt_duration(seconds: float) -> str:
    """秒 → ``MM:SS``（不足 1 小时）或 ``H:MM:SS``（进度区的「已用 / 用时」）。"""
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _natural_sort_key(text: str) -> tuple:
    """自然文件名排序键（如 log_2.blf 排在 log_10.blf 前面）。"""
    parts = re.split(r"(\d+)", str(text or "").lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _unpack_blf_systemtime(head: bytes, offset: int) -> float | None:
    if len(head) < offset + 16:
        return None
    year, month, _dow, day, hour, minute, second, millis = struct.unpack_from("<8H", head, offset)
    if 1970 <= year <= 2200 and 1 <= month <= 12 and 1 <= day <= 31 and hour <= 23 and minute <= 59 and second <= 59:
        try:
            dt = datetime(year, month, day, hour, minute, second, min(999, millis) * 1000, tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _read_log_time_bounds(path: str) -> tuple[float | None, float | None]:
    """O(1) 读取 BLF 头起止墙钟 ``(t_start_epoch, t_stop_epoch)``（MDF 返回起点）。

    同时支持 MDF 3.x（``HD`` + ``hd_date_str``/``hd_time_str``）与 MDF 4.x
    （``##HD`` + ``hd_start_time_ns``，按 ``hd_time_flags`` 处理本地时间/UTC 偏移）。
    MDF 4.x 的口径与 Rust ``open_mdf4`` 保持一致：这样 ``.mdf`` 后缀的 MDF 4.10
    文件不会拿 MDF 3 头偏移去解出垃圾时间，录制时间排序与切片时间轴兜底也不会
    退回文件 mtime。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(512)
        if len(head) >= 56 and head[0:4] == b"LOGG":
            t0 = _unpack_blf_systemtime(head, 40)
            t1 = _unpack_blf_systemtime(head, 56) if len(head) >= 72 else None
            if t0 is not None and t1 is not None and t1 >= t0:
                return t0, t1
            return t0, None
        elif len(head) >= 104 and head[0:3] == b"MDF" and head[64:68] == b"##HD":
            # MDF 4.x：IDBLOCK(64) + ##HD 块头(24) + links_nr*8 才到 HD 数据区。
            version = int.from_bytes(head[28:30], "little")
            if 400 <= version < 500:
                hd_links = int.from_bytes(head[80:88], "little")
                data_off = 64 + 24 + hd_links * 8
                if 0 <= hd_links <= 64 and len(head) >= data_off + 13:
                    start_ns = int.from_bytes(head[data_off:data_off + 8], "little")
                    tz_min = int.from_bytes(
                        head[data_off + 8:data_off + 10], "little", signed=True
                    )
                    dst_min = int.from_bytes(
                        head[data_off + 10:data_off + 12], "little", signed=True
                    )
                    time_flags = head[data_off + 12]
                    if 631_152_000_000_000_000 <= start_ns <= 4_102_444_800_000_000_000:
                        epoch = start_ns / 1e9
                        # time_flags bit0 = 本地时间；bit1 = 偏移量有效。
                        if (time_flags & 0x01) == 0 and (time_flags & 0x02) != 0:
                            epoch += (tz_min + dst_min) * 60.0
                        return epoch, None
        elif len(head) >= 100 and head[0:3] == b"MDF" and head[64:66] == b"HD":
            d_str = head[82:92].decode("ascii", errors="ignore").strip("\x00 ")
            t_str = head[92:100].decode("ascii", errors="ignore").strip("\x00 ")
            if len(d_str) == 10 and len(t_str) == 8:
                dd, mm, yyyy = int(d_str[0:2]), int(d_str[3:5]), int(d_str[6:10])
                hh, mi, ss = int(t_str[0:2]), int(t_str[3:5]), int(t_str[6:8])
                if 1970 <= yyyy <= 2200 and 1 <= mm <= 12 and 1 <= dd <= 31:
                    return datetime(yyyy, mm, dd, hh, mi, ss, tzinfo=timezone.utc).timestamp(), None
    except Exception:  # noqa: BLE001
        pass
    return None, None


def _read_log_start_epoch(path: str) -> float | None:
    """O(1) 仅读文件头获取录制启动 Unix 秒（BLF LOGG 墙钟 / INCA MDF3 HDBLOCK；缺省返回 mtime）。"""
    t0, _t1 = _read_log_time_bounds(path)
    if t0 is not None:
        return t0
    try:
        return float(os.path.getmtime(path))
    except OSError:
        return None


@dataclass
class BlfFileEntry:
    """单个待处理 BLF（与文件树一行一一对应）。"""

    path: str
    size: int
    status: str = STATUS_PENDING
    error: str | None = None
    start_ts: float | None = None
    item: QTreeWidgetItem | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def apply_status(self, status: str, error: str | None = None) -> None:
        self.status = status
        if error is not None:
            self.error = error
        if self.item is None:
            return
        self.item.setText(2, status); self.item.setForeground(2, _status_color(status))
        self.item.setToolTip(0, self.path if not self.error else f"{self.path}\n{self.error}")


class BlfFileTree(QTreeWidget):
    """左树：支持从资源管理器拖入多个 ``.blf`` 或文件夹（递归收集），空列表时展示拖拽引导。"""

    files_dropped = Signal(list)
    remove_requested = Signal()
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("blfFileTree")
        self._drop_enabled = True
        self.setAcceptDrops(True)
        self.setColumnCount(3)
        self.setHeaderLabels(["文件名", "大小", "状态"])
        self.setRootIsDecorated(False)
        self.setAlternatingRowColors(True)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        header = self.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.setMinimumWidth(280)

        # 空态引导浮层：直接挂在 viewport 上且透传鼠标事件，拖拽到任意位置都可命中 dropEvent。
        self._empty_overlay = QWidget(self.viewport())
        self._empty_overlay.setObjectName("emptyDropHint")
        self._empty_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ov_layout = QVBoxLayout(self._empty_overlay)
        ov_layout.setContentsMargins(16, 10, 16, 10)
        ov_layout.setSpacing(4)
        ov_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._empty_icon_lbl = QLabel(self._empty_overlay)
        self._empty_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_icon_lbl.setPixmap(
            ui_icons.pixmap("upload-drop", size=24, color=theme_tokens.current().icon_empty))
        ov_layout.addWidget(self._empty_icon_lbl)

        title_lbl = QLabel("拖入 .blf / .dat / .mf4 日志文件至此", self._empty_overlay)
        title_lbl.setObjectName("emptyDropTitle")
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ov_layout.addWidget(title_lbl)

        sub_lbl = QLabel("或点击右上角「+ 添加文件」", self._empty_overlay)
        sub_lbl.setObjectName("emptyDropSub")
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setWordWrap(False)
        ov_layout.addWidget(sub_lbl)

    def refresh_theme_icon(self) -> None:
        self._empty_icon_lbl.setPixmap(
            ui_icons.pixmap("upload-drop", size=24, color=theme_tokens.current().icon_empty))

    def set_empty_hint_visible(self, visible: bool) -> None:
        self._empty_overlay.setVisible(bool(visible))
        if visible:
            self._empty_overlay.setGeometry(self.viewport().rect())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._empty_overlay.setGeometry(self.viewport().rect())

    def set_drops_enabled(self, enabled: bool) -> None:
        self._drop_enabled = bool(enabled)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selectedItems():
            self.remove_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_context_menu(self, pos: QPoint) -> None:
        if self.topLevelItemCount() == 0:
            return
        item = self.itemAt(pos)
        if item is not None and not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        act_remove = None
        act_open_dir = None
        sel = self.selectedItems()
        if sel:
            label = f"移除选中的 {len(sel)} 个文件" if len(sel) > 1 else "移除此 BLF 文件"
            act_remove = menu.addAction(ui_icons.icon("remove", size=13), label)
            if len(sel) == 1:
                fpath = (sel[0].toolTip(0) or "").splitlines()[0]
                if fpath and os.path.exists(os.path.dirname(fpath)):
                    act_open_dir = menu.addAction(ui_icons.icon("folder-open", size=13), "打开文件所在目录")
            menu.addSeparator()
        act_clear = menu.addAction(ui_icons.icon("trash", size=13), "清空全部 BLF 文件")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if act_remove is not None and chosen is act_remove:
            self.remove_requested.emit()
        elif act_open_dir is not None and chosen is act_open_dir and sel:
            fpath = (sel[0].toolTip(0) or "").splitlines()[0]
            if fpath and os.path.exists(os.path.dirname(fpath)):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(fpath).parent)))
        elif chosen is act_clear:
            self.clear_requested.emit()

    @staticmethod
    def _blf_paths(mime) -> list[str]:
        """接受 ``.blf`` / ``.dat`` / ``.mdf`` / ``.mf4`` 文件以及包含日志的文件夹（递归扫描）。"""
        found: list[str] = []
        seen: set[str] = set()
        if not mime.hasUrls():
            return found
        for url in mime.urls():
            local = url.toLocalFile()
            if not local:
                continue
            if os.path.isdir(local):
                for root, _dirs, files in os.walk(local):
                    for fname in sorted(files):
                        if _is_log_file(fname):
                            full = os.path.join(root, fname)
                            if full not in seen:
                                seen.add(full)
                                found.append(full)
            elif _is_log_file(local) and local not in seen:
                seen.add(local)
                found.append(local)
        return found

    def _has_drop_candidate(self, mime) -> bool:
        if not self._drop_enabled or not mime.hasUrls():
            return False
        for url in mime.urls():
            local = url.toLocalFile()
            if local and (_is_log_file(local) or os.path.isdir(local)):
                return True
        return False

    def _set_drop_active(self, active: bool) -> None:
        val = bool(active)
        if bool(self.property("dropActive")) == val:
            return
        self.setProperty("dropActive", val)
        self.style().unpolish(self)
        self.style().polish(self)
        self.viewport().update()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._has_drop_candidate(event.mimeData()):
            self._set_drop_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._has_drop_candidate(event.mimeData()):
            self._set_drop_active(True)
            event.acceptProposedAction()
        else:
            self._set_drop_active(False)
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._set_drop_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._set_drop_active(False)
        if not self._drop_enabled:
            event.ignore()
            return
        # 仅取顶层本地路径，绝不在 dropEvent 中同步 os.walk 阻塞系统拖拽会话。
        raw_paths = [
            url.toLocalFile() for url in event.mimeData().urls()
            if url.toLocalFile() and (_is_log_file(url.toLocalFile()) or os.path.isdir(url.toLocalFile()))
        ]
        if raw_paths:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=raw_paths: self.files_dropped.emit(p))
        else:
            event.ignore()


class _ClickScrim(QWidget):
    """全局设置抽屉展开时的轻量半透明遮罩，点击抽屉外区域自动收起。"""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsScrim")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        is_dark = theme_tokens.get_mode() == theme_tokens.DARK_MODE
        painter.fillRect(self.rect(), QColor(0, 0, 0, 72) if is_dark else QColor(15, 23, 42, 34))
        painter.end()


class _ElidedLabel(QLabel):
    """单行自动中间省略标签：防止超长 BLF 文件名挤压右侧大小与删除按钮。"""

    def __init__(self, text: str = "", parent: QWidget | None = None,
                 mode: Qt.TextElideMode = Qt.TextElideMode.ElideMiddle) -> None:
        super().__init__(text, parent)
        self._full_text = str(text or "")
        self._elide_mode = mode
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._full_text = str(text or "")
        self._update_elide()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._update_elide()

    def _update_elide(self) -> None:
        w = max(16, self.contentsRect().width())
        elided = self.fontMetrics().elidedText(self._full_text, self._elide_mode, w)
        super().setText(elided)


class _PreviewBlfList(QListWidget):
    """预览侧栏 BLF 列表：支持直接拖入 .blf/文件夹、Delete 键删除与右键菜单移除。"""

    files_dropped = Signal(list)
    remove_paths_requested = Signal(list)
    clear_requested = Signal()
    sort_requested = Signal(str)
    drop_hover_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("previewBlfList")
        self._drop_enabled = True
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def set_drops_enabled(self, enabled: bool) -> None:
        self._drop_enabled = bool(enabled)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            paths = [
                str(it.data(Qt.ItemDataRole.UserRole) or "")
                for it in self.selectedItems()
                if it is not None and it.data(Qt.ItemDataRole.UserRole)
            ]
            if paths:
                self.remove_paths_requested.emit(paths)
                event.accept()
                return
        super().keyPressEvent(event)

    def _on_context_menu(self, pos: QPoint) -> None:
        if self.count() == 0:
            return
        item = self.itemAt(pos)
        if item is not None and not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        sel = [it for it in self.selectedItems() if it is not None and it.data(Qt.ItemDataRole.UserRole)]
        menu = QMenu(self)
        act_rm = None
        act_open = None
        if sel:
            label = f"移除选中的 {len(sel)} 个 BLF" if len(sel) > 1 else "移除此 BLF 文件"
            act_rm = menu.addAction(ui_icons.icon("remove", size=13), label)
            if len(sel) == 1:
                fpath = str(sel[0].data(Qt.ItemDataRole.UserRole) or "")
                if fpath and os.path.exists(os.path.dirname(fpath)):
                    act_open = menu.addAction(ui_icons.icon("folder-open", size=13), "打开文件所在目录")
            menu.addSeparator()
        sort_menu = menu.addMenu(ui_icons.icon("sliders-h", size=13), "排序方式")
        sort_actions: dict[QAction, str] = {}
        for s_lbl, s_key in BLF_SORT_MODES:
            sa = sort_menu.addAction(s_lbl)
            sort_actions[sa] = s_key
        menu.addSeparator()
        act_select_all = menu.addAction("全选全部 BLF (Ctrl+A)")
        act_clear = menu.addAction(ui_icons.icon("trash", size=13), "清空全部 BLF 文件")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen in sort_actions:
            self.sort_requested.emit(sort_actions[chosen])
        elif act_rm is not None and chosen is act_rm:
            self.remove_paths_requested.emit([str(it.data(Qt.ItemDataRole.UserRole)) for it in sel])
        elif act_open is not None and chosen is act_open and sel:
            fpath = str(sel[0].data(Qt.ItemDataRole.UserRole) or "")
            if fpath and os.path.exists(os.path.dirname(fpath)):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(fpath).parent)))
        elif chosen is act_select_all:
            self.selectAll()
        elif chosen is act_clear:
            self.clear_requested.emit()

    def _set_drop_active(self, active: bool) -> None:
        val = bool(active)
        if bool(self.property("dropActive")) != val:
            self.setProperty("dropActive", val)
            self.style().unpolish(self)
            self.style().polish(self)
            self.viewport().update()
        self.drop_hover_changed.emit(val)

    def _has_blf_drop(self, mime: QMimeData) -> bool:
        if not self._drop_enabled or not mime.hasUrls():
            return False
        for url in mime.urls():
            local = url.toLocalFile()
            if local and (_is_log_file(local) or os.path.isdir(local)):
                return True
        return False

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._has_blf_drop(event.mimeData()):
            self._set_drop_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._has_blf_drop(event.mimeData()):
            self._set_drop_active(True)
            event.acceptProposedAction()
        else:
            self._set_drop_active(False)
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._set_drop_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._set_drop_active(False)
        if not self._drop_enabled:
            event.ignore()
            return
        raw_paths = [
            url.toLocalFile() for url in event.mimeData().urls()
            if url.toLocalFile() and (_is_log_file(url.toLocalFile()) or os.path.isdir(url.toLocalFile()))
        ]
        if raw_paths:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=raw_paths: self.files_dropped.emit(p))
        else:
            event.ignore()
