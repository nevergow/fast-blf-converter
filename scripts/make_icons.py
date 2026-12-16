#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Fast BLF Converter v1.0.0 精密示波器应用图标（浅色 Alabaster + 深色 Anodized Charcoal 双版本）。

设计原则（对齐 ``gui/theme_tokens.py`` 的 Alabaster & Graphite / Anodized Charcoal 视觉语言）：
* **双版本自适应（白天 / 夜间主题实时切换）**：
  * 浅色版（``icon_light.png`` / ``icons_light/``）：象牙白圆角方板 + 哑光炭黑主曲线 + 普鲁士蓝次曲线 + 瑞士陶红游标；
  * 深色版（``icon.png`` / ``icons/``）：阳极炭黑圆角方板 + 暖钛白主曲线 + 柔和普鲁士蓝次曲线 + 暖陶红游标；
* **解析级精确交点**：主/次平滑双曲线由解析函数定义，瑞士陶红垂直游标穿过 ``u = 0.62``，游标交点圆心与曲线解析值严格对齐；
* **分尺寸光学优化（非大图硬裁）**：
  * ``48..1024px``（桌面 / 资源管理器 / Dock 主稿）：完整双曲线 + 细微泳道参考线 + 顶部游标手柄 + 双精确交点；
  * ``32px``（任务栏中图）：加粗双曲线 + 游标与主交点，省略参考线与顶帽保持通透；
  * ``16..24px``（标题栏 / 小任务栏）：加粗主曲线 + 粗陶红游标 + 醒目主交点 + 高对比描边，极小尺寸依旧锐利可辨。

派生全部同步产物：
* ``gui/assets/icon.png`` / ``icon_light.png``                 —— 512×512 深/浅色主图标
* ``gui/assets/icon.ico`` / ``icon_light.ico``                 —— 运行期多尺寸 ICO（深/浅色）
* ``gui/assets/icons/`` / ``gui/assets/icons_light/``          —— 16/24/32/48/64/128/256 多尺寸运行期 PNG
* ``packaging/icon.ico``                                       —— Windows exe 资源图标（PyInstaller ``EXE(icon=...)``）
* ``packaging/icon.icns``                                      —— macOS 应用图标（``iconutil`` 生成）
* ``docs/assets/banner-v2*.png``                               —— GitHub README 浅/深 × 中/英四版 Hero 横幅

依赖：Pillow（**仅开发期**使用，不进入运行期依赖）。

用法::

    python3 scripts/make_icons.py --preview
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_PNG = ROOT / "gui" / "assets" / "icon.png"
RUNTIME_ICO = ROOT / "gui" / "assets" / "icon.ico"
RUNTIME_SIZES_DIR = ROOT / "gui" / "assets" / "icons"
RUNTIME_LIGHT_PNG = ROOT / "gui" / "assets" / "icon_light.png"
RUNTIME_LIGHT_ICO = ROOT / "gui" / "assets" / "icon_light.ico"
RUNTIME_LIGHT_SIZES_DIR = ROOT / "gui" / "assets" / "icons_light"
PKG_ICO = ROOT / "packaging" / "icon.ico"
PKG_ICNS = ROOT / "packaging" / "icon.icns"

#: 运行期主 PNG 边长。
RUNTIME_SIZE = 512
#: Windows ico 与运行期多尺寸 PNG 覆盖的全部标准尺寸。
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)

#: macOS iconutil 要求的 iconset 文件名 → 像素边长。
ICONSET = {
    "icon_16x16.png": 16,
    "icon_16x16@2x.png": 32,
    "icon_32x32.png": 32,
    "icon_32x32@2x.png": 64,
    "icon_128x128.png": 128,
    "icon_128x128@2x.png": 256,
    "icon_256x256.png": 256,
    "icon_256x256@2x.png": 512,
    "icon_512x512.png": 512,
    "icon_512x512@2x.png": 1024,
}


