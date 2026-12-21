"""Relative lane-height ratio state, separator hit-testing, and drag resizing (Roadmap 3.8)."""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF

MIN_LANE_HEIGHT: float = 48.0


class LaneHeightState:
    """Stores relative lane-height weights so resized lanes keep proportions across resizes and repaints."""

    def __init__(self, min_height: float = MIN_LANE_HEIGHT) -> None:
        self._min_height = max(40.0, float(min_height))
        self._weights: dict[str, float] = {}

    @property
    def min_height(self) -> float:
        return self._min_height

    def has_custom(self, lane_ids: list[str] | None = None) -> bool:
        if lane_ids is None:
            return bool(self._weights)
        if len(lane_ids) < 2:
            return False
        present = [self._weights.get(lid) for lid in lane_ids]
        if not any(w is not None for w in present):
            return False
        vals = [w for w in present if w is not None]
        if len(vals) < len(lane_ids):
            return True
        return (max(vals) - min(vals)) > 1e-4

    def reset_equal(self, lane_ids: list[str] | None = None) -> bool:
        if lane_ids is None:
            changed = bool(self._weights)
            self._weights.clear()
            return changed
        changed = False
        for lid in lane_ids:
            if lid in self._weights:
                self._weights.pop(lid, None)
                changed = True
        return changed

    def heights_for(self, lane_ids: list[str], total_height: float) -> list[float]:
        """Compute per-lane pixel heights summing to *total_height*, honoring minimum lane height."""
        n = len(lane_ids)
        if n == 0:
            return []
        total = max(float(n), float(total_height))
        if n == 1:
            return [total]

        known = [self._weights[lid] for lid in lane_ids if lid in self._weights and self._weights[lid] > 0]
        if not known:
            even = total / n
            return [even] * n

        default_w = sum(known) / len(known)
        weights = [
            float(self._weights[lid]) if (lid in self._weights and self._weights[lid] > 0) else default_w
            for lid in lane_ids
        ]
        eff_min = min(self._min_height, total / n)
        remaining = max(0.0, total - eff_min * n)
        w_sum = sum(weights)
        if w_sum <= 1e-12 or remaining <= 1e-9:
            return [total / n] * n

        # Proportional allocation followed by water-filling clamp to keep every lane >= eff_min
        raw = [total * (w / w_sum) for w in weights]
        locked = [False] * n
        heights = list(raw)
        for _ in range(n):
            under = [i for i in range(n) if not locked[i] and heights[i] < eff_min - 1e-9]
            if not under:
                break
            for i in under:
                locked[i] = True
                heights[i] = eff_min
            free_idx = [i for i in range(n) if not locked[i]]
            if not free_idx:
                break
            free_total = max(0.0, total - sum(heights[i] for i in range(n) if locked[i]))
            free_w = sum(weights[i] for i in free_idx)
            for i in free_idx:
                heights[i] = free_total * (weights[i] / free_w) if free_w > 1e-12 else (free_total / len(free_idx))
        return heights

    def apply_drag(
        self,
        lane_ids: list[str],
        orig_heights: list[float],
        sep_idx: int,
        dy: float,
    ) -> list[float]:
        """Drag the boundary between lane *sep_idx* and *sep_idx + 1* by *dy* px and persist ratios."""
        n = len(lane_ids)
        if n < 2 or not (0 <= sep_idx < n - 1) or len(orig_heights) != n:
            return list(orig_heights)
        heights = [float(h) for h in orig_heights]
        pair_sum = heights[sep_idx] + heights[sep_idx + 1]
        eff_min = min(self._min_height, pair_sum * 0.45)
        new_top = max(eff_min, min(pair_sum - eff_min, heights[sep_idx] + float(dy)))
        new_bot = pair_sum - new_top
        heights[sep_idx] = new_top
        heights[sep_idx + 1] = new_bot

        total = sum(heights)
        if total > 1e-9 and math.isfinite(total):
            for lid, h in zip(lane_ids, heights):
                self._weights[lid] = max(1e-6, h / total)
        return heights

    def to_dict(self) -> dict[str, float]:
        return {k: round(float(v), 6) for k, v in self._weights.items() if math.isfinite(v) and v > 0}

    def load_dict(self, data: dict | None) -> None:
        self._weights.clear()
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv) and fv > 0:
                self._weights[str(k)] = fv


def hit_separator(rects: list[QRectF], y: float, tol: float = 5.0) -> int | None:
    """Return separator index ``i`` when *y* is within *tol* px of boundary between ``rects[i]`` and ``rects[i+1]``."""
    if len(rects) < 2:
        return None
    best_idx: int | None = None
    best_dist = float(tol) + 1e-6
    for i in range(len(rects) - 1):
        boundary = 0.5 * (float(rects[i].bottom()) + float(rects[i + 1].top()))
        dist = abs(float(y) - boundary)
        if dist <= best_dist:
            best_dist = dist
            best_idx = i
    return best_idx
