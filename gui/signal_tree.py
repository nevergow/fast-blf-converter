#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DBC 四级信号树视图与过滤代理（``gui/signal_tree.py``）。

包含信号树节点角色常量、:class:`SignalFilterProxy`（关键字/仅活跃/仅已选三合一过滤）
与 :class:`SignalTreeView`（支持拖入 DBC/日志、拖拽信号至画布、右键菜单与勾选委托）。
所有交互均通过 Qt Signal 向外通知，不直接读写主窗口私有状态。
"""

from __future__ import annotations

import json
import os

from PySide6.QtCore import QMimeData, QModelIndex, QObject, QPoint, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QTreeView, QWidget

try:
    from blf_widgets import _is_log_file  # type: ignore
    from check_delegate import CheckStateDelegate, PLOT_VIS_ROLE  # type: ignore
    from dbc_filter import DbcFilterMode
    from plot_format import SIGNAL_DRAG_MIME  # type: ignore
    from signal_search import SignalQuery  # type: ignore
except ImportError:
    from gui.blf_widgets import _is_log_file  # type: ignore
    from gui.check_delegate import CheckStateDelegate, PLOT_VIS_ROLE  # type: ignore
    from gui.dbc_filter import DbcFilterMode
    from gui.plot_format import SIGNAL_DRAG_MIME  # type: ignore
    from gui.signal_search import SignalQuery  # type: ignore

NODE_ROLE = Qt.ItemDataRole.UserRole + 1
TEXT_ROLE = Qt.ItemDataRole.UserRole + 2
#: 节点携带的结构化数据（按名字恢复勾选 / 回读 DBC 绑定用）。
CH_ROLE = Qt.ItemDataRole.UserRole + 3          # 通道号 int
MSG_ROLE = Qt.ItemDataRole.UserRole + 4         # 报文名 str
SIG_ROLE = Qt.ItemDataRole.UserRole + 5         # 信号名 str
DBC_PATH_ROLE = Qt.ItemDataRole.UserRole + 6    # DBC 绝对路径 str
MSG_FRAMES_ROLE = Qt.ItemDataRole.UserRole + 7  # 报文观测帧数 int
#: 外部台架数据信号的规范 key（`ext/<source_id>/<col>`）；非空时覆盖 ch/msg/sig 拼出的 key。
KEY_ROLE = Qt.ItemDataRole.UserRole + 8

#: 节点类型（存于 NODE_ROLE）。
NODE_CHANNEL, NODE_DBC, NODE_MESSAGE, NODE_SIGNAL = "channel", "dbc", "message", "signal"


class SignalFilterProxy(QSortFilterProxyModel):
    """多关键词 AND 搜索独立于互斥的全部 / 有数据 / 已选模式。"""

    filter_mode_changed = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setDynamicSortFilter(True)
        self.setRecursiveFilteringEnabled(False)
        self._keyword = ""
        self._terms: list[str] = []
        self._query = SignalQuery("")
        self._filter_mode = DbcFilterMode.ALL

    def _refilter(self) -> None:
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def set_keyword(self, text: str) -> None:
        cleaned = (text or "").strip().lower()
        self._keyword = cleaned
        self._terms = [term for term in cleaned.split() if term]
        self._query = SignalQuery(cleaned)
        self._refilter()

    def keyword(self) -> str:
        return self._keyword

    @property
    def filter_mode(self) -> DbcFilterMode:
        return self._filter_mode

    def set_filter_mode(self, mode: DbcFilterMode) -> None:
        if mode is not self._filter_mode:
            self._filter_mode = mode
            self._refilter()
            self.filter_mode_changed.emit(mode)

    def set_only_checked(self, enabled: bool) -> None:
        if enabled:
            self.set_filter_mode(DbcFilterMode.SELECTED)
        elif self._filter_mode is DbcFilterMode.SELECTED:
            self.set_filter_mode(DbcFilterMode.ALL)

    def set_hide_zero_frame(self, enabled: bool) -> None:
        if enabled:
            self.set_filter_mode(DbcFilterMode.HAS_DATA)
        elif self._filter_mode is DbcFilterMode.HAS_DATA:
            self.set_filter_mode(DbcFilterMode.ALL)

    def refresh_checked_rows(self) -> None:
        # A changed leaf can also change whether any of its ancestors are shown.
        if self._filter_mode is DbcFilterMode.SELECTED:
            self._refilter()

    def has_active_filter(self) -> bool:
        return bool(self._terms) or self._filter_mode is not DbcFilterMode.ALL

    def _matches_text(self, index: QModelIndex) -> bool:
        if not self._query:
            return True
        hay = str(index.data(TEXT_ROLE) or "")
        return self._query.matches(hay)

    def _matches_with_ancestors(self, index: QModelIndex) -> bool:
        if not self._query:
            return True
        if self._matches_text(index):
            return True
        parts = [str(index.data(TEXT_ROLE) or "")]
        parent = index.parent()
        while parent.isValid():
            p_text = str(parent.data(TEXT_ROLE) or "")
            if self._query.matches(p_text):
                return True
            if p_text:
                parts.append(p_text)
            parent = parent.parent()
        return self._query.matches(" ".join(parts))

    def _ancestor_matches_text(self, index: QModelIndex) -> bool:
        if not self._query:
            return False
        parent = index.parent()
        while parent.isValid():
            if self._matches_text(parent):
                return True
            parent = parent.parent()
        return False

    def _passes_node_filters(self, index: QModelIndex) -> bool:
        kind = index.data(NODE_ROLE)
        if self._filter_mode is DbcFilterMode.HAS_DATA:
            if kind == NODE_MESSAGE:
                return int(index.data(MSG_FRAMES_ROLE) or 0) > 0
            elif kind == NODE_SIGNAL:
                return int(index.parent().data(MSG_FRAMES_ROLE) or 0) > 0
        if self._filter_mode is DbcFilterMode.SELECTED:
            if kind == NODE_SIGNAL:
                state = index.data(Qt.ItemDataRole.CheckStateRole)
                return state in (Qt.CheckState.Checked.value, Qt.CheckState.Checked)
            elif kind == NODE_MESSAGE and self.sourceModel().rowCount(index) == 0:
                return False  # Raw message rows are not DBC signal selections.
        return True

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        if not self.has_active_filter():
            return True
        model = self.sourceModel()
        if model is None:
            return True
        index = model.index(source_row, 0, source_parent)
        if not index.isValid():
            return False
        if not self._passes_node_filters(index):
            return False
        kind = index.data(NODE_ROLE)
        row_count = model.rowCount(index)
        # 叶子节点（信号，或无子信号的报文）
        if kind == NODE_SIGNAL or (kind == NODE_MESSAGE and row_count == 0):
            if not self._query:
                return True
            return self._matches_with_ancestors(index)
        # 非叶子节点：有可见子节点即保留
        if any(self.filterAcceptsRow(row, index) for row in range(row_count)):
            return True
        # 无筛选开关（只看已选/隐藏0帧）时，无子节点的通道/DBC自身命中关键词仍保留
        if self._filter_mode is DbcFilterMode.ALL and self._terms:
            return self._matches_text(index) or self._ancestor_matches_text(index)
        return False


class SignalTreeView(QTreeView):
    """信号树视图：视图挂的是过滤代理模型，但全应用按**源模型索引**定位节点。

    Qt 6 起 ``QTreeView.isExpanded(index)`` 只认视图自己的模型（这里是
    :class:`SignalFilterProxy`），传入 ``signal_model`` 的索引一律返回 False；
    ``expand()`` / ``scrollTo()`` 同理。而“通道 / DBC 节点是否展开在 DBC 名称
    层级”这件事在代码与自检里都是拿源索引说话的，所以这层把外部传入的源索引
    先映射到代理侧再交给 Qt，避免调用方每处都手写 ``mapFromSource``。

    同时支持：
    * 预览模式 Option A：点击右侧眼睛热区仅发 ``eye_clicked``；悬停信号行发 ``signal_hovered``；
    * 拖拽信号/报文至「已选信号」栏或波形画布（``SIGNAL_DRAG_MIME``）；
    * 拖入外部 ``.dbc`` / ``.blf`` 文件时，悬停在通道行及其子节点上实时自动选中对应通道。
    """

    eye_clicked = Signal(QModelIndex)
    signal_hovered = Signal(QModelIndex)
    external_files_dropped = Signal(list, object)
    drop_channel_hovered = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered_sig_index: QModelIndex = QModelIndex()
        self._drop_hover_channel: int | None = None
        self._drop_enabled: bool = True
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def set_drops_enabled(self, enabled: bool) -> None:
        self._drop_enabled = bool(enabled)

    def _view_index(self, index: QModelIndex) -> QModelIndex:
        """把源模型索引映射到代理侧；不可见（被搜索框过滤）时返回无效索引。"""
        proxy = self.model()
        if not index.isValid():
            return index
        if index.model() is proxy or not isinstance(proxy, QSortFilterProxyModel):
            return index
        return proxy.mapFromSource(index)

    def isExpanded(self, index: QModelIndex) -> bool:  # noqa: N802 - 对齐 Qt 命名
        return super().isExpanded(self._view_index(index))

    def expand(self, index: QModelIndex) -> None:  # noqa: N802 - 对齐 Qt 命名
        super().expand(self._view_index(index))

    def scrollTo(self, index: QModelIndex,  # noqa: N802 - 对齐 Qt 命名
                 hint: QAbstractItemView.ScrollHint =
                 QAbstractItemView.ScrollHint.EnsureVisible) -> None:
        super().scrollTo(self._view_index(index), hint)

    def _hits_eye(self, index: QModelIndex, pos: QPoint) -> bool:
        if not index.isValid():
            return False
        delegate = self.itemDelegate()
        if not isinstance(delegate, CheckStateDelegate) or not delegate.show_eye:
            return False
        if index.data(PLOT_VIS_ROLE) is None:
            return False
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        if state not in (Qt.CheckState.Checked, Qt.CheckState.Checked.value):
            return False
        return CheckStateDelegate.eye_rect(self.visualRect(index)).contains(pos)

    def _hits_checkbox(self, index: QModelIndex, pos: QPoint) -> bool:
        if not index.isValid():
            return False
        if not CheckStateDelegate.applies(index):
            return False
        r = self.visualRect(index)
        return r.left() <= pos.x() <= r.left() + 26

    def _collect_signal_keys_from_index(self, view_index: QModelIndex,
                                        out: list[str], seen: set[str]) -> None:
        proxy = self.model()
        if proxy is None or not view_index.isValid():
            return
        if isinstance(proxy, QSortFilterProxyModel):
            src_index = proxy.mapToSource(view_index)
            src_model = proxy.sourceModel()
        else:
            src_index = view_index
            src_model = proxy
        if not isinstance(src_model, QStandardItemModel):
            return
        item = src_model.itemFromIndex(src_index)
        if item is None:
            return

        def _walk(node: QStandardItem) -> None:
            if node.data(NODE_ROLE) == NODE_SIGNAL:
                ch = node.data(CH_ROLE)
                msg = node.data(MSG_ROLE)
                sig = node.data(SIG_ROLE)
                if ch is not None and msg and sig:
                    key = f"ch{int(ch)}/{msg}/{sig}"
                    if key not in seen:
                        seen.add(key)
                        out.append(key)
                return
            for row in range(node.rowCount()):
                child = node.child(row)
                if child is not None:
                    _walk(child)

        _walk(item)

    def startDrag(self, supported_actions) -> None:  # noqa: N802 - Qt 命名
        del supported_actions
        keys: list[str] = []
        seen: set[str] = set()
        selected = self.selectionModel().selectedRows(0) if self.selectionModel() else []
        if not selected and self.currentIndex().isValid():
            selected = [self.currentIndex()]
        for idx in selected:
            self._collect_signal_keys_from_index(idx, keys, seen)
        if not keys:
            return
        mime = QMimeData()
        mime.setData(SIGNAL_DRAG_MIME, json.dumps(keys, ensure_ascii=False).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    @staticmethod
    def _external_urls_kind(mime: QMimeData) -> tuple[bool, bool, list[str]]:
        """返回 ``(has_dbc, has_blf_or_dir, local_paths)``。"""
        if not mime.hasUrls():
            return False, False, []
        has_dbc = False
        has_blf = False
        paths: list[str] = []
        for url in mime.urls():
            local = url.toLocalFile()
            if not local:
                continue
            low = local.lower()
            if low.endswith(".dbc"):
                has_dbc = True
                paths.append(local)
            elif _is_log_file(local) or os.path.isdir(local):
                has_blf = True
                paths.append(local)
        return has_dbc, has_blf, paths

    def _channel_index_at(self, viewport_pos: QPoint) -> tuple[int | None, QModelIndex]:
        """定位悬停坐标对应的顶层通道索引与通道号（悬停在通道/DBC/报文/信号任意子节点均可命中）。"""
        idx = self.indexAt(viewport_pos)
        if not idx.isValid():
            return None, QModelIndex()
        cur = idx
        while cur.parent().isValid():
            cur = cur.parent()
        ch_val = cur.data(CH_ROLE)
        if ch_val is None:
            ch_val = idx.data(CH_ROLE)
        if ch_val is None:
            return None, QModelIndex()
        try:
            return int(ch_val), cur
        except (TypeError, ValueError):
            return None, QModelIndex()

    def highlight_drop_at_viewport_pos(self, viewport_pos: QPoint) -> int | None:
        """拖拽悬停在树视口坐标上时实时高亮并选中对应通道行，同时支持边缘自动滚动。"""
        vh = self.viewport().height()
        if vh > 48:
            bar = self.verticalScrollBar()
            if viewport_pos.y() < 22 and bar.value() > bar.minimum():
                bar.setValue(bar.value() - 1)
            elif viewport_pos.y() > vh - 22 and bar.value() < bar.maximum():
                bar.setValue(bar.value() + 1)
        ch, ch_idx = self._channel_index_at(viewport_pos)
        if ch is not None and ch_idx.isValid():
            if self.currentIndex() != ch_idx:
                self.setCurrentIndex(ch_idx)
            sel_model = self.selectionModel()
            if sel_model is not None:
                from PySide6.QtCore import QItemSelectionModel
                sel_model.select(
                    ch_idx,
                    QItemSelectionModel.SelectionFlag.ClearAndSelect
                    | QItemSelectionModel.SelectionFlag.Rows,
                )
            if self._drop_hover_channel != ch:
                self._drop_hover_channel = ch
                self.drop_channel_hovered.emit(ch)
            self.viewport().update()
            return ch
        if self._drop_hover_channel is not None:
            self._drop_hover_channel = None
            self.drop_channel_hovered.emit(None)
        return None

    def drop_hover_channel(self) -> int | None:
        return self._drop_hover_channel

    def clear_drop_hover(self) -> None:
        if self._drop_hover_channel is not None:
            self._drop_hover_channel = None
            self.drop_channel_hovered.emit(None)
            self.viewport().update()

    def _drop_viewport_pos(self, event) -> QPoint:
        """兼容 QTreeView/viewport 坐标系，避免重复扣减内边距。"""
        pt = event.position().toPoint()
        if self.viewport().rect().contains(pt):
            return pt
        return self.viewport().mapFrom(self, pt)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._drop_enabled:
            event.ignore()
            return
        has_dbc, has_blf, _paths = self._external_urls_kind(event.mimeData())
        if has_dbc or has_blf:
            if has_dbc:
                self.highlight_drop_at_viewport_pos(self._drop_viewport_pos(event))
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._drop_enabled:
            event.ignore()
            return
        has_dbc, has_blf, _paths = self._external_urls_kind(event.mimeData())
        if has_dbc or has_blf:
            if has_dbc:
                self.highlight_drop_at_viewport_pos(self._drop_viewport_pos(event))
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.clear_drop_hover()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._drop_enabled:
            self.clear_drop_hover()
            event.ignore()
            return
        has_dbc, has_blf, paths = self._external_urls_kind(event.mimeData())
        if (has_dbc or has_blf) and paths:
            ch = None
            if has_dbc:
                vp_pos = self._drop_viewport_pos(event)
                # 仅当鼠标精准落在通道行/DBC 行本身时才直接绑定该通道；落在空白或展开后的信号子节点上时交由弹窗选择通道。
                idx = self.indexAt(vp_pos)
                if idx.isValid():
                    node_type = idx.data(NODE_ROLE)
                    if node_type in (NODE_CHANNEL, NODE_DBC):
                        ch = self.highlight_drop_at_viewport_pos(vp_pos)
            self.clear_drop_hover()
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=list(paths), c=ch: self.external_files_dropped.emit(p, c))
            return
        self.clear_drop_hover()
        event.ignore()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            index = self.indexAt(pos)
            if self._hits_eye(index, pos):
                self.eye_clicked.emit(index)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            index = self.indexAt(pos)
            if self._hits_eye(index, pos):
                self.eye_clicked.emit(index)
                event.accept()
                return
            if self._hits_checkbox(index, pos):
                # 点击复选框位置只按单击切换，不额外触发双击选中逻辑，避免连翻两次
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        if self._hits_eye(index, pos):
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if index.isValid() and index.data(NODE_ROLE) == NODE_SIGNAL:
            if index != self._hovered_sig_index:
                self._hovered_sig_index = index
                self.signal_hovered.emit(index)
        elif self._hovered_sig_index.isValid():
            self._hovered_sig_index = QModelIndex()
            self.signal_hovered.emit(QModelIndex())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if self._hovered_sig_index.isValid():
            self._hovered_sig_index = QModelIndex()
            self.signal_hovered.emit(QModelIndex())
        super().leaveEvent(event)
