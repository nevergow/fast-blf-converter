#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Fast BLF Converter 精密仪控应用图标（方案 A：Carbon Dark + 信号朱砂红脉冲箭头）。

设计原则（对齐 ``gui/theme_tokens.py`` 的 Carbon Dark / Ceramic Light 品牌体系）：
* **圆角碳黑底板（Squircle）**：暖碳黑渐变（#262421 → #111110）+ 暖灰微高光内描边 +
  透明外安全边距，在浅色壁纸、白色资源管理器、深色任务栏和 macOS Dock 上均有清晰轮廓；
* **极简几何主体（≤3 组粗元素，零噪点、零小字）**：
  1. 信号朱砂红（#F06A4A → #B8381E）脉冲波形快进箭头（示波信号 + 高速转换）；
  2. 右侧暖瓷白（#F2EFE9）规整结构化数据条（按报文拆表 / 多通道输出）；
* **分尺寸像素优化（非大图硬裁）**：
  * ``48..1024px``（桌面 / 资源管理器 / Dock 主稿）：完整 3 条数据条 + 精细高光；
  * ``32px``（任务栏中图）：增大图形占空比 + 加粗线条 + 2 条高辨识数据条；
  * ``16..24px``（标题栏 / 小任务栏）：超粗脉冲快进箭头占满核心视野，16px 下依然刀刻般清晰。

派生全部同步产物：
* ``gui/assets/icon.png``                     —— 512×512 主图标
* ``gui/assets/icon.ico``                     —— 运行期多尺寸 ICO（Windows 标题栏/任务栏保真）
* ``gui/assets/icons/icon_<size>.png``        —— 16/24/32/48/64/128/256 多尺寸运行期 PNG
* ``packaging/icon.ico``                      —— Windows exe 资源图标（PyInstaller ``EXE(icon=...)``）
* ``packaging/icon.icns``                     —— macOS 应用图标（``iconutil`` 生成）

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


def _make_diagonal_gradient(size: int, top_left: tuple[int, int, int],
                            bottom_right: tuple[int, int, int]):
    """生成对角线性渐变 RGB 图像（快速向量化列插值）。"""
    Image, _, _, _ = _pil()
    # 先在 256×256 采样空间生成平滑渐变，再双线性放大，毫秒级且无色带。
    g = 256
    grad = Image.new("RGB", (g, g))
    px = grad.load()
    r0, g0, b0 = top_left
    r1, g1, b1 = bottom_right
    denom = float(2 * (g - 1))
    for y in range(g):
        for x in range(g):
            t = (x * 0.85 + y * 1.15) / denom
            t = max(0.0, min(1.0, t))
            px[x, y] = (
                int(round(r0 + (r1 - r0) * t)),
                int(round(g0 + (g1 - g0) * t)),
                int(round(b0 + (b1 - b0) * t)),
            )
    return grad.resize((size, size), Image.BILINEAR)


def _draw_thick_polyline(draw, points: list[tuple[float, float]], width: float,
                         fill: int | tuple[int, ...]) -> None:
    """绘制带圆润端帽与圆角衔接的等宽粗折线。"""
    radius = width / 2.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length <= 1e-6:
            continue
        nx, ny = -dy / length * radius, dx / length * radius
        quad = [
            (x0 + nx, y0 + ny),
            (x1 + nx, y1 + ny),
            (x1 - nx, y1 - ny),
            (x0 - nx, y0 - ny),
        ]
        draw.polygon(quad, fill=fill)
    for x, y in points:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)


def _draw_capsule(draw, x0: float, y0: float, x1: float, y1: float,
                  fill: int | tuple[int, ...]) -> None:
    """绘制水平圆头胶囊条。"""
    r = (y1 - y0) / 2.0
    draw.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=fill)


