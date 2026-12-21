# Fast BLF Converter 图标与横幅

定稿采用双通道曲线和隐形游标。橙色三角与两个等半径采样点垂直对齐，工程文件保留同一组曲线，并加上折角和滑块。

![应用与工程文件图标，日间在上，夜间在下](preview.png)

| 用途 | 日间 | 夜间 |
| --- | --- | --- |
| 应用主稿 | [SVG](app-light.svg) · [PNG](../../../gui/assets/icon_light.png) | [SVG](app-dark.svg) · [PNG](../../../gui/assets/icon.png) |
| 工程文件 | [SVG](project-light.svg) · [PNG](project-light.png) · [ICO](project-light.ico) · [ICNS](project-light.icns) | [SVG](project-dark.svg) · [PNG](project-dark.png) · [ICO](project-dark.ico) · [ICNS](project-dark.icns) |
| 中文横幅 | [PNG](../banner-v2.png) | [PNG](../banner-v2-dark.png) |
| 英文横幅 | [PNG](../banner-v2-en.png) | [PNG](../banner-v2-dark-en.png) |

## 维护与导出

主稿以 128 × 128 为坐标系，两个采样点半径均为 7.5。[小尺寸稿](optical/) 分别针对 16、24、32、48 像素绘制。48 和 64 像素共用半径为 8 的双点稿，32 和 40 像素只保留主交点，更小尺寸只保留三角与曲线。

从仓库根目录运行以下命令，需要 PySide6 和 Pillow。横幅使用 Avenir Next、Menlo、苹方和 Helvetica Neue。其他系统替换字体后，字宽可能变化。

```sh
python scripts/make_icons.py --bundle dist/FBC-brand.zip
```

脚本根据 SVG 主稿和 [横幅模板](banner.svg.in) 更新运行时图标、打包图标和四张 1600 × 420 的 README 横幅。压缩包另含可编辑的独立横幅 SVG、两套主题的 ICO、ICNS 和 16 至 1024 像素 PNG。

应用内图标随主题切换。Windows 和 macOS 打包图标沿用深色版。工程文件图标供后续文件关联使用。
