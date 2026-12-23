"""拖拽目标分流与高亮反馈(从 main.py 拆出,便于单测)。

按文件后缀把一次拖拽映射到对应的 UI 目标:
  - .blf/.dat/.mdf/.mf4(以及目录) -> "BLF 文件" 分组
  - .dbc -> "DBC 信号" 分组
  - .csv/.tsv/.xlsx/.xls -> "其他数据" 分组(绝不落到 BLF 分组)
  - .fbc -> 整个窗口提示"打开工程"
  - .json -> 既有预设导入逻辑(不单独高亮)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable, Optional

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QLabel, QWidget

BLF_EXTENSIONS = (".blf", ".dat", ".mdf", ".mf4")
DBC_EXTENSIONS = (".dbc",)
EXTERNAL_EXTENSIONS = (".csv", ".tsv", ".xlsx", ".xls")
PROJECT_EXTENSIONS = (".fbc",)
PRESET_EXTENSIONS = (".json",)


@dataclass(frozen=True)
class DropTargets:
    """一次拖拽命中的目标分组(可同时命中多个,例如混合拖入)。"""

    blf: bool = False
    dbc: bool = False
    external: bool = False
    fbc: bool = False
    preset: bool = False

    @property
    def any(self) -> bool:
        return self.blf or self.dbc or self.external or self.fbc or self.preset


def classify_drop_paths(paths: Iterable[Optional[str]]) -> DropTargets:
    """只依据后缀/目录判断拖拽高亮目标;不访问文件内容。"""
    hit = {
        "blf": False,
        "dbc": False,
        "external": False,
        "fbc": False,
        "preset": False,
    }
    for raw in paths:
        if not raw:
            continue
        text = str(raw)
        suffix = os.path.splitext(text)[1].lower()
        if suffix in BLF_EXTENSIONS or os.path.isdir(text):
            hit["blf"] = True
        elif suffix in DBC_EXTENSIONS:
            hit["dbc"] = True
        elif suffix in EXTERNAL_EXTENSIONS:
            hit["external"] = True
        elif suffix in PROJECT_EXTENSIONS:
            hit["fbc"] = True
        elif suffix in PRESET_EXTENSIONS:
            hit["preset"] = True
    return DropTargets(**hit)


def set_widget_drop_active(widget: Optional[QWidget], active: bool) -> None:
    """设置 QSS 动态属性 ``dropActive`` 并刷新样式(避免整窗重绘)。"""
    if widget is None:
        return
    value = bool(active)
    if bool(widget.property("dropActive")) == value:
        return
    widget.setProperty("dropActive", value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class ProjectDropOverlay(QLabel):
    """拖入 .fbc 时覆盖整个主窗口的轻提示层(不拦截鼠标事件)。"""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self._host = host
        self.setObjectName("fbcDropOverlay")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setText("松开鼠标,打开 .fbc 工程")
        self.setWordWrap(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()
        host.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt override
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
        return super().eventFilter(obj, event)

    def show_hint(self, text: Optional[str] = None) -> None:
        if text:
            self.setText(text)
        self.setGeometry(self._host.rect())
        self.raise_()
        self.show()

    def hide_hint(self) -> None:
        if self.isVisible():
            self.hide()
