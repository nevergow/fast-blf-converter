"""Stage C (C1/C3): External Bench Data Manager & collapsible sidebar group panel.

Provides:
- `ExternalSourceRecord` + `ExternalSourceManager`: manages `.xlsx`/`.csv` sources,
  canonical signal keys (`ext/<source_id>/<col_slug>`), Rust PlotSession loading,
  in-memory O(N) `Δt` offset shifting without re-decoding disk/BLF, and unified signal catalog entries.
- `ExternalDataPanel`: body of the left-sidebar `"其他数据"` group displaying
  loaded/pending files, selected sheet, signal count, current `Δt`, and `"改配方"` / `"调偏移 Δt"` buttons.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    from gui import i18n, theme_tokens
    from gui import icons as ui_icons
    from gui import external_signal_tree
except ImportError:
    import i18n
    import theme_tokens
    import icons as ui_icons
    import external_signal_tree

EXTERNAL_EXTENSIONS = {".xlsx", ".xls", ".csv", ".tsv"}


def is_external_data_path(path: str | Path) -> bool:
    return Path(path).suffix.lower() in EXTERNAL_EXTENSIONS


def slugify_col(name: str, index: int) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]+", "_", str(name or "").strip()).strip("_")
    return cleaned[:48] if cleaned else f"col_{index}"


@dataclass
class ExternalSourceRecord:
    source_id: str
    path: str
    recipe: dict[str, Any]
    file_sha256: str = ""
    sheet_name: str | None = None
    origin_unix_s: float | None = None
    time_offset_s: float = 0.0
    is_relative: bool = False
    status: str = "ready"  # "ready" | "pending" | "missing" | "error"
    error_message: str = ""
    parsed_rows: int = 0
    failed_time_rows: int = 0
    signals: list[dict[str, Any]] = field(default_factory=list)

    def build_load_spec(self) -> dict[str, Any]:
        tc = self.recipe["time_config"]
        cols_spec: list[dict[str, Any]] = []
        used_slugs: set[str] = set()
        for c in self.recipe["columns"]:
            slug = slugify_col(c["name"], int(c["index"]))
            if slug in used_slugs:
                slug = f"{slug}_{c['index']}"
            used_slugs.add(slug)
            cols_spec.append(
                {
                    "index": int(c["index"]),
                    "key": f"ext/{self.source_id}/{slug}",
                    "name": str(c["name"]),
                    "unit": str(c.get("unit") or ""),
                }
            )
        return {
            "source_id": self.source_id,
            "path": self.path,
            "sheet_name": self.sheet_name or self.recipe.get("sheet_name"),
            "encoding": self.recipe.get("encoding", "auto"),
            "delimiter": self.recipe.get("delimiter", "auto"),
            "header_row": int(self.recipe["header_row"]),
            "data_start_row": int(self.recipe.get("data_start_row", int(self.recipe["header_row"]) + 1)),
            "cleaning": dict(self.recipe.get("cleaning") or {}),
            "time_col_index": int(tc["col_index"]),
            "date_col_index": tc.get("date_col_index"),
            "time_format": str(tc["format"]),
            "timezone_offset_s": int(tc.get("timezone_offset_s", 0)),
            "origin_unix_s": self.origin_unix_s,
            "time_offset_s": float(self.time_offset_s),
            "columns": cols_spec,
        }


class ExternalSourceManager:
    """Tracks external Excel/CSV sources and synchronizes them into any active Rust PlotSession."""

    def __init__(self) -> None:
        self._sources: dict[str, ExternalSourceRecord] = {}
        self._order: list[str] = []

    def list_sources(self) -> list[ExternalSourceRecord]:
        return [self._sources[sid] for sid in self._order if sid in self._sources]

    def get(self, source_id: str) -> ExternalSourceRecord | None:
        return self._sources.get(source_id)

    def new_source_id(self, path: str | Path) -> str:
        stem = slugify_col(Path(path).stem, 0)[:20] or "ext"
        return f"{stem}_{uuid.uuid4().hex[:6]}"

    def add_or_update(self, rec: ExternalSourceRecord, session: Any | None = None) -> dict[str, Any] | None:
        if rec.source_id not in self._sources:
            self._order.append(rec.source_id)
        self._sources[rec.source_id] = rec
        if session is not None and rec.status != "missing":
            return self.load_into_session(rec.source_id, session)
        if rec.status == "ready":
            # Not loaded into a live session yet: never report "Loaded" with
            # an empty signal list. A later session attach retries loading.
            rec.status = "pending"
        return None

    def load_into_session(self, source_id: str, session: Any) -> dict[str, Any]:
        rec = self._sources[source_id]
        try:
            spec = rec.build_load_spec()
            res = session.load_external_source(json.dumps(spec, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            rec.status = "error"
            rec.error_message = str(exc)
            # Drop any stale signals from a previous successful load, so the
            # UI never shows old signal entries for a source that failed.
            rec.signals = []
            rec.parsed_rows = 0
            rec.failed_time_rows = 0
            raise
        rec.file_sha256 = str(res.get("file_sha256") or rec.file_sha256)
        rec.sheet_name = res.get("sheet_name") or rec.sheet_name
        rec.is_relative = bool(res.get("is_relative", False))
        if res.get("origin_unix_s") is not None:
            rec.origin_unix_s = float(res["origin_unix_s"])
        rec.parsed_rows = int(res.get("parsed_rows") or 0)
        rec.failed_time_rows = int(res.get("failed_time_rows") or 0)
        rec.signals = list(res.get("signals") or [])
        rec.status = "ready"
        rec.error_message = ""
        return dict(res)

    def sync_all_to_session(self, session: Any) -> list[str]:
        """Load every ready external source into a newly created PlotSession."""
        errors: list[str] = []
        for rec in self.list_sources():
            # "pending" (restored from a project without a live session yet) and
            # "error" (failed against an older time axis / stale format) must be
            # retried against the new session; only missing files are skipped.
            if rec.status == "missing":
                continue
            try:
                self.load_into_session(rec.source_id, session)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{Path(rec.path).name}: {exc}")
        return errors

    def set_offset(self, source_id: str, new_offset_s: float, session: Any | None = None) -> dict[str, Any]:
        rec = self._sources[source_id]
        prev = rec.time_offset_s
        rec.time_offset_s = float(new_offset_s)
        if session is not None and rec.status == "ready":
            res = session.set_external_offset(source_id, float(new_offset_s))
            return {"previous_offset_s": prev, **dict(res)}
        return {"source_id": source_id, "previous_offset_s": prev, "time_offset_s": float(new_offset_s), "updated_keys": []}

    def remove(self, source_id: str, session: Any | None = None) -> bool:
        if source_id not in self._sources:
            return False
        self._sources.pop(source_id, None)
        self._order = [s for s in self._order if s != source_id]
        if session is not None:
            try:
                session.remove_external_source(source_id)
            except Exception:
                pass
        return True

    def clear(self, session: Any | None = None) -> None:
        for sid in list(self._order):
            self.remove(sid, session=session)

    def catalog_entries(self) -> list[dict[str, Any]]:
        """Return unified signal descriptors matching DBC/computed signal format for tree/plot/formula."""
        out: list[dict[str, Any]] = []
        for rec in self.list_sources():
            fname = Path(rec.path).name
            sheet_tag = f"{fname} [{rec.sheet_name}]" if rec.sheet_name else fname
            if rec.signals:
                for s in rec.signals:
                    out.append(
                        {
                            "key": str(s["key"]),
                            "signal": str(s["name"]),
                            "message": sheet_tag,
                            "channel": 0,
                            "unit": str(s.get("unit") or ""),
                            "source_kind": "external",
                            "source_id": rec.source_id,
                            "source_path": rec.path,
                            "count": int(s.get("count") or 0),
                        }
                    )
            elif rec.recipe.get("columns"):
                spec = rec.build_load_spec()
                for c in spec["columns"]:
                    out.append(
                        {
                            "key": str(c["key"]),
                            "signal": str(c["name"]),
                            "message": sheet_tag,
                            "channel": 0,
                            "unit": str(c.get("unit") or ""),
                            "source_kind": "external",
                            "source_id": rec.source_id,
                            "source_path": rec.path,
                            "count": 0,
                        }
                    )
        return out


class ExternalDataPanel(QFrame):
    """Left-sidebar body listing "其他数据" (other / bench data) sources.

    The group title, collapse chevron, count badge and add button live in
    ``MainWindow``'s sidebar header (same widgets as the BLF / DBC groups);
    this panel only renders the source cards.  Each card is compact: only a
    chevron, the file name, a lightweight status and the remove button are
    permanently shown.  Recipe / offset / reload live in the context menu;
    double-clicking the file row also opens the recipe dialog.  A ready file
    can be expanded to expose per-signal check boxes (name + unit), so external
    signals are selectable right inside this group as well as in the signal
    tree below.
    """

    edit_recipe_requested = Signal(str)  # source_id
    adjust_offset_requested = Signal(str)  # source_id
    remove_source_requested = Signal(str)  # source_id
    add_external_requested = Signal()
    count_changed = Signal(int)
    signal_toggled = Signal(str, bool)  # ext key, checked
    source_action_requested = Signal(str)  # pending / error inline action tag
    reload_requested = Signal(str)  # source_id
    expansion_changed = Signal(bool)  # 所有文件子项是否全部展开

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("externalDataPanel")
        self._last_sources: list[ExternalSourceRecord] = []
        self._signal_checks: dict[str, QCheckBox] = {}
        self._expanded: set[str] = set()
        self._known_ids: set[str] = set()
        self._syncing_checks = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._body = QWidget(self)
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(6, 4, 6, 4)
        self._body_lay.setSpacing(4)
        root.addWidget(self._body)

        self.refresh([])

    # ------------------------------------------------------------ expansion
    def _signal_ids(self) -> set[str]:
        return {r.source_id for r in self._last_sources if (r.signals or [])}

    def is_all_expanded(self) -> bool:
        ids = self._signal_ids()
        return bool(ids) and ids <= self._expanded

    def has_expandable_signals(self) -> bool:
        """是否存在可展开的信号子项（标题栏一键折叠/展开按钮的启用条件）。"""
        return bool(self._signal_ids())

    def any_expanded(self) -> bool:
        return bool(self._signal_ids() & self._expanded)

    def toggle_expanded(self, source_id: str) -> None:
        if source_id in self._expanded:
            self._expanded.discard(source_id)
        else:
            self._expanded.add(source_id)
        self.refresh(self._last_sources)
        self.expansion_changed.emit(self.is_all_expanded())

    def expand_all(self) -> None:
        ids = self._signal_ids()
        if not ids:
            return
        self._expanded = set(ids)
        self.refresh(self._last_sources)
        self.expansion_changed.emit(self.is_all_expanded())

    def collapse_all(self) -> None:
        if not self.any_expanded():
            return
        self._expanded.clear()
        self.refresh(self._last_sources)
        self.expansion_changed.emit(self.is_all_expanded())

    # ---------------------------------------------------------- check sync
    def sync_checked_keys(self, keys: set[str] | None) -> None:
        """外部勾选状态以信号树为准：静默更新卡片里的复选框，不反向发信号。"""
        wanted = set(keys or ())
        if not self._signal_checks:
            return
        self._syncing_checks = True
        try:
            for key, cb in self._signal_checks.items():
                want = key in wanted
                if cb.isChecked() != want:
                    cb.blockSignals(True)
                    cb.setChecked(want)
                    cb.blockSignals(False)
        finally:
            self._syncing_checks = False

    def _on_checkbox_toggled(self, key: str, checked: bool) -> None:
        if self._syncing_checks:
            return
        self.signal_toggled.emit(str(key), bool(checked))

    def checked_keys(self) -> set[str]:
        return {k for k, cb in self._signal_checks.items() if cb.isChecked()}

    # -------------------------------------------------------------- events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt API
        try:
            if event.type() == QEvent.Type.MouseButtonDblClick and obj is not None:
                sid = obj.property("extSid")
                if sid:
                    self.edit_recipe_requested.emit(str(sid))
                    return True
        except Exception:  # noqa: BLE001
            pass
        return super().eventFilter(obj, event)

    def apply_language(self) -> None:
        self.refresh(list(self._last_sources))

    def _show_context_menu(self, card: QWidget, rec: ExternalSourceRecord, pos) -> None:
        en = i18n.current_language() == "en"
        menu = QMenu(card)
        act_recipe = menu.addAction("Edit Recipe…" if en else "改配方…")
        act_offset = menu.addAction("Adjust Offset Δt…" if en else "调偏移 Δt…")
        act_reload = menu.addAction("Reload" if en else "重新加载")
        menu.addSeparator()
        act_remove = menu.addAction("Remove" if en else "移除")
        chosen = menu.exec(card.mapToGlobal(pos))
        if chosen is act_recipe:
            self.edit_recipe_requested.emit(rec.source_id)
        elif chosen is act_offset:
            self.adjust_offset_requested.emit(rec.source_id)
        elif chosen is act_reload:
            self.reload_requested.emit(rec.source_id)
        elif chosen is act_remove:
            self.remove_source_requested.emit(rec.source_id)

    def refresh(self, sources: list[ExternalSourceRecord]) -> None:
        self._last_sources = list(sources)
        en = i18n.current_language() == "en"
        previous_checks = self.checked_keys()
        had_checks = bool(self._signal_checks)
        for rec in self._last_sources:
            if rec.source_id not in self._known_ids:
                self._known_ids.add(rec.source_id)
                self._expanded.add(rec.source_id)  # 新导入默认展开，信号立即可见可勾选
        live = {r.source_id for r in self._last_sources}
        self._expanded &= live
        self._known_ids &= live
        self._signal_checks = {}
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        self.count_changed.emit(len(sources))
        pal = theme_tokens.current()
        if not sources:
            empty = QLabel(
                "Drop .xlsx / .xls / .csv data files here" if en else "可拖入 .xlsx / .xls / .csv 数据文件",
                self._body,
            )
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px; padding: 2px 4px;")
            self._body_lay.addWidget(empty)
            return

        for rec in sources:
            self._add_card(rec, en, pal, previous_checks if had_checks else None)

    def _add_card(
        self,
        rec: ExternalSourceRecord,
        en: bool,
        pal,
        previous_checks: set[str] | None,
    ) -> None:
        card = QFrame(self._body)
        card.setObjectName("externalSourceCard")
        card.setStyleSheet(
            f"QFrame#externalSourceCard {{ background: {pal.surface_header}; "
            f"border: 1px solid {pal.border}; border-radius: 6px; }}"
        )
        card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        card.customContextMenuRequested.connect(
            lambda pos, c=card, r=rec: self._show_context_menu(c, r, pos)
        )
        card.setToolTip(rec.path + ("\n" + rec.error_message if rec.error_message else ""))

        cv = QVBoxLayout(card)
        cv.setContentsMargins(4, 4, 6, 4)
        cv.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(3)
        expanded = rec.source_id in self._expanded
        signals = list(rec.signals or [])
        fname = Path(rec.path).name
        n_sig = len(signals)
        if rec.status == "pending":
            tag_txt = "Configure…" if en else "去配置…"
        elif rec.status == "error":
            tag_txt = "View error" if en else "查看报错"
        else:
            tag_txt = ""

        b_exp = QToolButton(card)
        b_exp.setObjectName("externalExpandBtn")
        b_exp.setAutoRaise(True)
        b_exp.setIcon(ui_icons.icon("chevron-down" if expanded else "chevron-right", size=11))
        b_exp.setIconSize(QSize(11, 11))
        b_exp.setFixedSize(18, 18)
        b_exp.setCursor(Qt.CursorShape.PointingHandCursor)
        b_exp.setToolTip(("Collapse signals" if en else "折叠信号列表") if expanded
                         else ("Expand signals" if en else "展开信号列表"))
        b_exp.clicked.connect(lambda _c=False, sid=rec.source_id: self.toggle_expanded(sid))
        if not signals and rec.status == "ready":
            b_exp.setEnabled(False)
        top.addWidget(b_exp)

        lbl_name = QLabel(fname, card)
        lbl_name.setStyleSheet(f"color: {pal.text_primary}; font-weight: 600; font-size: 12px;")
        lbl_name.setToolTip(rec.path)
        lbl_name.setProperty("extSid", rec.source_id)
        lbl_name.installEventFilter(self)
        top.addWidget(lbl_name, 1)

        if rec.status == "ready":
            info = f"{n_sig} signals" if en else f"{n_sig} 路信号"
            if abs(rec.time_offset_s) > 1e-9:
                info += f" · Δt={rec.time_offset_s:+.3f}s"
            lbl_info = QLabel(info, card)
            lbl_info.setStyleSheet(f"color: {pal.text_muted}; font-size: 11px;")
            lbl_info.setToolTip(rec.path + (f"\nSheet: {rec.sheet_name}" if rec.sheet_name else ""))
            lbl_info.setProperty("extSid", rec.source_id)
            lbl_info.installEventFilter(self)
            top.addWidget(lbl_info, 0)
        elif tag_txt:
            tag = QPushButton(tag_txt, card)
            tag.setObjectName("externalStatusTag")
            tag.setFlat(True)
            tag.setCursor(Qt.CursorShape.PointingHandCursor)
            tag.setFixedHeight(18)
            col = pal.warning if rec.status == "pending" else pal.error
            tag.setStyleSheet(
                f"QPushButton#externalStatusTag {{ color: {col}; background: transparent; "
                f"border: 1px solid {col}; border-radius: 3px; padding: 0 4px; font-size: 10px; }}"
            )
            tag.setToolTip(rec.error_message or ("Open the recipe dialog" if en else "点击打开配置弹窗"))
            tag.clicked.connect(lambda _c=False, sid=rec.source_id: self.source_action_requested.emit(sid))
            top.addWidget(tag, 0)
        else:
            lbl_missing = QLabel("Missing" if en else "文件缺失", card)
            lbl_missing.setStyleSheet(f"color: {pal.error}; font-size: 11px; font-weight: 600;")
            top.addWidget(lbl_missing, 0)

        b_del = QToolButton(card)
        b_del.setObjectName("externalMiniRemoveBtn")
        b_del.setIcon(ui_icons.icon("x", size=11))
        b_del.setIconSize(QSize(11, 11))
        b_del.setToolTip("Remove this external file" if en else "移除此外部数据文件")
        b_del.setFixedSize(20, 20)
        b_del.setCursor(Qt.CursorShape.PointingHandCursor)
        b_del.clicked.connect(
            lambda _c=False, sid=rec.source_id: self.remove_source_requested.emit(sid)
        )
        top.addWidget(b_del)
        cv.addLayout(top)

        zero_hint = external_signal_tree.zero_columns_hint(rec, "en" if en else "zh")
        if zero_hint:
            hint = QLabel(zero_hint, card)
            hint.setObjectName("externalZeroColumnsHint")
            hint.setWordWrap(True)
            hint.setStyleSheet(f"color: {pal.warning}; font-size: 11px; padding-left: 21px;")
            cv.addWidget(hint)

        if signals:
            sig_box = QWidget(card)
            sig_lay = QVBoxLayout(sig_box)
            sig_lay.setContentsMargins(21, 0, 0, 0)
            sig_lay.setSpacing(1)
            for s in signals:
                key = str(s.get("key") or "")
                if not key:
                    continue
                name = str(s.get("name") or "")
                unit = str(s.get("unit") or "")
                text = f"{name}  [{unit}]" if unit else name
                cb = QCheckBox(text, sig_box)
                cb.setStyleSheet(
                    f"QCheckBox {{ color: {pal.text_primary}; font-size: 11px; spacing: 4px; }}"
                )
                cb.setCursor(Qt.CursorShape.PointingHandCursor)
                tip = name
                if unit:
                    tip += f"\n单位：{unit}" if not en else f"\nUnit: {unit}"
                if s.get("count"):
                    tip += (f"\n有效点数：{int(s['count'])}" if not en else f"\nValid points: {int(s['count'])}")
                cb.setToolTip(tip)
                default_checked = True if previous_checks is None else (key in previous_checks)
                cb.setChecked(default_checked)
                cb.toggled.connect(lambda checked, k=key: self._on_checkbox_toggled(k, checked))
                sig_lay.addWidget(cb)
                self._signal_checks[key] = cb
            sig_box.setVisible(expanded)
            cv.addWidget(sig_box)

        self._body_lay.addWidget(card)


__all__ = [
    "EXTERNAL_EXTENSIONS",
    "ExternalDataPanel",
    "ExternalSourceManager",
    "ExternalSourceRecord",
    "is_external_data_path",
    "slugify_col",
]
