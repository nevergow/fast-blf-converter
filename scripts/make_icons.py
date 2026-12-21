#!/usr/bin/env python3
"""从 docs/assets/brand 的定稿 SVG 生成日夜图标及中英文 README 横幅。

运行 python scripts/make_icons.py [--preview [PATH]] [--bundle PATH]。
依赖 PySide6 和 Pillow。横幅字体与素材目录说明见 docs/assets/brand/README.md。
"""

from __future__ import annotations

import argparse
import os
import struct
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from string import Template
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "docs" / "assets"
BRAND = ASSETS / "brand"
RUNTIME = ROOT / "gui" / "assets"
PACKAGING = ROOT / "packaging"
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_SIZES = {
    b"icp4": 16, b"icp5": 32, b"ic07": 128, b"ic08": 256, b"ic09": 512,
    b"ic11": 32, b"ic12": 64, b"ic13": 256, b"ic14": 512, b"ic10": 1024,
}


def banner_svg(dark: bool, lang: str) -> str:
    theme = "dark" if dark else "light"
    icon = (BRAND / f"app-{theme}.svg").read_text(encoding="utf-8")
    colors = (
        dict(bg="#191918", ink="#F2EFE8", sub="#C2C0BA", red="#F47B4E", blue="#7BB3D1",
             grid="#302F2D", tick="#77756E") if dark else
        dict(bg="#FAF9F6", ink="#1C1B19", sub="#545550", red="#D04D24", blue="#215F83",
             grid="#E7E5DF", tick="#A5A29A")
    )
    if lang == "en":
        font, size = "Helvetica Neue", 30
        subtitle = "Waveform analysis, log slicing and batch export"
    else:
        font, size = "PingFang SC", 32
        subtitle = "波形分析、日志截取与批量导出"
    vertical = [f"M{x} 70V350" for x in range(1064, 1601, 56)]
    horizontal = [f"M1050 {y}H1600" for y in range(70, 351, 56)]
    ticks = [f"M{x} 350v{-14 if x % 56 == 0 else -6}" for x in range(1064, 1601, 14)]
    template = Template((BRAND / "banner.svg.in").read_text(encoding="utf-8"))
    return template.substitute(
        **colors, icon=icon.split("<svg", 1)[1].split(">", 1)[1].split("</svg>")[0].strip(),
        subtitle=subtitle, font=font, size=size,
        grid_lines=" ".join(vertical + horizontal), ticks=" ".join(ticks),
    )


def raster(svg: str, width: int, height: int, scale: int) -> Image.Image:
    renderer = QSvgRenderer(svg.encode("utf-8"))
    if not renderer.isValid():
        raise ValueError("SVG 解析失败")
    image = QImage(width * scale, height * scale, QImage.Format_RGBA8888)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        renderer.render(painter)
    pixels = Image.frombytes("RGBA", (image.width(), image.height()), image.constBits().tobytes())
    method = Image.Resampling.BOX if width <= 20 else Image.Resampling.LANCZOS
    return pixels.resize((width, height), method)


def render_icon(target_size: int, *, light: bool = False, project: bool = False) -> Image.Image:
    """16/24 无点，32 单点，48/64 双点加粗，较大尺寸用原稿。"""
    folder = BRAND
    for limit, master in ((16, 16), (24, 24), (40, 32), (64, 48)):
        if target_size <= limit:
            folder = BRAND / "optical" / str(master)
            break
    name = ("project" if project else "app") + ("-light" if light else "-dark")
    svg = (folder / f"{name}.svg").read_text(encoding="utf-8")
    scale = 8 if target_size <= 64 else 4 if target_size <= 256 else 2
    return raster(svg, target_size, target_size, scale)


def encode(image: Image.Image, fmt: str = "PNG", **options) -> bytes:
    buf = BytesIO()
    image.save(buf, format=fmt, **options)
    return buf.getvalue()


def icns(pngs: dict[int, bytes]) -> bytes:
    # 按标准 1x / 2x 槽位写入原始 PNG，保留 16 和 32 px 专稿。
    chunks = []
    for code, size in ICNS_SIZES.items():
        png = pngs[size]
        chunks.append(struct.pack(">4sI", code, 8 + len(png)) + png)
    data = b"".join(chunks)
    return struct.pack(">4sI", b"icns", 8 + len(data)) + data


