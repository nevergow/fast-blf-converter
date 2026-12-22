"""v2.0 `render` primitive: zero-Qt, zero-dependency offscreen PNG chart renderer (Roadmap N6).

Implements docs/AI_INTERFACE_SPEC.md Section 8 and `$defs/RenderRequest` /
`$defs/RenderResponse` in docs/schemas/ai_interface_v2.schema.json.
Uses PlotSession.view_keys() min/max envelope pyramids (preserving single-frame spikes),
pure-stdlib PNG encoding (`zlib` + `struct`), and a crisp built-in 5x7 bitmap font.
"""
from __future__ import annotations

import math
import struct
import uuid
import zlib
from pathlib import Path
from typing import Any

from cli.schema import ERR_BAD_ARGS, ERR_EXPORT_ERROR, ERR_LIMIT_EXCEEDED, CliError, clean_float
from cli.v2_context import ResolvedContext, atomic_write_bytes, default_workspace_dir
from cli.v2_derive import replay_derived_into_session
from cli.v2_schema import enforce_response_budget, map_core_error, v2_ok_payload
from cli.v2_session import (
    compute_effective_window_rel,
    open_v2_session,
    resolve_v2_signal_key,
)

MAX_RENDER_SIGNALS = 16
MAX_RENDER_PIXELS = 3_840_000
MAX_REF_LINES = 16
MAX_ANNOTATIONS = 100
TARGET_PNG_BYTES = 2 * 1024 * 1024

_ALLOWED_RENDER_PARAMS = {
    "signals",
    "width",
    "height",
    "reference_lines",
    "annotations",
    "output",
}

_PALETTE: tuple[tuple[int, int, int], ...] = (
    (36, 91, 122),   # Steel blue
    (194, 77, 44),   # Rust orange
    (46, 111, 86),   # Forest green
    (115, 72, 110),  # Plum
    (181, 132, 40),  # Ochre
    (75, 107, 124),  # Slate
    (158, 83, 71),   # Terracotta
    (61, 122, 110),  # Teal
)

