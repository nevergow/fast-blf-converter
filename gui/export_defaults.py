"""Persistent default export configuration & output directory rules (Roadmap 3.6)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import i18n
    import presets as preset_store
except ImportError:
    from gui import i18n, presets as preset_store

EXPORT_DEFAULTS_FILENAME = "export_defaults.v1"

OUT_DIR_RULE_ASK = "ask"
OUT_DIR_RULE_SOURCE = "source_dir"
OUT_DIR_RULE_FIXED = "fixed_dir"

OUT_DIR_RULE_CHOICES: list[tuple[str, str]] = [
    ("每次询问", OUT_DIR_RULE_ASK),
    ("与源文件同目录", OUT_DIR_RULE_SOURCE),
    ("固定目录", OUT_DIR_RULE_FIXED),
]
OUT_DIR_RULES = tuple(code for _label, code in OUT_DIR_RULE_CHOICES)


def defaults_path() -> Path:
    return preset_store.config_dir() / EXPORT_DEFAULTS_FILENAME


def normalize_export_defaults(raw: dict | None) -> dict:
    """Validate and normalize a persisted export defaults payload."""
    src = raw if isinstance(raw, dict) else {}
    out = dict(preset_store.DEFAULT_EXPORT)
    if isinstance(src.get("split_by_message"), bool):
        out["split_by_message"] = src["split_by_message"]
    hz = src.get("resample_hz")
    if hz is None or (isinstance(hz, (int, float)) and not isinstance(hz, bool) and hz > 0):
        out["resample_hz"] = float(hz) if hz is not None else None
    fmt = src.get("export_format")
    if fmt in preset_store.EXPORT_FORMATS:
        out["export_format"] = fmt
    tf = src.get("time_format")
    if tf in preset_store.TIME_FORMATS:
        out["time_format"] = tf
    fp = src.get("fill_policy")
    if fp in preset_store.FILL_POLICIES:
        out["fill_policy"] = fp
    gap = src.get("ffill_max_gap_ms")
    if gap is None or (isinstance(gap, (int, float)) and not isinstance(gap, bool) and gap > 0):
        out["ffill_max_gap_ms"] = float(gap) if gap is not None else None
    for key in ("time_start_s", "time_end_s"):
        val = src.get(key)
        if val is None or (isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0):
            out[key] = float(val) if val is not None else None
    mode = src.get("slice_time_mode")
    if mode in preset_store.SLICE_TIME_MODES:
        out["slice_time_mode"] = mode
    if isinstance(src.get("decode_enum_text"), bool):
        out["decode_enum_text"] = src["decode_enum_text"]
    if isinstance(src.get("export_computed"), bool):
        out["export_computed"] = src["export_computed"]

    rule = src.get("out_dir_rule")
    out["out_dir_rule"] = rule if rule in OUT_DIR_RULES else OUT_DIR_RULE_ASK
    custom = src.get("out_dir_custom")
    out["out_dir_custom"] = str(custom).strip() if isinstance(custom, str) else ""
    return out


def load_export_defaults() -> dict | None:
    """Load saved default export configuration, or return None if absent/corrupt."""
    path = defaults_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return normalize_export_defaults(data)


def save_export_defaults(policy: dict) -> Path:
    """Atomically persist *policy* as the default export configuration."""
    normalized = normalize_export_defaults(policy)
    path = defaults_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".export_defaults_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(normalized, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def resolve_output_dir(rule: str, custom_dir: str, first_source_path: str | None) -> str | None:
    """Resolve an automatic output directory according to *rule*, or return None to prompt."""
    if rule == OUT_DIR_RULE_SOURCE and first_source_path:
        parent = Path(first_source_path).expanduser().parent
        if parent.is_dir():
            return str(parent)
    elif rule == OUT_DIR_RULE_FIXED:
        cleaned = str(custom_dir or "").strip()
        if cleaned:
            target = Path(cleaned).expanduser()
            try:
                target.mkdir(parents=True, exist_ok=True)
                if target.is_dir():
                    return str(target)
            except OSError:
                return None
    return None


class ExportOutDirControl(QFrame):
    """Compact output-directory rule selector embedded in the Export Config panel."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("convertStrategyBox")
        self._guard = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        self.combo_rule = QComboBox(self)
        self.combo_rule.setObjectName("exportOutDirRuleCombo")
        for label, code in OUT_DIR_RULE_CHOICES:
            self.combo_rule.addItem(i18n.tr(label), code)
        self.combo_rule.currentIndexChanged.connect(self._on_rule_changed)
        lay.addWidget(self.combo_rule)

        self._fixed_wrap = QWidget(self)
        fw = QHBoxLayout(self._fixed_wrap)
        fw.setContentsMargins(0, 0, 0, 0)
        fw.setSpacing(6)

        self.edit_fixed_dir = QLineEdit(self._fixed_wrap)
        self.edit_fixed_dir.setObjectName("exportOutDirFixedEdit")
        self.edit_fixed_dir.setPlaceholderText(i18n.tr("选择或输入固定输出目录…"))
        self.edit_fixed_dir.textChanged.connect(self._emit_changed)
        fw.addWidget(self.edit_fixed_dir, 1)

        self.btn_browse = QToolButton(self._fixed_wrap)
        self.btn_browse.setObjectName("paramsPill")
        self.btn_browse.setText(i18n.tr("浏览…"))
        self.btn_browse.setFixedHeight(26)
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.clicked.connect(self._browse_dir)
        fw.addWidget(self.btn_browse, 0)

        self._fixed_wrap.setVisible(False)
        lay.addWidget(self._fixed_wrap)

    def rule(self) -> str:
        val = self.combo_rule.currentData()
        return str(val) if val in OUT_DIR_RULES else OUT_DIR_RULE_ASK

    def custom_dir(self) -> str:
        return self.edit_fixed_dir.text().strip()

    def set_rule(self, rule: str | None, custom_dir: str | None = None) -> None:
        target = rule if rule in OUT_DIR_RULES else OUT_DIR_RULE_ASK
        self._guard = True
        try:
            idx = next(
                (i for i in range(self.combo_rule.count()) if self.combo_rule.itemData(i) == target),
                0,
            )
            self.combo_rule.setCurrentIndex(idx)
            if custom_dir is not None:
                self.edit_fixed_dir.setText(str(custom_dir).strip())
            self._fixed_wrap.setVisible(target == OUT_DIR_RULE_FIXED)
        finally:
            self._guard = False

    def _on_rule_changed(self, _index: int) -> None:
        self._fixed_wrap.setVisible(self.rule() == OUT_DIR_RULE_FIXED)
        self._emit_changed()

    def _browse_dir(self) -> None:
        start = self.custom_dir() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, i18n.tr("选择固定输出目录"), start)
        if chosen:
            self.edit_fixed_dir.setText(chosen)

    def _emit_changed(self, *_args) -> None:
        if not self._guard:
            self.changed.emit()