def write_icons(bundle: ZipFile | None) -> None:
    for light, theme in ((True, "light"), (False, "dark")):
        suffix = "_light" if light else ""
        for project, role in ((False, "app"), (True, "project")):
            name = f"{role}-{theme}"
            sizes = sorted({*ICO_SIZES, 20, 40, 96, 512, 1024})
            images = {n: render_icon(n, light=light, project=project) for n in sizes}
            pngs = {n: encode(image) for n, image in images.items()}
            ico = encode(images[256], "ICO", sizes=[(s, s) for s in ICO_SIZES],
                         append_images=[images[s] for s in ICO_SIZES if s < 256])
            mac = icns(pngs)
            if project:
                for ext, data in (("png", pngs[512]), ("ico", ico), ("icns", mac)):
                    (BRAND / f"{name}.{ext}").write_bytes(data)
            else:
                folder = RUNTIME / f"icons{suffix}"
                folder.mkdir(parents=True, exist_ok=True)
                for n in ICO_SIZES:
                    (folder / f"icon_{n}.png").write_bytes(pngs[n])
                (RUNTIME / f"icon{suffix}.png").write_bytes(pngs[512])
                (RUNTIME / f"icon{suffix}.ico").write_bytes(ico)
                if not light:
                    (PACKAGING / "icon.ico").write_bytes(ico)
                    (PACKAGING / "icon.icns").write_bytes(mac)
            if bundle:
                bundle.write(BRAND / f"{name}.svg", f"{name}/{name}.svg")
                for master in sorted((BRAND / "optical").glob(f"*/{name}.svg")):
                    bundle.write(master, f"{name}/{name}-{master.parent.name}.svg")
                for n, png in pngs.items():
                    bundle.writestr(f"{name}/{name}-{n}.png", png)
                bundle.writestr(f"{name}/{name}.ico", ico)
                bundle.writestr(f"{name}/{name}.icns", mac)
            print(f"[ICON] {name}")


def write_banners(bundle: ZipFile | None) -> None:
    for dark in (False, True):
        for lang in ("zh", "en"):
            name = "banner-v2" + ("-dark" if dark else "") + ("-en" if lang == "en" else "")
            svg = banner_svg(dark, lang)
            png = raster(svg, 1600, 420, 3).convert("RGB")
            dest = ASSETS / f"{name}.png"
            png.save(dest, optimize=True)
            if bundle:
                bundle.writestr(f"banners/{name}.svg", svg)
                bundle.write(dest, f"banners/{name}.png")
            print(f"[BANNER] {dest.name}")


def write_preview(dest: Path) -> None:
    """逐个尺寸展示应用与工程文件，供日夜主题原像素对照。"""
    sizes = (128, 64, 48, 32, 24, 16)
    width = sum(2 * n + 50 for n in sizes)
    sheet = Image.new("RGB", (width, 340), "#F3F1EC")
    sheet.paste("#181816", (0, 170, width, 340))
    for row in (0, 1):
        x = 18
        for n in sizes:
            for project in (False, True):
                img = render_icon(n, light=row == 0, project=project)
                sheet.paste(img, (x, 170 * row + (170 - n) // 2), img)
                x += n + 14
            x += 22
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest, "PNG")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path, nargs="?", const=ROOT / "build/icon_preview_option_a.png")
    parser.add_argument("--bundle", type=Path, help="额外打包图标、可编辑横幅及 PNG")
    args = parser.parse_args(argv)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # SVG 文字排版需要在整个渲染过程中保留 Qt 应用实例。
    _app = QGuiApplication.instance() or QGuiApplication([])
    if args.bundle:
        args.bundle.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.bundle, "w", ZIP_DEFLATED) if args.bundle else nullcontext() as bundle:
        write_icons(bundle)
        write_banners(bundle)
        write_preview(BRAND / "preview.png")
        if bundle:
            bundle.write(BRAND / "preview.png", "preview.png")
    if args.preview:
        if args.preview.resolve() != BRAND / "preview.png":
            write_preview(args.preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