# Compact 5x7 uppercase/lowercase/digit/symbol bitmap font (each row is 5 bits MSB-first)
_FONT_5X7: dict[str, tuple[int, ...]] = {
    " ": (0, 0, 0, 0, 0, 0, 0),
    "!": (4, 4, 4, 4, 4, 0, 4),
    "%": (25, 25, 2, 4, 8, 19, 19),
    "(": (2, 4, 8, 8, 8, 4, 2),
    ")": (8, 4, 2, 2, 2, 4, 8),
    "*": (0, 4, 21, 14, 21, 4, 0),
    "+": (0, 4, 4, 31, 4, 4, 0),
    ",": (0, 0, 0, 0, 4, 4, 8),
    "-": (0, 0, 0, 31, 0, 0, 0),
    ".": (0, 0, 0, 0, 0, 12, 12),
    "/": (1, 2, 2, 4, 8, 8, 16),
    "0": (14, 17, 19, 21, 25, 17, 14),
    "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 6, 8, 16, 31),
    "3": (14, 17, 1, 6, 1, 17, 14),
    "4": (2, 6, 10, 18, 31, 2, 2),
    "5": (31, 16, 30, 1, 1, 17, 14),
    "6": (6, 8, 16, 30, 17, 17, 14),
    "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14),
    "9": (14, 17, 17, 15, 1, 2, 12),
    ":": (0, 12, 12, 0, 12, 12, 0),
    "<": (2, 4, 8, 16, 8, 4, 2),
    "=": (0, 0, 31, 0, 31, 0, 0),
    ">": (8, 4, 2, 1, 2, 4, 8),
    "?": (14, 17, 1, 2, 4, 0, 4),
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "D": (28, 18, 17, 17, 17, 18, 28),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 15),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (14, 4, 4, 4, 4, 4, 14),
    "J": (7, 2, 2, 2, 18, 18, 12),
    "K": (17, 18, 20, 24, 20, 18, 17),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "N": (17, 25, 21, 19, 17, 17, 17),
    "O": (14, 17, 17, 17, 17, 17, 14),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "Q": (14, 17, 17, 17, 21, 18, 13),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14),
    "V": (17, 17, 17, 17, 17, 10, 4),
    "W": (17, 17, 17, 21, 21, 27, 17),
    "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    "Z": (31, 1, 2, 4, 8, 16, 31),
    "[": (14, 8, 8, 8, 8, 8, 14),
    "]": (14, 2, 2, 2, 2, 2, 14),
    "_": (0, 0, 0, 0, 0, 0, 31),
    "a": (0, 0, 14, 1, 15, 17, 15),
    "b": (16, 16, 22, 25, 17, 17, 30),
    "c": (0, 0, 14, 16, 16, 17, 14),
    "d": (1, 1, 13, 19, 17, 17, 15),
    "e": (0, 0, 14, 17, 31, 16, 14),
    "f": (6, 9, 8, 28, 8, 8, 8),
    "g": (0, 15, 17, 17, 15, 1, 14),
    "h": (16, 16, 22, 25, 17, 17, 17),
    "i": (4, 0, 12, 4, 4, 4, 14),
    "j": (2, 0, 6, 2, 2, 18, 12),
    "k": (16, 16, 18, 20, 24, 20, 18),
    "l": (12, 4, 4, 4, 4, 4, 14),
    "m": (0, 0, 26, 21, 21, 17, 17),
    "n": (0, 0, 22, 25, 17, 17, 17),
    "o": (0, 0, 14, 17, 17, 17, 14),
    "p": (0, 0, 30, 17, 30, 16, 16),
    "q": (0, 0, 13, 19, 15, 1, 1),
    "r": (0, 0, 22, 25, 16, 16, 16),
    "s": (0, 0, 14, 16, 14, 1, 30),
    "t": (8, 8, 28, 8, 8, 9, 6),
    "u": (0, 0, 17, 17, 17, 19, 13),
    "v": (0, 0, 17, 17, 17, 10, 4),
    "w": (0, 0, 17, 17, 21, 21, 10),
    "x": (0, 0, 17, 10, 4, 10, 17),
    "y": (0, 0, 17, 17, 15, 1, 14),
    "z": (0, 0, 31, 2, 4, 8, 31),
}


