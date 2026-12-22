#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主窗口通用模态对话框（``gui/main_dialogs.py``）。

包含：
* :class:`CacheSettingsDialog` — 磁盘缓存目录与上限配置弹窗
* :class:`PresetPickerDialog` — 预设配置加载 / 删除选择弹窗
* :class:`ShortcutsDialog` — 全局快捷键速查弹窗

所有弹窗均通过纯值参数与 ``QDialog.Accepted`` 结果方法交互，不直接访问主窗口私有状态。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n  # type: ignore
    import presets as preset_store  # type: ignore
    import theme_tokens  # type: ignore
    from blf_widgets import human_size  # type: ignore
except ImportError:
    from gui import i18n  # type: ignore
    from gui import presets as preset_store  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.blf_widgets import human_size  # type: ignore


def tune(widget, **props) -> None:
    """批量设置控件属性（setText / setObjectName / setRange …）；元组表示多参数。"""
    for name, value in props.items():
        setter = getattr(widget, "set" + name[0].upper() + name[1:])
        setter(*value) if isinstance(value, tuple) else setter(value)


class CacheSettingsDialog(QDialog):
    """帧缓存设置：上限 32..8192 MiB + 自定义缓存目录（空 = 系统临时目录）。

    校验失败**不弹错误框**：在对话框内就地显示红字，保持输入焦点不动。
    """

    def __init__(self, budget: int, cache_dir: str | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("帧缓存设置")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setSizeGripEnabled(True)
        self._values: tuple[int, str | None] = (
            int(budget), str(cache_dir) if cache_dir else None)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        self.spin_cache = QSpinBox(self)
        tune(self.spin_cache, range=(preset_store.CACHE_BUDGET_MIN_MB,
                                     preset_store.CACHE_BUDGET_MAX_MB),
             value=int(budget), suffix=" MiB")
        self.spin_cache.setToolTip(
            f"帧缓存磁盘上限，允许 {preset_store.CACHE_BUDGET_MIN_MB}.."
            f"{preset_store.CACHE_BUDGET_MAX_MB} MiB（默认 "
            f"{preset_store.DEFAULT_CACHE_BUDGET_MB} MiB）")
        form.addRow("帧缓存上限 (MiB)：", self.spin_cache)
        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.edit_cache_dir = QLineEdit(self)
        self.edit_cache_dir.setPlaceholderText("留空 = 系统临时目录")
        self.edit_cache_dir.setText(str(cache_dir) if cache_dir else "")
        self.edit_cache_dir.setToolTip("帧缓存落盘目录；留空时使用系统临时目录")
        dir_row.addWidget(self.edit_cache_dir, 1)
        self.btn_pick_dir = QPushButton("选择…", self)
        self.btn_pick_dir.clicked.connect(self._pick_dir)
        dir_row.addWidget(self.btn_pick_dir, 0)
        form.addRow("缓存目录：", dir_row)

        usage_row = QHBoxLayout()
        usage_row.setSpacing(8)
        self.lbl_usage = QLabel("", self)
        self.lbl_usage.setObjectName("hintLabel")
        usage_row.addWidget(self.lbl_usage, 1)
        self.btn_clear_cache = QPushButton("清理空闲缓存", self)
        self.btn_clear_cache.setObjectName("ghostButton")
        self.btn_clear_cache.clicked.connect(self._clear_cache)
        usage_row.addWidget(self.btn_clear_cache, 0)
        form.addRow("磁盘占用：", usage_row)

        outer.addLayout(form)
        hint = QLabel("设置保存后立即生效：下一次打开预览即使用新的上限 / 目录。")
        tune(hint, objectName="hintLabel", wordWrap=True)
        outer.addWidget(hint)
        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(f"color: {theme_tokens.current().error};")
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("保存", self)
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.clicked.connect(self.accept)
        buttons.addWidget(self.btn_save)
        outer.addLayout(buttons)
        self.edit_cache_dir.textChanged.connect(lambda _t: self._refresh_usage())
        self._refresh_usage()

    def _refresh_usage(self) -> None:
        raw_dir = self.edit_cache_dir.text().strip() or None
        total_bytes, count = preset_store.cache_dir_usage(raw_dir)
        self.lbl_usage.setText(f"{human_size(total_bytes)}（{count} 个缓存目录）")
        self.btn_clear_cache.setEnabled(count > 0)

    def _clear_cache(self) -> None:
        raw_dir = self.edit_cache_dir.text().strip() or None
        removed, freed, skipped = preset_store.clear_cache_dir(raw_dir)
        self._refresh_usage()
        note = f"已清理 {removed} 个缓存，释放 {human_size(freed)}"
        if skipped:
            note += f"（跳过 {skipped} 个正在使用中的缓存）"
        self.lbl_usage.setText(note)

    def _pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "选择帧缓存目录", self.edit_cache_dir.text().strip() or str(Path.home()))
        if chosen:
            self.edit_cache_dir.setText(chosen)

    def accept(self) -> None:  # noqa: D401 - QDialog 命名
        """保存前校验范围与目录可写性；非法值就地红字，不关闭对话框。"""
        budget = int(self.spin_cache.value())
        if not (preset_store.CACHE_BUDGET_MIN_MB <= budget
                <= preset_store.CACHE_BUDGET_MAX_MB):
            self.lbl_error.setText(
                f"帧缓存上限必须在 {preset_store.CACHE_BUDGET_MIN_MB}.."
                f"{preset_store.CACHE_BUDGET_MAX_MB} MiB 之间，当前为 {budget} MiB。")
            self.lbl_error.setVisible(True)
            self.spin_cache.setFocus()
            return
        raw_dir = self.edit_cache_dir.text().strip() or None
        if raw_dir and not preset_store.is_dir_writable(raw_dir):
            self.lbl_error.setText(f"缓存目录不可创建或无写入权限：{raw_dir}")
            self.lbl_error.setVisible(True)
            self.edit_cache_dir.setFocus()
            return
        self._values = (budget, raw_dir)
        self.lbl_error.clear()
        self.lbl_error.setVisible(False)
        super().accept()

    def values(self) -> tuple[int, str | None]:
        """返回 ``(cache_budget_mb, cache_dir|None)``（仅在 accept 后有效）。"""
        return self._values