def _pil():
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter
    except ImportError:
        raise SystemExit("[ICON] 需要开发期依赖 Pillow：pip install Pillow")
    return Image, ImageChops, ImageDraw, ImageFilter


def _superellipse_points(cx: float, cy: float, rx: float, ry: float,
                         power: float = 4.6, steps: int = 256) -> list[tuple[float, float]]:
    """生成连续曲率 Squircle 顶点（视觉圆润且无直弧接缝）。"""
    pts: list[tuple[float, float]] = []
    exp = 2.0 / power
    for i in range(steps):
        theta = (2.0 * math.pi * i) / steps
        ct, st = math.cos(theta), math.sin(theta)
        x = cx + rx * math.copysign(abs(ct) ** exp, ct)
        y = cy + ry * math.copysign(abs(st) ** exp, st)
        pts.append((x, y))
    return pts


def _make_vertical_gradient(size: int, top_rgb: tuple[int, int, int],
                            bot_rgb: tuple[int, int, int]):
    """生成纵向平滑渐变 RGBA 图像（用于精密阳极铝/象牙陶瓷底板）。"""
    Image, _, _, _ = _pil()
    grad = Image.new("RGB", (1, size))
    r0, g0, b0 = top_rgb
    r1, g1, b1 = bot_rgb
    denom = float(max(1, size - 1))
    for y in range(size):
        t = y / denom
        grad.putpixel((0, y), (
            int(round(r0 + (r1 - r0) * t)),
            int(round(g0 + (g1 - g0) * t)),
            int(round(b0 + (b1 - b0) * t)),
        ))
    return grad.resize((size, size), Image.NEAREST).convert("RGBA")


def _draw_thick_polyline(draw, points: list[tuple[float, float]], width: float,
                         fill: int | tuple[int, ...]) -> None:
    """绘制带圆润端帽与圆角衔接的等宽粗折线。"""
    radius = width / 2.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length > 1e-6:
            nx, ny = -dy / length * radius, dx / length * radius
            quad = [
                (x0 + nx, y0 + ny),
                (x1 + nx, y1 + ny),
                (x1 - nx, y1 - ny),
                (x0 - nx, y0 - ny),
            ]
            draw.polygon(quad, fill=fill)
        draw.ellipse((x0 - radius, y0 - radius, x0 + radius, y0 + radius), fill=fill)
    if points:
        x, y = points[-1]
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)


def _scope_curve1_v(u: float, *, tiny: bool = False) -> float:
    """主舒展拱形波形解析函数（u ∈ [0.12, 0.88]），保证游标交点数学精确。"""
    t = (u - 0.12) / 0.76
    if tiny:
        return 0.66 - 0.34 * math.sin(t * math.pi * 1.06)
    return 0.60 - 0.27 * math.sin(t * math.pi * 1.08) * (0.82 + 0.18 * math.sin(t * math.pi))


def _scope_curve2_v(u: float) -> float:
    """次通道平滑爬升曲线解析函数（u ∈ [0.12, 0.88]）。"""
    t = (u - 0.12) / 0.76
    return 0.78 - 0.25 * (t ** 1.25) * math.cos((t - 0.72) * 1.15)


