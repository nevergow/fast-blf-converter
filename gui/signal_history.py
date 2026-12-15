#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""高频信号历史记录与建议气泡栏（本地存储，不污染预设扫描）。

特性：
* 每次勾选/预览/导出信号时按时间衰减权重累加分数（半衰期 30 天，越近期权重越高）；
* 匹配当前 DBC 时优先精确匹配 ``ch{ch}/{msg}/{sig}``，换了 DBC 版本后自动降级按信号名 ``sig`` 匹配；
* 支持右键「不再建议此信号」、全局开关与「清空记录」；
* 气泡栏采用自适应换行的流式布局，紧凑展示 6~10 个当前 DBC 中存在的高频信号。
"""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import presets as preset_store  # type: ignore
except ImportError:
    from gui import presets as preset_store  # type: ignore

HISTORY_FILENAME = "signal_history.v1"
HALF_LIFE_DAYS = 30.0
MAX_STORED_ENTRIES = 500


def _history_path() -> Path | None:
    try:
        return Path(preset_store.config_dir()) / HISTORY_FILENAME
    except Exception:  # noqa: BLE001
        return None


def _parse_key(key: str) -> tuple[str, str, str]:
    """拆分 ``ch{ch}/{msg}/{sig}`` → ``(ch_str, msg, sig)``。"""
    parts = str(key or "").split("/", 2)
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    return "", "", str(key or "")


def _decayed_score(score: float, last_used: float, now: float) -> float:
    dt_days = max(0.0, (now - float(last_used or 0.0)) / 86400.0)
    return float(score or 0.0) * math.pow(0.5, dt_days / HALF_LIFE_DAYS)


class SignalHistoryStore:
    """高频信号本地持久化存储。"""

    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = Path(path) if path is not None else None
        self._entries: dict[str, dict] = {}
        self._dismissed: set[str] = set()
        self.load()

    def _path(self) -> Path | None:
        return self._explicit_path if self._explicit_path is not None else _history_path()

    def load(self) -> None:
        path = self._path()
        self._entries = {}
        self._dismissed = set()
        if path is None:
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        entries = raw.get("entries")
        if isinstance(entries, dict):
            for k, v in entries.items():
                if isinstance(k, str) and isinstance(v, dict):
                    self._entries[k] = {
                        "count": max(0, int(v.get("count", 0) or 0)),
                        "score": max(0.0, float(v.get("score", 0.0) or 0.0)),
                        "last_used": float(v.get("last_used", 0.0) or 0.0),
                        "signal": str(v.get("signal") or _parse_key(k)[2]),
                        "message": str(v.get("message") or _parse_key(k)[1]),
                    }
        dismissed = raw.get("dismissed")
        if isinstance(dismissed, list):
            self._dismissed = {str(x) for x in dismissed if isinstance(x, str) and x}

    def save(self) -> None:
        path = self._path()
        if path is None:
            return
        # 裁剪最旧低分条目，避免文件无限增长
        if len(self._entries) > MAX_STORED_ENTRIES:
            now = time.time()
            ranked = sorted(
                self._entries.items(),
                key=lambda kv: _decayed_score(kv[1]["score"], kv[1]["last_used"], now),
                reverse=True,
            )[:MAX_STORED_ENTRIES]
            self._entries = dict(ranked)
        payload = {
            "version": 1,
            "entries": self._entries,
            "dismissed": sorted(self._dismissed),
        }
        tmp = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass

    def record(self, keys: list[str] | set[str], *, weight: float = 1.0,
               now: float | None = None, save: bool = True) -> None:
        """记录一组信号的使用频次与近期权重。"""
        ts = time.time() if now is None else float(now)
        changed = False
        for raw_key in keys:
            key = str(raw_key or "").strip()
            if not key or key.startswith("calc/"):
                continue
            _ch, msg, sig = _parse_key(key)
            if not sig:
                continue
            cur = self._entries.get(key)
            if cur is None:
                self._entries[key] = {
                    "count": 1,
                    "score": float(weight),
                    "last_used": ts,
                    "signal": sig,
                    "message": msg,
                }
            else:
                decayed = _decayed_score(cur["score"], cur["last_used"], ts)
                cur["count"] = int(cur.get("count", 0)) + 1
                cur["score"] = round(decayed + float(weight), 4)
                cur["last_used"] = ts
                cur["signal"] = sig
                cur["message"] = msg
            changed = True
        if changed and save:
            self.save()

    def dismiss(self, key: str, *, save: bool = True) -> None:
        """将某个信号加入「不再建议」列表（同时屏蔽完整 key 与其信号名）。"""
        key = str(key or "").strip()
        if not key:
            return
        self._dismissed.add(key)
        _ch, _msg, sig = _parse_key(key)
        if sig:
            self._dismissed.add(sig)
        if save:
            self.save()

    def clear(self, *, save: bool = True) -> None:
        """清空全部历史记录与屏蔽列表。"""
        self._entries.clear()
        self._dismissed.clear()
        if save:
            self.save()

    def entry_count(self) -> int:
        return len(self._entries)

    def suggest(
        self,
        catalog_keys: list[str],
        *,
        exclude_keys: set[str] | None = None,
        limit: int = 8,
        now: float | None = None,
        catalog_set: set[str] | dict[str, object] | None = None,
        by_sig_name: dict[str, list[str]] | None = None,
    ) -> list[dict]:
        """根据当前 DBC 可用信号列表返回排序后的建议项。

        每项含 ``{"key", "signal", "message", "score", "count", "exact"}``。
        匹配优先级：
        1. 精确匹配 ``ch{ch}/{msg}/{sig}``；
        2. 兜底匹配信号名 ``sig``（适配 DBC 升级换报文/换通道）。
        """
        if not self._entries:
            return []
        if catalog_set is None and not catalog_keys:
            return []
        ts = time.time() if now is None else float(now)
        excluded = set(exclude_keys or set())

        if catalog_set is None or by_sig_name is None:
            cat_set: set[str] = set()
            sig_map: dict[str, list[str]] = {}
            for ck in catalog_keys:
                k = str(ck or "").strip()
                if not k:
                    continue
                cat_set.add(k)
                _ch, _msg, sig = _parse_key(k)
                if sig:
                    sig_map.setdefault(sig, []).append(k)
        else:
            cat_set = catalog_set  # type: ignore[assignment]
            sig_map = by_sig_name

        # 每个目标 catalog_key 取最高得分
        best: dict[str, dict] = {}
        for hist_key, rec in self._entries.items():
            sig_name = str(rec.get("signal") or _parse_key(hist_key)[2])
            if hist_key in self._dismissed or sig_name in self._dismissed:
                continue
            score = _decayed_score(rec.get("score", 0.0), rec.get("last_used", 0.0), ts)
            if score <= 1e-4:
                continue
            count = int(rec.get("count", 0) or 0)
            target_key = None
            exact = False
            if hist_key in cat_set:
                target_key = hist_key
                exact = True
            elif sig_name and sig_name in sig_map:
                # 优先挑未被勾选的那个同名信号
                candidates = sig_map[sig_name]
                target_key = next((c for c in candidates if c not in excluded), candidates[0])
                exact = False
            if not target_key or target_key in excluded or target_key in self._dismissed:
                continue
            effective_score = score * (1.05 if exact else 0.95)
            prev = best.get(target_key)
            if prev is None or effective_score > prev["score"]:
                _ch, msg, sig = _parse_key(target_key)
                best[target_key] = {
                    "key": target_key,
                    "signal": sig or target_key,
                    "message": msg,
                    "score": effective_score,
                    "count": count,
                    "exact": exact,
                }

        ranked = sorted(best.values(), key=lambda item: (-item["score"], -item["count"], item["signal"]))
        return ranked[:max(1, int(limit))]


# ---------------------------------------------------------------------------
# 自适应换行流式布局（Qt 官方 FlowLayout 模式）
# ---------------------------------------------------------------------------
class _FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, margin: int = 0,
                 h_spacing: int = 4, v_spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self._h_space = int(h_spacing)
        self._v_space = int(v_spacing)
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_h > 0:
                x = eff.x()
                y = y + line_h + self._v_space
                next_x = x + hint.width() + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class FrequentSignalsBar(QFrame):
    """信号树上方的高频信号建议气泡条。"""

    signal_clicked = Signal(str)
    signal_dismissed = Signal(str)
    hide_bar_requested = Signal()
    clear_history_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("frequentSignalsBar")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._enabled: bool = True
        self._suggestions: list[dict] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 5, 8, 6)
        outer.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(4)
        self._title = QLabel("常用信号", self)
        self._title.setObjectName("frequentSignalsTitle")
        hdr.addWidget(self._title, 0)
        hdr.addStretch(1)
        self._btn_hide = QToolButton(self)
        self._btn_hide.setObjectName("frequentHideBtn")
        self._btn_hide.setText("隐藏")
        self._btn_hide.setToolTip("关闭高频信号建议（可在全局设置中重新开启）")
        self._btn_hide.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_hide.setFixedHeight(18)
        self._btn_hide.clicked.connect(self.hide_bar_requested.emit)
        hdr.addWidget(self._btn_hide, 0)
        outer.addLayout(hdr)

        self._chips_wrap = QWidget(self)
        self._flow = _FlowLayout(self._chips_wrap, margin=0, h_spacing=5, v_spacing=4)
        outer.addWidget(self._chips_wrap)

        self.setVisible(False)

    def set_feature_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.setVisible(self._enabled and bool(self._suggestions))

    def suggestions(self) -> list[dict]:
        return list(self._suggestions)

    def set_suggestions(self, items: list[dict]) -> None:
        self._suggestions = list(items or [])
        while self._flow.count() > 0:
            it = self._flow.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.deleteLater()
        if not self._enabled or not self._suggestions:
            self.setVisible(False)
            return
        for item in self._suggestions:
            key = str(item.get("key") or "")
            sig = str(item.get("signal") or key)
            msg = str(item.get("message") or "")
            cnt = int(item.get("count", 0) or 0)
            btn = QToolButton(self._chips_wrap)
            btn.setObjectName("frequentChip")
            btn.setText(f"+ {sig}")
            btn.setFixedHeight(22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            tip = f"点击快速勾选：{key}"
            if msg:
                tip += f"\n报文：{msg}"
            if cnt > 0:
                tip += f"\n历史使用：{cnt} 次（右键可不再建议）"
            btn.setToolTip(tip)
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.clicked.connect(lambda _c=False, k=key: self.signal_clicked.emit(k))
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, k=key, s=sig: self._show_chip_menu(b.mapToGlobal(pos), k, s)
            )
            self._flow.addWidget(btn)
        self.setVisible(True)
        self._chips_wrap.updateGeometry()
        self.updateGeometry()

    def _show_chip_menu(self, global_pos: QPoint, key: str, sig_name: str) -> None:
        menu = QMenu(self)
        act_add = menu.addAction(f"添加信号「{sig_name}」")
        act_add.triggered.connect(lambda _c=False, k=key: self.signal_clicked.emit(k))
        act_dismiss = menu.addAction(f"不再建议「{sig_name}」")
        act_dismiss.triggered.connect(lambda _c=False, k=key: self.signal_dismissed.emit(k))
        menu.addSeparator()
        act_clear = menu.addAction("清空全部常用记录")
        act_clear.triggered.connect(self.clear_history_requested.emit)
        act_hide = menu.addAction("关闭常用信号建议")
        act_hide.triggered.connect(self.hide_bar_requested.emit)
        menu.exec(global_pos)