class PresetPickerDialog(QDialog):
    """可搜索的配置预设选择器：显示名称、修改时间、DBC / 信号 / 标签页 / 参考线摘要。"""

    def __init__(
        self,
        presets: list,
        *,
        title: str = "选择配置",
        action_text: str = "确定",
        preview_reader=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 400)
        self.setMinimumSize(420, 300)
        self._presets = list(presets or [])
        self._filtered: list = []
        self._selected_preset = None
        self._meta_cache: dict[str, str] = {}
        self._preview_reader = preview_reader

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.edit_search = QLineEdit(self)
        self.edit_search.setPlaceholderText("搜索配置名、DBC 或导出格式…")
        self.edit_search.setClearButtonEnabled(True)
        root.addWidget(self.edit_search)

        self.list_widget = QListWidget(self)
        self.list_widget.setAlternatingRowColors(False)
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        root.addWidget(self.list_widget, 1)

        self.lbl_count = QLabel("", self)
        self.lbl_count.setObjectName("hintLabel")
        root.addWidget(self.lbl_count)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("ghostButton")
        self.btn_cancel.setFixedHeight(30)
        self.btn_ok = QPushButton(action_text, self)
        self.btn_ok.setObjectName("inlineActionBtn")
        self.btn_ok.setFixedHeight(30)
        self.btn_ok.setDefault(True)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_ok)
        root.addLayout(btn_row)

        self.edit_search.textChanged.connect(self._rebuild_list)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self._accept_current())
        self.list_widget.currentRowChanged.connect(self._sync_ok_state)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._accept_current)

        self._rebuild_list("")

    def _describe_preset(self, preset) -> tuple[str, str]:
        cache_key = str(getattr(preset, "path", preset.name))
        if cache_key in self._meta_cache:
            return preset.display, self._meta_cache[cache_key]
        dbc_cnt = len(getattr(preset, "dbc_by_channel", {}) or {})
        sel = getattr(preset, "selected", {}) or {}
        sig_cnt = sum(
            len(sigs)
            for msgs in sel.values()
            if isinstance(msgs, dict)
            for sigs in msgs.values()
            if isinstance(sigs, list)
        )
        export = getattr(preset, "export", {}) or {}
        fmt = str(export.get("export_format") or "csv").upper()
        hz = export.get("resample_hz")
        hz_txt = f" · {hz:g}Hz" if isinstance(hz, (int, float)) and hz > 0 else ""
        parts = [f"DBC {dbc_cnt}", f"信号 {sig_cnt}"]
        if callable(self._preview_reader):
            try:
                pv = self._preview_reader(preset.path) or {}
            except Exception:  # noqa: BLE001
                pv = {}
            tabs = pv.get("tabs") if isinstance(pv.get("tabs"), list) else []
            if len(tabs) > 1:
                parts.append(f"标签页 {len(tabs)}")
            refs = pv.get("reference_lines") if isinstance(pv.get("reference_lines"), list) else []
            if refs:
                parts.append(f"参考线 {len(refs)}")
            calcs = pv.get("computed_signals") if isinstance(pv.get("computed_signals"), list) else []
            if calcs:
                parts.append(f"计算 {len(calcs)}")
        parts.append(f"{fmt}{hz_txt}")
        detail = " · ".join(parts)
        self._meta_cache[cache_key] = detail
        return preset.display, detail

    def _rebuild_list(self, query: str) -> None:
        needle = str(query or "").strip().lower()
        self.list_widget.clear()
        self._filtered = []
        for preset in self._presets:
            title_txt, detail_txt = self._describe_preset(preset)
            dbc_names = " ".join(
                os.path.basename(str(p)) for p in (getattr(preset, "dbc_by_channel", {}) or {}).values()
            ).lower()
            hay = f"{preset.name} {title_txt} {detail_txt} {dbc_names}".lower()
            if needle and needle not in hay:
                continue
            self._filtered.append(preset)
            item = QListWidgetItem(f"{title_txt}\n{detail_txt}")
            item.setData(Qt.ItemDataRole.UserRole, preset)
            item.setSizeHint(QSize(0, 46))
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
        self.lbl_count.setText(f"共 {len(self._filtered)} / {len(self._presets)} 个配置")
        self._sync_ok_state()

    def _sync_ok_state(self, *_args) -> None:
        self.btn_ok.setEnabled(self.list_widget.currentRow() >= 0)

    def _accept_current(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._filtered):
            self._selected_preset = self._filtered[row]
            self.accept()

    def selected_preset(self):
        return self._selected_preset

    @classmethod
    def pick(
        cls,
        parent: QWidget | None,
        presets: list,
        *,
        title: str = "选择配置",
        action_text: str = "确定",
        preview_reader=None,
    ):
        dlg = cls(
            presets,
            title=title,
            action_text=action_text,
            preview_reader=preview_reader,
            parent=parent,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return dlg.selected_preset()
        return None


class ShortcutsDialog(QDialog):
    """快捷键与操作速查面板。"""

    _SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
        (
            "文件与工作区",
            [
                ("Ctrl + O", "添加 BLF / ASC / DAT 日志文件"),
                ("Ctrl + S", "保存当前配置预设"),
                ("F5", "解析信号（扫描 BLF + 解析 DBC）"),
                ("Ctrl + F / Ctrl + K", "聚焦信号搜索框"),
                ("Ctrl + B", "折叠 / 展开左侧数据源栏"),
                ("Ctrl + 1 / Alt + 1", "切换到「波形分析」工作区"),
                ("Ctrl + 2 / Alt + 2", "切换到「批量导出」工作区"),
                ("Ctrl + Enter", "预览模式下刷新波形；批量导出模式下开始导出"),
                ("Ctrl + ,", "打开全局设置抽屉"),
                ("Ctrl + Q", "退出应用"),
                ("拖入 .blf/.asc/.dat/.dbc/.json", "快速添加日志、绑定 DBC 或导入配置"),
                ("F1 / Ctrl + /", "打开本快捷键速查"),
            ],
        ),
        (
            "多标签页视图",
            [
                ("Ctrl + T", "新建视图标签页"),
                ("Ctrl + W", "关闭当前标签页（保留至少 1 个）"),
                ("Ctrl + Tab / Ctrl + Shift + Tab", "切换到下 / 上一个标签页"),
                ("双击标签标题", "重命名标签页"),
                ("拖拽标签", "调整标签页顺序"),
            ],
        ),
        (
            "波形画布与已选信号",
            [
                ("R / F", "全量适配时间轴与 Y 轴范围"),
                ("Ctrl + Z / Ctrl + Y", "撤销 / 重做视图缩放"),
                ("Ctrl + Shift + C", "复制当前波形截图到剪贴板"),
                ("M", "最大化 / 还原波形画布"),
                ("鼠标滚轮 / 触摸板捏合", "以指针为中心水平缩放时间轴"),
                ("左键框选", "放大到选中时间区间"),
                ("右键 / 中键拖动", "水平平移波形"),
                ("Shift + 滚轮", "垂直缩放当前通道 Y 轴"),
                ("双击波形画布", "复位时间轴与 Y 轴范围"),
                ("双击已选信号", "独奏该曲线 / 再次双击还原"),
                ("右键已选信号", "自定义单位与小数位 / 编辑计算信号 / 移出"),
                ("Delete / Backspace", "移出已选列表中的高亮信号（支持撤销）"),
            ],
        ),
    ]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("快捷键与操作速查")
        self.resize(560, 480)
        self.setMinimumSize(460, 360)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        hdr = QLabel("快捷键与常用交互速查", self)
        hdr.setObjectName("settingsDrawerTitle")
        root.addWidget(hdr)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(scroll)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 6, 0)
        bl.setSpacing(12)

        for section_title, rows in self._SECTIONS:
            sec_lbl = QLabel(section_title, body)
            sec_lbl.setObjectName("settingsSectionLabel")
            bl.addWidget(sec_lbl)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            for idx, (keys, desc) in enumerate(rows):
                k_lbl = QLabel(keys, body)
                k_lbl.setObjectName("presetPill")
                k_lbl.setStyleSheet("padding: 2px 8px; border-radius: 4px; font-family: monospace;")
                d_lbl = QLabel(desc, body)
                d_lbl.setWordWrap(True)
                grid.addWidget(k_lbl, idx, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                grid.addWidget(d_lbl, idx, 1)
            grid.setColumnStretch(1, 1)
            bl.addLayout(grid)

        bl.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_close = QPushButton("关闭", self)
        btn_close.setObjectName("inlineActionBtn")
        btn_close.setFixedHeight(30)
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        root.addLayout(footer)
        i18n.translate_widget_tree(self)


class _NumericTableItem(QTableWidgetItem):
    """支持按真实数值而非字典序排序的表格单元格。"""

    def __init__(self, text: str, sort_value: float | None = None) -> None:
        super().__init__(text)
        self._sort_value = sort_value

    def __lt__(self, other: QTableWidgetItem) -> bool:  # noqa: D105
        if isinstance(other, _NumericTableItem):
            a, b = self._sort_value, other._sort_value
            if a is not None and b is not None:
                return a < b
            if a is not None:
                return True
            if b is not None:
                return False
        return super().__lt__(other)


class SignalStatsDialog(QDialog):
    """信号统计分析汇总弹窗（复用波形画布已计算的信号统计指标）。"""

    def __init__(
        self,
        rows: list[dict],
        *,
        window_label: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("signalStatsDialog")
        self.setWindowTitle("信号统计分析")
        self.resize(780, 480)
        self.setMinimumSize(620, 340)
        self._rows = list(rows or [])

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("信号统计汇总", self)
        title.setObjectName("settingsDrawerTitle")
        head.addWidget(title, 0)

        sub_text = window_label.strip() or f"{len(self._rows)} 个信号"
        self.lbl_meta = QLabel(sub_text, self)
        self.lbl_meta.setObjectName("hintLabel")
        head.addWidget(self.lbl_meta, 1)

        self.edit_filter = QLineEdit(self)
        self.edit_filter.setPlaceholderText("筛选信号名称或通道…")
        self.edit_filter.setClearButtonEnabled(True)
        self.edit_filter.setFixedWidth(210)
        self.edit_filter.textChanged.connect(self._apply_filter)
        head.addWidget(self.edit_filter, 0)
        root.addLayout(head)

        headers = ["信号", "来源", "单位", "采样点", "最小值", "均值", "最大值", "跨度 (Δ)"]
        self.table = QTableWidget(0, len(headers), self)
        self.table.setObjectName("statsSummaryTable")
        self.table.setHorizontalHeaderLabels([i18n.tr(h) for h in headers])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        hdr = self.table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setMinimumSectionSize(64)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        for col in range(2, len(headers)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(1, 130)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.lbl_copy_status = QLabel("", self)
        self.lbl_copy_status.setObjectName("hintLabel")
        footer.addWidget(self.lbl_copy_status, 1)

        self.btn_copy = QPushButton("复制统计表", self)
        self.btn_copy.setObjectName("ghostButton")
        self.btn_copy.setFixedHeight(30)
        self.btn_copy.clicked.connect(self._copy_tsv)
        footer.addWidget(self.btn_copy, 0)

        btn_close = QPushButton("关闭", self)
        btn_close.setObjectName("inlineActionBtn")
        btn_close.setFixedHeight(30)
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close, 0)
        root.addLayout(footer)

        self._populate()
        i18n.translate_widget_tree(self)
        self.table.setHorizontalHeaderLabels([i18n.tr(h) for h in headers])

    @staticmethod
    def _fmt(val: object, decimals: int | None = None) -> tuple[str, float | None]:
        try:
            f = float(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return "—", None
        if f != f:  # NaN
            return "—", None
        if decimals is not None and 0 <= int(decimals) <= 8:
            return f"{f:.{int(decimals)}f}", f
        if abs(f) >= 1e6 or (0 < abs(f) < 1e-4):
            return f"{f:.4g}", f
        return f"{f:.4f}".rstrip("0").rstrip(".") or "0", f

    def _populate(self) -> None:
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self._rows))
        right_align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for r, row in enumerate(self._rows):
            name_item = QTableWidgetItem(str(row.get("label") or row.get("key") or ""))
            color_hex = str(row.get("color") or "")
            if color_hex:
                pm = QPixmap(10, 10)
                pm.fill(Qt.GlobalColor.transparent)
                pm.fill(QColor(color_hex))
                name_item.setIcon(QIcon(pm))
            self.table.setItem(r, 0, name_item)

            src_item = QTableWidgetItem(str(row.get("source") or "—"))
            self.table.setItem(r, 1, src_item)

            unit_item = QTableWidgetItem(str(row.get("unit") or ""))
            self.table.setItem(r, 2, unit_item)

            cnt = row.get("count")
            try:
                cnt_int = int(cnt) if cnt is not None else None
            except (TypeError, ValueError):
                cnt_int = None
            cnt_item = _NumericTableItem(f"{cnt_int:,}" if cnt_int is not None else "—",
                                         float(cnt_int) if cnt_int is not None else None)
            cnt_item.setTextAlignment(right_align)
            self.table.setItem(r, 3, cnt_item)

            dec = row.get("decimals")
            for col_idx, field in ((4, "min"), (5, "mean"), (6, "max"), (7, "span")):
                txt, num = self._fmt(row.get(field), dec)
                it = _NumericTableItem(txt, num)
                it.setTextAlignment(right_align)
                self.table.setItem(r, col_idx, it)
        self.table.setSortingEnabled(True)

    def _apply_filter(self, needle: str) -> None:
        q = needle.strip().lower()
        for r in range(self.table.rowCount()):
            if not q:
                self.table.setRowHidden(r, False)
                continue
            row_text = " ".join(
                (self.table.item(r, c).text() if self.table.item(r, c) else "")
                for c in (0, 1, 2)
            ).lower()
            self.table.setRowHidden(r, q not in row_text)

    def _copy_tsv(self) -> None:
        cols = self.table.columnCount()
        lines = ["\t".join(
            self.table.horizontalHeaderItem(c).text() if self.table.horizontalHeaderItem(c) else ""
            for c in range(cols)
        )]
        for r in range(self.table.rowCount()):
            if self.table.isRowHidden(r):
                continue
            lines.append("\t".join(
                self.table.item(r, c).text() if self.table.item(r, c) else ""
                for c in range(cols)
            ))
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
        i18n.set_text(self.lbl_copy_status, "已复制统计表到剪贴板")


class AboutDialog(QDialog):
    """商业化关于软件弹窗：版本、内核与运行环境信息及快捷操作。"""

    def __init__(
        self,
        info: dict,
        *,
        on_copy_diagnostics=None,
        on_open_github=None,
        on_check_updates=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aboutDialog")
        self.setWindowTitle("关于 Fast BLF Converter")
        self.setModal(True)
        self.setMinimumSize(440, 300)
        self.resize(480, 360)
        self.setSizeGripEnabled(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        hero = QHBoxLayout()
        hero.setSpacing(12)
        badge = QLabel("FBC", self)
        badge.setObjectName("brandMark")
        badge.setProperty("i18nSkip", True)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(44, 44)
        hero.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        lbl_name = QLabel("Fast BLF Converter", self)
        lbl_name.setObjectName("settingsDrawerTitle")
        lbl_name.setProperty("i18nSkip", True)
        title_col.addWidget(lbl_name)

        ver = str(info.get("version") or "—")
        lbl_ver = QLabel(f"v{ver}", self)
        lbl_ver.setObjectName("hintLabel")
        lbl_ver.setProperty("i18nSkip", True)
        title_col.addWidget(lbl_ver)

        lbl_desc = QLabel("面向汽车电子 CAN / CAN-FD 总线日志的高性能波形分析与批量转换工具", self)
        lbl_desc.setObjectName("hintLabel")
        lbl_desc.setWordWrap(True)
        title_col.addWidget(lbl_desc)
        hero.addLayout(title_col, 1)
        root.addLayout(hero)

        card = QFrame(self)
        card.setObjectName("drawerCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        meta_rows = [
            ("Rust 核心引擎", f"fast_blf_core v{info.get('kernel_version', '—')}"),
            ("Python / Qt", f"Python {info.get('python_version', '—')} · PySide6 {info.get('qt_version', '—')}"),
            ("运行平台", str(info.get("platform") or "—")),
        ]
        for idx, (k, v) in enumerate(meta_rows):
            kl = QLabel(k, card)
            kl.setObjectName("fieldLabel")
            vl = QLabel(v, card)
            vl.setProperty("i18nSkip", True)
            vl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(kl, idx, 0)
            grid.addWidget(vl, idx, 1)
        grid.setColumnStretch(1, 1)
        root.addWidget(card)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        if on_copy_diagnostics is not None:
            btn_diag = QPushButton("复制诊断信息", self)
            btn_diag.setObjectName("ghostButton")
            btn_diag.setFixedHeight(30)
            btn_diag.clicked.connect(on_copy_diagnostics)
            footer.addWidget(btn_diag)
        if on_check_updates is not None:
            btn_upd = QPushButton("检查更新", self)
            btn_upd.setObjectName("ghostButton")
            btn_upd.setFixedHeight(30)
            btn_upd.clicked.connect(on_check_updates)
            footer.addWidget(btn_upd)
        if on_open_github is not None:
            btn_gh = QPushButton("GitHub ↗", self)
            btn_gh.setObjectName("ghostButton")
            btn_gh.setProperty("i18nSkip", True)
            btn_gh.setFixedHeight(30)
            btn_gh.clicked.connect(on_open_github)
            footer.addWidget(btn_gh)
        footer.addStretch(1)
        btn_close = QPushButton("关闭", self)
        btn_close.setObjectName("inlineActionBtn")
        btn_close.setFixedHeight(30)
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        root.addLayout(footer)
        i18n.translate_widget_tree(self)