def render_icon(target_size: int, *, light: bool = False):
    """按目标尺寸与主题模式超采样渲染 v1.0.0 精密示波器应用图标。

    Parameters
    ----------
    target_size:
        输出像素边长（16 ~ 1024）。不同尺寸段采用独立光学粗细与细节取舍。
    light:
        ``True`` 渲染 Alabaster 浅色象牙白版本；``False`` 渲染 Anodized Charcoal 深色阳极炭黑版本。
    """
    Image, ImageChops, ImageDraw, ImageFilter = _pil()

    if target_size <= 32:
        ss = 10
    elif target_size <= 64:
        ss = 8
    elif target_size <= 256:
        ss = 4
    else:
        ss = 2
    S = target_size * ss

    tiny = target_size <= 24       # 16 / 24px：单主曲线 + 粗游标 + 大交点
    small = target_size <= 32      # 32px：双曲线 + 游标 + 主交点（省略参考线和手柄）

    margin = S * (0.035 if tiny else 0.055)
    inner = S - 2.0 * margin
    cx = cy = S / 2.0
    half = inner / 2.0

    if light:
        top_rgb, bot_rgb = (252, 251, 248), (237, 233, 224)
        rim_rgba = (166, 160, 148, 255) if tiny else (194, 188, 176, 240)
        grid_rgba = (28, 27, 25, 20)
        c1_rgba = (28, 27, 25, 255)          # 哑光炭黑主曲线
        c2_rgba = (36, 91, 122, 245)         # 普鲁士蓝次曲线
        cur_rgba = (194, 77, 44, 255)        # 瑞士陶红游标
        ring_rgba = (247, 245, 240, 255)     # 象牙白交点外环
        dot2_rgba = (36, 91, 122, 255)
    else:
        top_rgb, bot_rgb = (36, 35, 32), (20, 20, 18)
        rim_rgba = (102, 98, 90, 235) if tiny else (84, 80, 74, 195)
        grid_rgba = (255, 255, 255, 22)
        c1_rgba = (242, 239, 232, 255)       # 暖钛白主曲线
        c2_rgba = (107, 158, 184, 245)       # 柔和普鲁士蓝次曲线
        cur_rgba = (218, 102, 62, 255)       # 暖陶红游标
        ring_rgba = (26, 26, 24, 255)        # 炭黑交点外环
        dot2_rgba = (107, 158, 184, 255)

    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. 圆角方板（Squircle）+ 精密倒角边框
    sq_pts = _superellipse_points(cx, cy, half, half, power=4.6, steps=360)
    plate_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(plate_mask).polygon(sq_pts, fill=255)

    plate_rgb = _make_vertical_gradient(S, top_rgb, bot_rgb)
    border_w = max(2.0, S * (0.048 if tiny else 0.028 if small else 0.016))
    inner_pts = _superellipse_points(cx, cy, half - border_w, half - border_w, power=4.6, steps=360)
    inner_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(inner_mask).polygon(inner_pts, fill=255)
    rim_mask = ImageChops.subtract(plate_mask, inner_mask)
    rim_layer = Image.new("RGBA", (S, S), rim_rgba)
    rim_layer.putalpha(ImageChops.multiply(rim_mask, Image.new("L", (S, S), rim_rgba[3])))
    plate_rgb = Image.alpha_composite(plate_rgb, rim_layer)
    plate_rgb.putalpha(plate_mask)
    canvas = Image.alpha_composite(canvas, plate_rgb)

    draw = ImageDraw.Draw(canvas)

    def pt(u: float, v: float) -> tuple[float, float]:
        return (margin + inner * u, margin + inner * v)

    # 2. 极轻微横向泳道分隔参考线（仅 48px+ 呈现，小尺寸留出呼吸空间）
    if not small:
        div_w = max(1, int(round(S * 0.0055)))
        for vy in (0.34, 0.66):
            draw.line([pt(0.11, vy), pt(0.89, vy)], fill=grid_rgba, width=div_w)

    # 游标精确归一化横坐标，并显式纳入采样点集确保折线精确穿过交点
    u_cur = 0.62
    cur_x = margin + inner * u_cur
    us = sorted(set([0.12 + 0.76 * (i / 64.0) for i in range(65)] + [u_cur]))

    # 3. 次通道平滑爬升曲线（32px+ 呈现）
    if not tiny:
        stroke2 = inner * (0.056 if small else 0.046)
        pts2 = [pt(u, _scope_curve2_v(u)) for u in us]
        _draw_thick_polyline(draw, pts2, stroke2, c2_rgba)

    # 4. 主通道舒展拱形波形
    stroke1 = inner * (0.120 if tiny else 0.074 if small else 0.058)
    pts1 = [pt(u, _scope_curve1_v(u, tiny=tiny)) for u in us]
    _draw_thick_polyline(draw, pts1, stroke1, c1_rgba)

    # 5. 标志性瑞士陶红垂直游标线 + 顶部游标手柄（48px+）
    cur_w = max(2, int(round(inner * (0.088 if tiny else 0.044 if small else 0.028))))
    top_y = margin + inner * (0.14 if tiny else 0.13)
    bot_y = margin + inner * (0.86 if tiny else 0.87)
    draw.line([(cur_x, top_y), (cur_x, bot_y)], fill=cur_rgba, width=cur_w)

    if not small:
        hw, hh = inner * 0.115, inner * 0.082
        draw.rounded_rectangle(
            (cur_x - hw / 2.0, top_y - hh * 0.1, cur_x + hw / 2.0, top_y + hh * 0.9),
            radius=inner * 0.024,
            fill=cur_rgba,
        )

    # 6. 解析对齐的游标-波形交点实心圆 + 清晰外描环
    h1x, h1y = pt(u_cur, _scope_curve1_v(u_cur, tiny=tiny))
    dot1_r = inner * (0.125 if tiny else 0.080 if small else 0.062)
    ring1_r = dot1_r * (1.36 if tiny else 1.44)
    draw.ellipse((h1x - ring1_r, h1y - ring1_r, h1x + ring1_r, h1y + ring1_r), fill=ring_rgba)
    draw.ellipse((h1x - dot1_r, h1y - dot1_r, h1x + dot1_r, h1y + dot1_r), fill=cur_rgba)

    if not small:
        h2x, h2y = pt(u_cur, _scope_curve2_v(u_cur))
        dot2_r = inner * 0.045
        ring2_r = dot2_r * 1.48
        draw.ellipse((h2x - ring2_r, h2y - ring2_r, h2x + ring2_r, h2y + ring2_r), fill=ring_rgba)
        draw.ellipse((h2x - dot2_r, h2y - dot2_r, h2x + dot2_r, h2y + dot2_r), fill=dot2_rgba)

    canvas.putalpha(ImageChops.multiply(canvas.split()[3], plate_mask))

    out = canvas.resize((target_size, target_size), Image.LANCZOS)
    if target_size >= 64:
        out = out.filter(ImageFilter.UnsharpMask(radius=0.8, percent=28, threshold=2))
    return out


