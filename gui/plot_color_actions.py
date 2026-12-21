"""Universal curve color-picker helpers and hit-testing across all plot views."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QMenu, QWidget

try:
    import i18n
    from plot_dialogs import CurveColorPickerDialog
    from plot_format import _color_dot_icon, _finite, _safe_range
except ImportError:
    from gui import i18n
    from gui.plot_dialogs import CurveColorPickerDialog
    from gui.plot_format import _color_dot_icon, _finite, _safe_range


def pick_series_color(parent: QWidget | None, current_hex: str, *, palette_id: str) -> str | None:
    """Open the shared curve color picker and return an upper-case #RRGGBB string."""
    chosen = CurveColorPickerDialog.pick_color(
        QColor(current_hex),
        palette_id=palette_id,
        title=i18n.tr("选择曲线颜色"),
        initial_tab=0,
        parent=parent,
    )
    if chosen is not None and chosen.isValid():
        return chosen.name().upper()
    return None


def populate_color_menu(
    menu: QMenu,
    *,
    targets: list[tuple[str, str, str]],
    preferred_key: str | None = None,
) -> dict:
    """Add direct + submenu curve-color actions to *menu* and return ``{QAction: key}``."""
    actions: dict = {}
    if not targets:
        return actions

    by_key = {key: (name, color) for key, name, color in targets}
    if preferred_key and preferred_key in by_key:
        name, color = by_key[preferred_key]
        label = i18n.tr("修改曲线颜色") + f"（{name}）…"
        act = menu.addAction(_color_dot_icon(color), label)
        actions[act] = preferred_key
    elif len(targets) == 1:
        key, name, color = targets[0]
        label = i18n.tr("修改曲线颜色") + f"（{name}）…"
        act = menu.addAction(_color_dot_icon(color), label)
        actions[act] = key

    if len(targets) > 1:
        sub = menu.addMenu(i18n.tr("修改曲线颜色"))
        for key, name, color in targets:
            act = sub.addAction(_color_dot_icon(color), name)
            actions[act] = key
    return actions


def nearest_overlay_key(canvas, pos: QPointF | None) -> str | None:
    """Find the visible curve closest vertically to *pos* in overlay / single-axis views."""
    visible = list(canvas.visible_keys())
    if not visible:
        return None
    if len(visible) == 1 or pos is None:
        return visible[0]
    rect = canvas._overlay_rect()  # noqa: SLF001
    if rect.width() <= 1.0 or rect.height() <= 1.0:
        return canvas.selected_key() if canvas.selected_key() in visible else visible[0]

    view = canvas._view  # noqa: SLF001
    span_t = max(1e-12, float(view[1]) - float(view[0]))
    frac = max(0.0, min(1.0, (float(pos.x()) - rect.left()) / rect.width()))
    t_click = float(view[0]) + frac * span_t

    best_key: str | None = None
    best_dist = float("inf")
    for key in visible:
        val = canvas._sample_at_time(  # noqa: SLF001
            canvas._cache.get(key),  # noqa: SLF001
            t_click,
            line_style=canvas.style(key).line_style,
        )
        if val is None or not math.isfinite(val):
            continue
        lo, hi = _safe_range(*canvas._y_range(key))  # noqa: SLF001
        py = rect.bottom() - (float(val) - lo) / max(1e-12, hi - lo) * rect.height()
        dist = abs(py - float(pos.y()))
        if dist < best_dist:
            best_dist = dist
            best_key = key
    if best_key is not None:
        return best_key
    selected = canvas.selected_key()
    return selected if selected in visible else visible[0]


def nearest_xy_series_key(xy_canvas, pos: QPointF | None) -> str | None:
    """Find the X-Y series closest in pixel distance to *pos*."""
    series = xy_canvas.series_data()
    if not series:
        return None
    if len(series) == 1 or pos is None:
        return str(series[0].get("key") or "") or None
    x_val, y_val = xy_canvas.hit_xy_at(pos)
    if x_val is None or y_val is None:
        return str(series[0].get("key") or "") or None
    rect = xy_canvas._plot_area()  # noqa: SLF001
    x_per_px = max(1e-12, (xy_canvas._view_x[1] - xy_canvas._view_x[0]) / max(1.0, rect.width()))  # noqa: SLF001
    y_per_px = max(1e-12, (xy_canvas._view_y[1] - xy_canvas._view_y[0]) / max(1.0, rect.height()))  # noqa: SLF001

    best_key: str | None = None
    best_d2 = float("inf")
    for item in series:
        key = str(item.get("key") or "")
        xs = item.get("x") or ()
        ys = item.get("y") or ()
        n = min(len(xs), len(ys))
        if not key or n == 0:
            continue
        step = max(1, n // 2000)
        for i in range(0, n, step):
            xi, yi = xs[i], ys[i]
            if not (_finite(xi) and _finite(yi)):
                continue
            dx = (float(xi) - x_val) / x_per_px
            dy = (float(yi) - y_val) / y_per_px
            d2 = dx * dx + dy * dy
            if d2 < best_d2:
                best_d2 = d2
                best_key = key
    return best_key or (str(series[0].get("key") or "") or None)


def color_targets_for_keys(canvas, keys: list[str]) -> list[tuple[str, str, str]]:
    """Build ``[(key, display_name, color_hex), ...]`` deduplicated in display order."""
    seen: set[str] = set()
    targets: list[tuple[str, str, str]] = []
    for key in keys:
        if not key or key in seen or key not in canvas.keys():
            continue
        seen.add(key)
        meta = canvas._signal_meta.get(key) or {}  # noqa: SLF001
        name = str(meta.get("signal") or key)
        targets.append((key, name, canvas.style(key).color))
    return targets