def render_icon(target_size: int):
    """按目标尺寸参数化超采样渲染「方案 A」应用图标。

    针对不同尺寸自动切换几何占比与细节密度，确保 16px ~ 1024px 全程锐利可辨。
    """
    Image, ImageChops, ImageDraw, ImageFilter = _pil()

    # 超采样倍率：小尺寸用更高倍率做精确像素抗锯齿，大尺寸 2x/4x 兼顾速度与锐度。
    if target_size <= 32:
        ss = 8
    elif target_size <= 128:
        ss = 4
    elif target_size <= 256:
        ss = 3
    else:
        ss = 2
    S = target_size * ss

    # 1. 分尺寸几何预设
    compact_tiny = target_size <= 24       # 16 / 24px：极限清晰，聚焦粗脉冲快进箭头
    compact_small = 24 < target_size <= 32  # 32px：加粗脉冲箭头 + 2 条暖白粗数据条

    if compact_tiny:
        margin_ratio = 0.035
        squircle_power = 5.4
    elif compact_small:
        margin_ratio = 0.048
        squircle_power = 5.6
    else:
        margin_ratio = 0.075
        squircle_power = 5.8

    margin = S * margin_ratio
    inner = S - 2.0 * margin
    cx = cy = S / 2.0
    half = inner / 2.0

    # 2. 碳黑仪控圆角底板（Squircle）
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sq_pts = _superellipse_points(cx, cy, half, half, power=squircle_power, steps=320)
    plate_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(plate_mask).polygon(sq_pts, fill=255)

    # 暖碳黑阳极氧化底色渐变（与 Carbon Dark #111110 / #181816 完美统一）
    plate_rgb = _make_diagonal_gradient(S, (42, 39, 36), (16, 16, 15)).convert("RGBA")

    # 内部左上角极轻微暖朱砂环境光（提升材质层次，避免死黑）
    glow_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow_layer)
    gx, gy = cx - inner * 0.10, cy - inner * 0.06
    gr = inner * 0.42
    gd.ellipse((gx - gr, gy - gr, gx + gr, gy + gr), fill=(216, 78, 46, 46))
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(1.0, inner * 0.14)))
    plate_rgb = Image.alpha_composite(plate_rgb, glow_layer)

    # 顶部极细高光折面（仪控面板微倒角质感，仅 32px 以上施加避免小图干扰）
    if not compact_tiny:
        border_w = max(2.0, inner * (0.022 if compact_small else 0.018))
        inner_pts = _superellipse_points(
            cx, cy, half - border_w, half - border_w, power=squircle_power, steps=320
        )
        inner_mask = Image.new("L", (S, S), 0)
        ImageDraw.Draw(inner_mask).polygon(inner_pts, fill=255)
        rim_mask = ImageChops.subtract(plate_mask, inner_mask)
        rim_grad = _make_diagonal_gradient(S, (92, 86, 78), (38, 36, 33)).convert("RGBA")
        rim_grad.putalpha(rim_mask)
        plate_rgb = Image.alpha_composite(plate_rgb, rim_grad)
    else:
        # 16/24px 加一圈 1 逻辑像素清晰的暖灰轮廓，保证在深色任务栏也与背景清晰分离
        border_w = max(1.0, S * 0.042)
        inner_pts = _superellipse_points(
            cx, cy, half - border_w, half - border_w, power=squircle_power, steps=256
        )
        inner_mask = Image.new("L", (S, S), 0)
        ImageDraw.Draw(inner_mask).polygon(inner_pts, fill=255)
        rim_mask = ImageChops.subtract(plate_mask, inner_mask)
        rim_solid = Image.new("RGBA", (S, S), (86, 80, 72, 220))
        rim_solid.putalpha(ImageChops.multiply(rim_mask, Image.new("L", (S, S), 215)))
        plate_rgb = Image.alpha_composite(plate_rgb, rim_solid)

    plate_rgb.putalpha(plate_mask)
    canvas = Image.alpha_composite(canvas, plate_rgb)

    # 坐标映射辅助：u, v ∈ [0, 1] 为底板内部归一化坐标
    def pt(u: float, v: float) -> tuple[float, float]:
        return (margin + inner * u, margin + inner * v)

    # 3. 核心主体①：信号朱砂红脉冲波形快进箭头
    arrow_mask = Image.new("L", (S, S), 0)
    ad = ImageDraw.Draw(arrow_mask)

    if compact_tiny:
        # 16/24px 专稿：极粗示波脉冲 + 对称锐利 Chevron 箭头撑满底板，16px 下刀刻般清晰
        stroke = inner * 0.125
        wave_pts = [
            pt(0.11, 0.52),
            pt(0.20, 0.52),
            pt(0.32, 0.24),
            pt(0.43, 0.76),
            pt(0.52, 0.50),
            pt(0.84, 0.50),
        ]
        _draw_thick_polyline(ad, wave_pts, stroke, 255)
        chevron_pts = [
            pt(0.67, 0.31),
            pt(0.86, 0.50),
            pt(0.67, 0.69),
        ]
        _draw_thick_polyline(ad, chevron_pts, stroke, 255)
    elif compact_small:
        # 32px 专稿：粗脉冲快进箭头 + 右侧 2 条规整暖白数据横条
        stroke = inner * 0.095
        wave_pts = [
            pt(0.10, 0.50),
            pt(0.17, 0.50),
            pt(0.27, 0.24),
            pt(0.37, 0.76),
            pt(0.45, 0.50),
            pt(0.63, 0.50),
        ]
        _draw_thick_polyline(ad, wave_pts, stroke, 255)
        chevron_pts = [
            pt(0.52, 0.34),
            pt(0.65, 0.50),
            pt(0.52, 0.66),
        ]
        _draw_thick_polyline(ad, chevron_pts, stroke, 255)
    else:
        # 48..1024px 主稿：精密脉冲波形 → 水平箭杆 → 对称快进箭头 + 右侧 3 条修长暖白结构化数据条
        stroke = inner * 0.078
        wave_pts = [
            pt(0.105, 0.50),
            pt(0.165, 0.50),
            pt(0.255, 0.24),
            pt(0.355, 0.76),
            pt(0.430, 0.50),
            pt(0.605, 0.50),
        ]
        _draw_thick_polyline(ad, wave_pts, stroke, 255)
        chevron_pts = [
            pt(0.505, 0.35),
            pt(0.625, 0.50),
            pt(0.505, 0.65),
        ]
        _draw_thick_polyline(ad, chevron_pts, stroke, 255)

    # 给脉冲箭头施加朱砂红高饱和光泽渐变 + 轻微红晕底影
    if not compact_tiny:
        shadow_mask = arrow_mask.filter(ImageFilter.GaussianBlur(radius=max(1.0, inner * 0.042)))
        shadow_layer = Image.new("RGBA", (S, S), (224, 90, 63, 95))
        shadow_layer.putalpha(ImageChops.multiply(shadow_mask, Image.new("L", (S, S), 110)))
        shadow_layer.putalpha(ImageChops.multiply(shadow_layer.split()[3], plate_mask))
        canvas = Image.alpha_composite(canvas, shadow_layer)

    arrow_grad = _make_diagonal_gradient(S, (248, 118, 82), (196, 56, 30)).convert("RGBA")
    arrow_grad.putalpha(arrow_mask)
    canvas = Image.alpha_composite(canvas, arrow_grad)

    # 4. 核心主体②：右侧暖瓷白结构化数据条（修长表格行造型，48px+ 为 3 条，32px 为 2 条）
    bars_mask = Image.new("L", (S, S), 0)
    bd = ImageDraw.Draw(bars_mask)
    if compact_small:
        x_start = 0.725
        bar_h = 0.095
        for v_center, x_end in ((0.36, 0.895), (0.64, 0.875)):
            x0, y0 = pt(x_start, v_center - bar_h / 2.0)
            x1, y1 = pt(x_end, v_center + bar_h / 2.0)
            _draw_capsule(bd, x0, y0, x1, y1, 255)
    elif not compact_tiny:
        x_start = 0.695
        bar_h = 0.072
        rows = (
            (0.32, 0.865),  # 上条（短）
            (0.50, 0.900),  # 中条（最长，与箭尖轴线对齐）
            (0.68, 0.840),  # 下条（错落节奏，像规整表格列）
        )
        for v_center, x_end in rows:
            x0, y0 = pt(x_start, v_center - bar_h / 2.0)
            x1, y1 = pt(x_end, v_center + bar_h / 2.0)
            _draw_capsule(bd, x0, y0, x1, y1, 255)

    if not compact_tiny:
        bars_grad = _make_diagonal_gradient(S, (247, 244, 238), (218, 212, 202)).convert("RGBA")
        bars_grad.putalpha(bars_mask)
        canvas = Image.alpha_composite(canvas, bars_grad)

    # 5. 超采样 LANCZOS 下采样到精确目标尺寸
    out = canvas.resize((target_size, target_size), Image.LANCZOS)
    if target_size >= 64:
        out = out.filter(ImageFilter.UnsharpMask(radius=0.8, percent=30, threshold=2))
    return out