class _RgbCanvas:
    """Fast pure-Python RGB framebuffer with PNG encoding."""

    def __init__(self, width: int, height: int, bg: tuple[int, int, int] = (255, 255, 255)) -> None:
        self.w = width
        self.h = height
        row = bytes(bg) * width
        self.buf = bytearray(row * height)

    def set_px(self, x: int, y: int, rgb: tuple[int, int, int]) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            idx = (y * self.w + x) * 3
            self.buf[idx] = rgb[0]
            self.buf[idx + 1] = rgb[1]
            self.buf[idx + 2] = rgb[2]

    def blend_px(self, x: int, y: int, rgb: tuple[int, int, int], alpha: float) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            idx = (y * self.w + x) * 3
            inv = 1.0 - alpha
            self.buf[idx] = int(self.buf[idx] * inv + rgb[0] * alpha)
            self.buf[idx + 1] = int(self.buf[idx + 1] * inv + rgb[1] * alpha)
            self.buf[idx + 2] = int(self.buf[idx + 2] * inv + rgb[2] * alpha)

    def fill_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        rgb: tuple[int, int, int],
        alpha: float = 1.0,
    ) -> None:
        cx0 = max(0, min(x0, x1))
        cx1 = min(self.w - 1, max(x0, x1))
        cy0 = max(0, min(y0, y1))
        cy1 = min(self.h - 1, max(y0, y1))
        if cx0 > cx1 or cy0 > cy1:
            return
        if alpha >= 0.999:
            span = cx1 - cx0 + 1
            row_bytes = bytes(rgb) * span
            for y in range(cy0, cy1 + 1):
                start = (y * self.w + cx0) * 3
                self.buf[start : start + span * 3] = row_bytes
        else:
            for y in range(cy0, cy1 + 1):
                for x in range(cx0, cx1 + 1):
                    self.blend_px(x, y, rgb, alpha)

    def draw_hline(self, x0: int, x1: int, y: int, rgb: tuple[int, int, int], dashed: bool = False) -> None:
        if not (0 <= y < self.h):
            return
        cx0 = max(0, min(x0, x1))
        cx1 = min(self.w - 1, max(x0, x1))
        if not dashed:
            self.fill_rect(cx0, y, cx1, y, rgb)
        else:
            for x in range(cx0, cx1 + 1):
                if ((x - cx0) // 6) % 2 == 0:
                    self.set_px(x, y, rgb)

    def draw_vline(self, x: int, y0: int, y1: int, rgb: tuple[int, int, int], alpha: float = 1.0) -> None:
        if not (0 <= x < self.w):
            return
        cy0 = max(0, min(y0, y1))
        cy1 = min(self.h - 1, max(y0, y1))
        if alpha >= 0.999:
            for y in range(cy0, cy1 + 1):
                self.set_px(x, y, rgb)
        else:
            for y in range(cy0, cy1 + 1):
                self.blend_px(x, y, rgb, alpha)

    def draw_line(self, x0: int, y0: int, x1: int, y1: int, rgb: tuple[int, int, int], thickness: int = 1) -> None:
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        x, y = x0, y0
        while True:
            self.set_px(x, y, rgb)
            if thickness >= 2:
                self.set_px(x, y + 1, rgb)
            if x == x1 and y == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x += sx
            if e2 <= dx:
                err += dx
                y += sy

    def draw_text(self, x: int, y: int, text: str, rgb: tuple[int, int, int], scale: int = 1) -> None:
        cx = x
        for ch in text:
            glyph = _FONT_5X7.get(ch) or _FONT_5X7.get(ch.upper()) or _FONT_5X7["?"]
            for r_idx, row_bits in enumerate(glyph):
                for c_idx in range(5):
                    if row_bits & (1 << (4 - c_idx)):
                        if scale == 1:
                            self.set_px(cx + c_idx, y + r_idx, rgb)
                        else:
                            self.fill_rect(
                                cx + c_idx * scale,
                                y + r_idx * scale,
                                cx + (c_idx + 1) * scale - 1,
                                y + (r_idx + 1) * scale - 1,
                                rgb,
                            )
            cx += 6 * scale

    def encode_png(self) -> bytes:
        stride = self.w * 3
        raw = bytearray((stride + 1) * self.h)
        for y in range(self.h):
            dst = y * (stride + 1)
            src = y * stride
            raw[dst] = 0  # Filter type None
            raw[dst + 1 : dst + 1 + stride] = self.buf[src : src + stride]
        compressed = zlib.compress(bytes(raw), level=9)

        def _chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")


def _fmt_axis_num(v: float) -> str:
    if not math.isfinite(v):
        return "0"
    av = abs(v)
    if av == 0.0:
        return "0"
    if av >= 1000 or av < 0.01:
        return f"{v:.2g}"
    if av >= 100:
        return f"{v:.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _validate_render_params(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "render params must be an object")
    extra = set(params.keys()) - _ALLOWED_RENDER_PARAMS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected render params: {sorted(extra)}")

    sigs = params.get("signals")
    if not isinstance(sigs, list) or not (1 <= len(sigs) <= MAX_RENDER_SIGNALS):
        raise CliError(ERR_BAD_ARGS, f"params.signals must contain 1..{MAX_RENDER_SIGNALS} signals")
    seen: set[str] = set()
    clean_sigs: list[str] = []
    for s in sigs:
        if not isinstance(s, str) or not (1 <= len(s) <= 512):
            raise CliError(ERR_BAD_ARGS, "Each signal must be a non-empty string")
        if s in seen:
            raise CliError(ERR_BAD_ARGS, f"Duplicate signal in render params: {s!r}")
        seen.add(s)
        clean_sigs.append(s)

    w = params.get("width", 1200)
    h = params.get("height", 600)
    if isinstance(w, bool) or not isinstance(w, int) or not (320 <= w <= 2400):
        raise CliError(ERR_BAD_ARGS, "render width must be integer 320..2400")
    if isinstance(h, bool) or not isinstance(h, int) or not (240 <= h <= 1600):
        raise CliError(ERR_BAD_ARGS, "render height must be integer 240..1600")
    if w * h > MAX_RENDER_PIXELS:
        raise CliError(
            ERR_LIMIT_EXCEEDED,
            f"Render resolution {w}x{h} exceeds {MAX_RENDER_PIXELS} pixel cap",
        )

    refs = params.get("reference_lines") or []
    if not isinstance(refs, list) or len(refs) > MAX_REF_LINES:
        raise CliError(ERR_BAD_ARGS, f"reference_lines must be array of <= {MAX_REF_LINES} items")
    clean_refs: list[dict[str, Any]] = []
    for r in refs:
        if not isinstance(r, dict) or not isinstance(r.get("signal"), str):
            raise CliError(ERR_BAD_ARGS, "Each reference_line requires signal and finite value")
        val = r.get("value")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise CliError(ERR_BAD_ARGS, "reference_line value must be finite number")
        clean_refs.append({
            "signal": r["signal"],
            "value": float(val),
            "label": str(r.get("label") or f"{val}"),
        })

    anns = params.get("annotations") or []
    if not isinstance(anns, list) or len(anns) > MAX_ANNOTATIONS:
        raise CliError(ERR_BAD_ARGS, f"annotations must be array of <= {MAX_ANNOTATIONS} items")
    clean_anns: list[dict[str, Any]] = []
    for a in anns:
        if not isinstance(a, dict):
            raise CliError(ERR_BAD_ARGS, "Each annotation must be an object")
        s0, s1 = a.get("start"), a.get("end")
        lbl = a.get("label")
        if (
            isinstance(s0, bool)
            or isinstance(s1, bool)
            or not isinstance(s0, (int, float))
            or not isinstance(s1, (int, float))
            or not isinstance(lbl, str)
            or not lbl.strip()
        ):
            raise CliError(ERR_BAD_ARGS, "Each annotation requires start, end, and non-empty label")
        clean_anns.append({
            "start": float(s0),
            "end": float(s1),
            "label": lbl.strip()[:128],
        })

    output = params.get("output")
    if output is not None and (not isinstance(output, str) or not output.strip() or len(output) > 4096):
        raise CliError(ERR_BAD_ARGS, "render output must be a non-empty path string")

    return {
        "signals": clean_sigs,
        "width": w,
        "height": h,
        "reference_lines": clean_refs,
        "annotations": clean_anns,
        "output": output,
    }


def _render_png_chart(
    *,
    width: int,
    height: int,
    t_start: float,
    t_end: float,
    series_list: list[dict[str, Any]],
    ref_lines: list[dict[str, Any]],
    annotations: list[dict[str, Any]],
) -> bytes:
    canvas = _RgbCanvas(width, height, bg=(255, 255, 255))

    pad_left = 74
    pad_right = 24
    pad_top = 34
    pad_bottom = 36
    plot_x0 = pad_left
    plot_x1 = width - pad_right
    plot_w = max(1, plot_x1 - plot_x0)
    avail_h = max(40, height - pad_top - pad_bottom)

    # Group signals into lanes by unit (preserves independent Y axes for multi-unit plots)
    unit_order: list[str] = []
    lanes_by_unit: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for idx, s in enumerate(series_list):
        u = str(s.get("unit") or "").strip()
        if u not in lanes_by_unit:
            unit_order.append(u)
            lanes_by_unit[u] = []
        lanes_by_unit[u].append((idx, s))

    n_lanes = max(1, len(unit_order))
    lane_gap = 12 if n_lanes > 1 else 0
    lane_h = max(24, (avail_h - lane_gap * (n_lanes - 1)) // n_lanes)

    t_span = max(1e-9, t_end - t_start)

    def _x_of(t: float) -> int:
        frac = (t - t_start) / t_span
        return int(round(plot_x0 + max(0.0, min(1.0, frac)) * plot_w))

    # Top legend strip
    lx = plot_x0
    for idx, s in enumerate(series_list):
        col = _PALETTE[idx % len(_PALETTE)]
        label = str(s.get("name") or s.get("key") or "")
        u = str(s.get("unit") or "").strip()
        txt = f"{label} [{u}]" if u else label
        if lx + 14 + len(txt) * 6 > plot_x1:
            break
        canvas.fill_rect(lx, 12, lx + 10, 18, col)
        canvas.draw_text(lx + 14, 12, txt, (30, 41, 59))
        lx += 24 + len(txt) * 6

    # Render each unit lane
    for l_idx, unit_key in enumerate(unit_order):
        ly0 = pad_top + l_idx * (lane_h + lane_gap)
        ly1 = ly0 + lane_h
        lane_items = lanes_by_unit[unit_key]
        lane_sig_keys = {s["key"] for _, s in lane_items}

        # Compute Y bounds across all series & reference lines in this lane
        y_min = math.inf
        y_max = -math.inf
        for _, s in lane_items:
            for v in s.get("mins") or []:
                if v is not None and math.isfinite(v):
                    y_min = min(y_min, v)
            for v in s.get("maxs") or []:
                if v is not None and math.isfinite(v):
                    y_max = max(y_max, v)
        for rl in ref_lines:
            if rl["signal"] in lane_sig_keys:
                y_min = min(y_min, rl["value"])
                y_max = max(y_max, rl["value"])
        if not (math.isfinite(y_min) and math.isfinite(y_max)):
            y_min, y_max = 0.0, 1.0
        if abs(y_max - y_min) < 1e-12:
            pad_y = max(1.0, abs(y_min) * 0.1)
            y_min -= pad_y
            y_max += pad_y
        else:
            margin = (y_max - y_min) * 0.06
            y_min -= margin
            y_max += margin
        y_span = max(1e-12, y_max - y_min)

        def _y_of(v: float) -> int:
            frac = (v - y_min) / y_span
            return int(round(ly1 - max(0.0, min(1.0, frac)) * (ly1 - ly0)))

        # Lane background & border
        canvas.fill_rect(plot_x0, ly0, plot_x1, ly1, (250, 251, 252))

        # Horizontal grid lines & Y ticks
        y_ticks = 4 if n_lanes <= 2 else 2
        for ti in range(y_ticks + 1):
            frac = ti / y_ticks
            yv = y_min + frac * y_span
            py = _y_of(yv)
            canvas.draw_hline(plot_x0, plot_x1, py, (229, 231, 235))
            t_lbl = _fmt_axis_num(yv)
            canvas.draw_text(max(4, plot_x0 - 6 - len(t_lbl) * 6), max(ly0, py - 3), t_lbl, (71, 85, 105))

        # Vertical grid lines (6 divisions)
        for ti in range(7):
            tx = int(round(plot_x0 + (ti / 6.0) * plot_w))
            canvas.draw_vline(tx, ly0, ly1, (229, 231, 235))

        # Event highlight bands
        for ann in annotations:
            a0 = max(t_start, min(t_end, ann["start"]))
            a1 = max(t_start, min(t_end, ann["end"]))
            if a1 < t_start or a0 > t_end:
                continue
            ax0 = _x_of(a0)
            ax1 = max(ax0 + 2, _x_of(a1))
            canvas.fill_rect(ax0, ly0 + 1, ax1, ly1 - 1, (251, 191, 36), alpha=0.22)
            canvas.draw_vline(ax0, ly0, ly1, (217, 119, 6))
            if l_idx == 0:
                canvas.draw_text(min(ax0 + 3, plot_x1 - 40), ly0 + 4, ann["label"][:24], (146, 64, 14))

        # Reference lines
        for rl in ref_lines:
            if rl["signal"] in lane_sig_keys:
                ry = _y_of(rl["value"])
                canvas.draw_hline(plot_x0, plot_x1, ry, (220, 38, 38), dashed=True)
                lbl = rl["label"][:24]
                canvas.draw_text(max(plot_x0 + 4, plot_x1 - len(lbl) * 6 - 4), max(ly0 + 2, ry - 9), lbl, (185, 28, 28))

        # Min/max envelope spikes + mean line per signal
        for s_idx, s in lane_items:
            col = _PALETTE[s_idx % len(_PALETTE)]
            ts = s.get("t") or []
            mins = s.get("mins") or []
            maxs = s.get("maxs") or []
            means = s.get("means") or []
            prev_pt: tuple[int, int] | None = None
            for t_v, mn_v, mx_v, mu_v in zip(ts, mins, maxs, means):
                if t_v is None or mn_v is None or mx_v is None or not (
                    math.isfinite(t_v) and math.isfinite(mn_v) and math.isfinite(mx_v)
                ):
                    prev_pt = None
                    continue
                px = _x_of(float(t_v))
                py_lo = _y_of(float(mn_v))
                py_hi = _y_of(float(mx_v))
                # Draw vertical min-to-max bar (guarantees single-frame spike visibility!)
                canvas.draw_vline(px, py_hi, py_lo, col, alpha=0.55)
                center_v = float(mu_v) if (mu_v is not None and math.isfinite(mu_v)) else 0.5 * (float(mn_v) + float(mx_v))
                py_c = _y_of(center_v)
                if prev_pt is not None:
                    canvas.draw_line(prev_pt[0], prev_pt[1], px, py_c, col, thickness=2)
                else:
                    canvas.set_px(px, py_c, col)
                prev_pt = (px, py_c)

        # Lane border & unit tag
        canvas.draw_hline(plot_x0, plot_x1, ly0, (148, 163, 184))
        canvas.draw_hline(plot_x0, plot_x1, ly1, (148, 163, 184))
        canvas.draw_vline(plot_x0, ly0, ly1, (148, 163, 184))
        canvas.draw_vline(plot_x1, ly0, ly1, (148, 163, 184))
        if unit_key:
            canvas.draw_text(6, ly0 + 4, f"[{unit_key[:8]}]", (51, 65, 85))

    # X axis ticks & label
    axis_y = height - pad_bottom + 8
    for ti in range(7):
        tv = t_start + (ti / 6.0) * t_span
        tx = int(round(plot_x0 + (ti / 6.0) * plot_w))
        lbl = f"{_fmt_axis_num(tv)}s"
        canvas.draw_text(max(2, min(width - len(lbl) * 6 - 2, tx - (len(lbl) * 3))), axis_y, lbl, (71, 85, 105))

    return canvas.encode_png()


def run_v2_render(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    workspace: str | None = None,
    session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None,
    annotations_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute v2.0 `render` headless PNG triage plot using native min/max pyramids."""
    cfg = _validate_render_params(params)

    def _exec(session: Any, info: dict[str, Any], origin: dict[str, Any]) -> dict[str, Any]:
        catalog, alias_map = replay_derived_into_session(session, info, resolved, origin)
        resolved_sigs = [resolve_v2_signal_key(catalog, s, alias_map=alias_map) for s in cfg["signals"]]
        resolved_keys = [str(s["key"]) for s in resolved_sigs]
        unit_by_signal = {str(s["key"]): str(s.get("unit") or "") for s in resolved_sigs}
        name_by_signal = {str(s["key"]): str(s.get("signal") or s.get("name") or s["key"]) for s in resolved_sigs}

        # Resolve reference line signal keys
        resolved_refs: list[dict[str, Any]] = []
        for rl in cfg["reference_lines"]:
            r_sig = resolve_v2_signal_key(catalog, rl["signal"], alias_map=alias_map)
            resolved_refs.append({
                "signal": str(r_sig["key"]),
                "value": rl["value"],
                "label": rl["label"],
            })

        # Determine effective [start, end] intersecting context window and parent segments
        info_t0 = clean_float(info.get("t_min")) or 0.0
        info_t1 = clean_float(info.get("t_max")) or info_t0
        win_lo, win_hi = compute_effective_window_rel(resolved, origin)
        t0 = info_t0 if win_lo is None else win_lo
        t1 = info_t1 if win_hi is None else win_hi
        if resolved.segments:
            seg_lo = min(float(s["start"]) for s in resolved.segments)
            seg_hi = max(float(s["end"]) for s in resolved.segments)
            t0 = max(t0, seg_lo)
            t1 = min(t1, seg_hi)
        if t1 < t0:
            t1 = t0

        plot_px_w = max(100, min(2400, int(cfg["width"]) - 98))
        orig_keys = [k for k in resolved_keys if not k.startswith("calc/")]
        try:
            if orig_keys:
                session.add_signals(orig_keys)
            view = session.view_keys(float(t0), float(t1), int(plot_px_w), resolved_keys)
        except Exception as exc:  # noqa: BLE001
            raise map_core_error(exc, stage="general") from exc

        shared_t = list(view.get("t") or [])
        series_by_key = {str(item.get("key") or ""): item for item in (view.get("series") or [])}
        series_list: list[dict[str, Any]] = []
        max_buckets = 0
        for key in resolved_keys:
            item = series_by_key.get(key) or {}
            ts = list(item.get("t") or shared_t)
            max_buckets = max(max_buckets, len(ts))
            series_list.append({
                "key": key,
                "name": name_by_signal[key],
                "unit": unit_by_signal[key],
                "t": ts,
                "mins": list(item.get("min") or []),
                "maxs": list(item.get("max") or []),
                "means": list(item.get("mean") or []),
            })

        anns = list(annotations_override) if annotations_override is not None else list(cfg["annotations"])
        anns = anns[:MAX_ANNOTATIONS]

        png_bytes = _render_png_chart(
            width=int(cfg["width"]),
            height=int(cfg["height"]),
            t_start=float(t0),
            t_end=float(t1),
            series_list=series_list,
            ref_lines=resolved_refs,
            annotations=anns,
        )

        if cfg["output"]:
            out_path = Path(cfg["output"]).expanduser()
        else:
            ws_dir = default_workspace_dir(workspace)
            out_path = ws_dir / f"render-{uuid.uuid4().hex[:12]}.png"

        try:
            atomic_write_bytes(out_path, png_bytes)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, CliError):
                raise
            raise CliError(ERR_EXPORT_ERROR, f"Failed to write PNG: {exc}") from exc

        abs_out = str(out_path.resolve())
        warnings: list[str] = []
        if len(png_bytes) > TARGET_PNG_BYTES:
            warnings.append(f"Rendered PNG size ({len(png_bytes)} bytes) exceeds 2 MiB target.")

        payload = v2_ok_payload(
            "render",
            origin,
            {
                "artifact": {
                    "path": abs_out,
                    "media_type": "image/png",
                    "bytes": len(png_bytes),
                },
                "width": int(cfg["width"]),
                "height": int(cfg["height"]),
                "signals": resolved_keys,
                "start": clean_float(t0, ndigits=6) or 0.0,
                "end": clean_float(t1, ndigits=6) or 0.0,
                "unit_by_signal": unit_by_signal,
                "buckets": max(1, min(2400, max_buckets or 1)),
            },
            total_matched=1,
            returned=1,
            truncated=False,
            warnings=warnings,
        )
        return enforce_response_budget(payload, items_path=None)

    if session_tuple is not None:
        return _exec(*session_tuple)
    with open_v2_session(resolved) as sess_tuple:
        return _exec(*sess_tuple)


__all__ = ["run_v2_render"]