def _write_icon_variant(*, light: bool, png_dest: Path, sizes_dir: Path,
                        ico_dests: tuple[Path, ...]) -> None:
    label = "浅色 Light" if light else "深色 Dark"
    png_dest.parent.mkdir(parents=True, exist_ok=True)
    sizes_dir.mkdir(parents=True, exist_ok=True)

    main_png = render_icon(RUNTIME_SIZE, light=light)
    main_png.save(png_dest, format="PNG", optimize=True)
    print(f"[ICON] 运行期主图（{label}）→ {png_dest.relative_to(ROOT)} "
          f"({RUNTIME_SIZE}px, {png_dest.stat().st_size} B)")

    rendered: dict[int, object] = {}
    for size in ICO_SIZES:
        img = render_icon(size, light=light)
        rendered[size] = img
        dest = sizes_dir / f"icon_{size}.png"
        img.save(dest, format="PNG", optimize=True)
    print(f"[ICON] 运行期多尺寸 PNG（{label}）→ {sizes_dir.relative_to(ROOT)}/ "
          f"({', '.join(str(s) for s in ICO_SIZES)} px)")

    for ico_dest in ico_dests:
        write_ico(rendered, ico_dest)


def write_runtime_assets() -> None:
    """生成深色与浅色双版 512px 主图、多尺寸 PNG 集与多尺寸 .ico。"""
    _write_icon_variant(
        light=False,
        png_dest=RUNTIME_PNG,
        sizes_dir=RUNTIME_SIZES_DIR,
        ico_dests=(PKG_ICO, RUNTIME_ICO),
    )
    _write_icon_variant(
        light=True,
        png_dest=RUNTIME_LIGHT_PNG,
        sizes_dir=RUNTIME_LIGHT_SIZES_DIR,
        ico_dests=(RUNTIME_LIGHT_ICO,),
    )