def write_runtime_assets() -> None:
    """生成运行期 512px 主图、多尺寸 PNG 集与多尺寸运行期 .ico。"""
    RUNTIME_PNG.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_SIZES_DIR.mkdir(parents=True, exist_ok=True)

    main_png = render_icon(RUNTIME_SIZE)
    main_png.save(RUNTIME_PNG, format="PNG", optimize=True)
    print(f"[ICON] 运行期主图 → {RUNTIME_PNG.relative_to(ROOT)} "
          f"({RUNTIME_SIZE}px, {RUNTIME_PNG.stat().st_size} B)")

    rendered: dict[int, object] = {}
    for size in ICO_SIZES:
        img = render_icon(size)
        rendered[size] = img
        dest = RUNTIME_SIZES_DIR / f"icon_{size}.png"
        img.save(dest, format="PNG", optimize=True)
    print(f"[ICON] 运行期多尺寸 PNG → {RUNTIME_SIZES_DIR.relative_to(ROOT)}/ "
          f"({', '.join(str(s) for s in ICO_SIZES)} px)")

    # 同时写 packaging/icon.ico 与 gui/assets/icon.ico（两者完全一致，避免运行期覆盖小尺寸）
    write_ico(rendered, PKG_ICO)
    write_ico(rendered, RUNTIME_ICO)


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

    # 2. 放置 216px 应用图标（带柔和接触阴影）
    icon_size = 216
    icon_img = render_icon(icon_size)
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
    parser = argparse.ArgumentParser(description="生成方案 A 多尺寸 PNG / ICO / ICNS 与 README 横幅")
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