def write_ico(rendered: dict[int, object], dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # 按降序或升序铺满全部精确尺寸；使用 PNG 压缩/BMP 兼容写入。
    # 256px 作为主图传入 save()，其余精确尺寸经 append_images 写入，防止 Pillow 误缩放。
    exact = [rendered[s] for s in ICO_SIZES]
    base = rendered[256]
    base.save(
        dest,
        format="ICO",
        sizes=[(s, s) for s in ICO_SIZES],
        append_images=exact,
        bitmap_format="bmp",
    )
    print(f"[ICON] Windows ICO → {dest.relative_to(ROOT)} "
          f"({len(ICO_SIZES)} 尺寸, {dest.stat().st_size} B)")
    return dest


def write_icns(dest: Path) -> Path | None:
    """生成 macOS .icns：优先调用 iconutil，受限时回退 Pillow 原生 ICNS 写入。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    cache: dict[int, object] = {}
    for size in sorted(set(ICONSET.values())):
        cache[size] = render_icon(size)

    iconutil = shutil.which("iconutil")
    if iconutil:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            iconset = Path(tmp) / "icon.iconset"
            iconset.mkdir()
            for name, size in ICONSET.items():
                cache[size].save(iconset / name, format="PNG")
            proc = subprocess.run(
                [iconutil, "--convert", "icns", str(iconset), "--output", str(dest)],
                capture_output=True, text=True,
            )
            if proc.returncode == 0:
                print(f"[ICON] macOS ICNS → {dest.relative_to(ROOT)} "
                      f"({len(ICONSET)} 尺寸, {dest.stat().st_size} B)")
                return dest

    # 回退：Pillow 原生 ICNS 写入（跨平台且无系统服务依赖）
    icns_sizes = (16, 32, 64, 128, 256, 512, 1024)
    cache[1024].save(
        dest,
        format="ICNS",
        append_images=[cache[s] for s in icns_sizes if s != 1024],
    )
    print(f"[ICON] macOS ICNS (Pillow) → {dest.relative_to(ROOT)} "
          f"({len(icns_sizes)} 尺寸, {dest.stat().st_size} B)")
    return dest


def write_preview(dest: Path) -> Path:
    """在浅色资源管理器 / 深色任务栏 / 中性灰桌面三种真实背景上拼出全尺寸检查图。"""
    Image, _, ImageDraw, _ = _pil()
    sizes = (16, 24, 32, 48, 64, 128, 256)
    imgs = {s: render_icon(s) for s in sizes}
    bgs = (
        ("Light Explorer (#FFFFFF)", (255, 255, 255, 255)),
        ("Dark Taskbar (#141414)", (20, 20, 20, 255)),
        ("Desktop Wallpaper (#3A4A5C)", (58, 74, 92, 255)),
    )
    gap = 20
    pad_x = 24
    pad_y = 18
    row_h = max(sizes) + pad_y * 2
    width = sum(sizes) + gap * (len(sizes) - 1) + pad_x * 2
    height = row_h * len(bgs)

    sheet = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    for row_idx, (_label, color) in enumerate(bgs):
        y0 = row_idx * row_h
        draw.rectangle((0, y0, width, y0 + row_h), fill=color)
        x = pad_x
        for size in sizes:
            y = y0 + pad_y + (max(sizes) - size) // 2
            sheet.alpha_composite(imgs[size], (x, y))
            x += size + gap

    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest, format="PNG")
    print(f"[ICON] 多背景尺寸检查图 → {dest}")
    return dest


def _load_banner_font(size: int, *, bold: bool = False, mono: bool = False, cjk: bool = False):
    from PIL import ImageFont

    if mono:
        candidates = [
            ("/System/Library/Fonts/Menlo.ttc", 1 if bold else 0),
            ("/System/Library/Fonts/Monaco.ttf", 0),
        ]
    elif cjk:
        candidates = [
            ("/System/Library/Fonts/Hiragino Sans GB.ttc", 1 if bold else 0),
            ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
            ("/System/Library/Fonts/PingFang.ttc", 0),
        ]
    else:
        candidates = [
            ("/System/Library/Fonts/Avenir Next.ttc", 0 if bold else 7),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1 if bold else 0),
            ("/System/Library/Fonts/Helvetica.ttc", 1 if bold else 0),
        ]
    for path, idx in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size, index=idx)
            except OSError:
                continue
    return ImageFont.load_default()


def render_readme_banner(dark: bool = False, lang: str = "zh") -> object:
    """生成与 v1.0 界面视觉统一的 GitHub README 浅/深双版中英文 Hero 横幅（1600×420）。"""
    Image, ImageChops, ImageDraw, ImageFilter = _pil()
    W, H = 1600, 420
    is_en = str(lang or "zh").lower().startswith("en")
    bg_rgb = (13, 17, 23) if dark else (255, 255, 255)
    canvas = Image.new("RGBA", (W, H), (*bg_rgb, 255))

    # 1. 细腻的工程风背景网格 + 温和暖陶/普鲁士蓝氛围光（边缘融入 GitHub 底色）
    grid_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid_layer)
    grid_col = (236, 234, 228, 12) if dark else (28, 27, 25, 11)
    step = 40
    for x in range(0, W, step):
        gd.line([(x, 0), (x, H)], fill=grid_col, width=1)
    for y in range(0, H, step):
        gd.line([(0, y), (W, y)], fill=grid_col, width=1)

    fade = Image.new("L", (W, H), 0)
    fd = ImageDraw.Draw(fade)
    fd.ellipse((140, 26, W - 140, H - 26), fill=255)
    fade = fade.filter(ImageFilter.GaussianBlur(radius=80))
    grid_layer.putalpha(ImageChops.multiply(grid_layer.split()[3], fade))
    canvas = Image.alpha_composite(canvas, grid_layer)

    glow_left = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gld = ImageDraw.Draw(glow_left)
    gld.ellipse((165, 60, 565, 360), fill=(212, 114, 78, 38 if dark else 22))
    glow_left = glow_left.filter(ImageFilter.GaussianBlur(radius=68))
    canvas = Image.alpha_composite(canvas, glow_left)

    glow_right = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grd = ImageDraw.Draw(glow_right)
    grd.ellipse((980, 40, 1460, 380), fill=(107, 158, 184, 22 if dark else 14))
    glow_right = glow_right.filter(ImageFilter.GaussianBlur(radius=76))
    canvas = Image.alpha_composite(canvas, glow_right)

    # 2. 放置 216px 应用图标（浅色横幅用象牙白版，深色横幅用阳极炭黑版）
    icon_size = 216
    icon_img = render_icon(icon_size, light=(not dark))
    icon_x = 185
    icon_y = (H - icon_size) // 2

    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        (icon_x + 12, icon_y + 18, icon_x + icon_size - 12, icon_y + icon_size - 6),
        radius=44,
        fill=(0, 0, 0, 120 if dark else 44),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=22))
    canvas = Image.alpha_composite(canvas, shadow)
    canvas.alpha_composite(icon_img, (icon_x, icon_y))

    # 3. 右侧精密排版：眉标 + 主标题 + 副标题 + 能力胶囊（暖石/炭灰配色，无技术栈堆砌）
    draw = ImageDraw.Draw(canvas)
    tx = icon_x + icon_size + 56
    title_col = (236, 234, 228, 255) if dark else (28, 27, 25, 255)
    sub_col = (165, 160, 152, 255) if dark else (90, 87, 81, 255)
    accent_rgb = (212, 114, 78) if dark else (194, 77, 44)
    pill_bg = (30, 30, 28, 255) if dark else (243, 241, 236, 255)
    pill_bd = (56, 54, 50, 255) if dark else (220, 216, 206, 255)
    pill_tx = (214, 210, 202, 255) if dark else (58, 55, 50, 255)

    f_title = _load_banner_font(68, bold=True)
    f_sub = _load_banner_font(25 if is_en else 26, bold=False, cjk=not is_en)
    f_eyebrow = _load_banner_font(15, bold=True, mono=True)
    f_tag = _load_banner_font(15, bold=False, mono=is_en, cjk=not is_en)

    # 顶部眉标 + 暖陶圆点
    draw.ellipse((tx, 100, tx + 10, 110), fill=(*accent_rgb, 255))
    draw.text((tx + 20, 96), "VECTOR BLF  ·  INCA .DAT  ·  CAN / CAN FD",
              font=f_eyebrow, fill=(*accent_rgb, 235))

    # 主标题
    draw.text((tx, 126), "Fast BLF Converter", font=f_title, fill=title_col)

    # 副标题
    subtitle = (
        "Waveform Analyzer, Time-Range Slicer & Batch Log Exporter"
        if is_en
        else "车规级波形分析、时间范围截取与批量日志导出工作台"
    )
    draw.text((tx, 216), subtitle, font=f_sub, fill=sub_col)

    # 底部四枚面向使用者的核心能力胶囊
    tags = (
        ("Full-Width Lanes", "Time-Range Slicing", "CSV · Parquet · Excel · HTML", "Windows & macOS")
        if is_en
        else ("全宽泳道 · 双游标", "时间范围截取", "CSV · Parquet · Excel · HTML", "Windows · macOS")
    )
    px = tx
    py = 278
    for tag in tags:
        bbox = draw.textbbox((0, 0), tag, font=f_tag)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pw = tw + 26
        ph = max(34, th + 16)
        draw.rounded_rectangle((px, py, px + pw, py + ph), radius=8, fill=pill_bg, outline=pill_bd, width=1)
        ty_off = py + (ph - th) // 2 - bbox[1]
        draw.text((px + 13, ty_off), tag, font=f_tag, fill=pill_tx)
        px += pw + 12

    return canvas.convert("RGB")


def write_readme_banners() -> None:
    """输出浅色 / 深色 × 中 / 英文四版 README 顶部横幅（docs/assets/banner-v2*.png）。"""
    out_dir = ROOT / "docs" / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = (
        (False, "zh", "banner-v2.png"),
        (True, "zh", "banner-v2-dark.png"),
        (False, "en", "banner-v2-en.png"),
        (True, "en", "banner-v2-dark-en.png"),
    )
    for dark, lang, name in specs:
        dest = out_dir / name
        img = render_readme_banner(dark=dark, lang=lang)
        img.save(dest, format="PNG", optimize=True)
        print(f"[ICON] README 横幅 → {dest.relative_to(ROOT)} ({dest.stat().st_size} B)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 v1.0.0 浅/深双版多尺寸 PNG / ICO / ICNS 与 README 横幅")
    parser.add_argument(
        "--preview",
        nargs="?",
        const=str(ROOT / "build" / "icon_preview_option_a.png"),
        default=None,
        help="额外输出多背景尺寸检查图（可省略路径）",
    )
    args = parser.parse_args(argv)

    write_runtime_assets()
    write_icns(PKG_ICNS)
    write_readme_banners()
    if args.preview:
        write_preview(Path(args.preview).expanduser())
    return 0


if __name__ == "__main__":
    sys.exit(main())
