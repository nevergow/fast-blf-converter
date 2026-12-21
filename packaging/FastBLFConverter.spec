# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 —— Fast BLF Converter（Windows 绿色便携版）。

合规约束（见 docs/SPEC.md §1）：
* 只用 ``onedir`` + ``COLLECT``，**严禁 onefile**：onefile 每次启动都会把
  扩展模块/DLL 释放到 ``%TEMP%``，属于"自我释放"行为，极易触发企业 EDR/杀软拦截。
* ``console=False``（等价于 ``--windowed``）：不弹黑框；全程零权限纯用户态，
  不写注册表、不写 ``Program Files``/``System32``，产物只落在项目 ``dist/`` 内。

用法（由 build_windows_portable.bat 调用）::

    pyinstaller --noconfirm --clean packaging\\FastBLFConverter.spec
"""

from pathlib import Path
import sys

# ------------------------------------------------------------------ 路径定位 --
# ``SPECPATH`` 由 PyInstaller 在执行 spec 前注入。不同版本/调用方式下它可能是
# spec 所在目录、项目根或 spec 文件本身，这里统一向上回溯到含 gui/main.py 的根。
def _find_project_root(start: Path) -> Path:
    for candidate in (start, *start.parents):
        if (candidate / "gui" / "main.py").is_file():
            return candidate
    return start


_SPEC_START = Path(SPECPATH).resolve()  # noqa: F821 - PyInstaller 注入的全局变量
ROOT = _find_project_root(_SPEC_START if _SPEC_START.is_dir() else _SPEC_START.parent)


# ---------------------------------------------------------------------- 分析 --
a = Analysis(
    [str(ROOT / "gui" / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    # 把 theme.qss 放进产物的 gui/ 子目录：与开发态 ``gui/theme.qss`` 相对路径一致，
    # gui/main.py 里的 resolve_theme_path() 无需分支即可同时命中两种形态。
    # gui/assets/ 一并收进去（v0.3 的离线 HTML 报告要内嵌里面的 echarts.min.js）：
    # 冻结态缺失该文件时报告会失败，所以必须在打包期就带上。
    datas=[
        (str(ROOT / "gui" / "theme.qss"), "gui"),
        (str(ROOT / "gui" / "theme_light.qss"), "gui"),
        (str(ROOT / "gui" / "assets"), "gui/assets"),
    ],
    # 内核是延迟导入（运行时 try/except import），静态分析抓不到，必须显式声明。
    hiddenimports=[
        "fast_blf_core",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "palettes",
        "signal_history",
        "updater",
        "view_tabs",
        "computed_expr",
        "export_formula_panel",
        "export_defaults",
        "i18n",
        "blf_widgets",
        "signal_tree",
        "signal_search",
        "dbc_filter",
        "main_worker",
        "main_dialogs",
        "theme_loader",
        "selftest_core",
        "selftest_convert",
        "selftest_plot",
        "plot_format",
        "plot_enum",
        "plot_enum_query",
        "plot_dialogs",
        "plot_pickers",
        "plot_minimap",
        "plot_refinement",
        "plot_render_buffer",
        "plot_resolution",
        "plot_transport",
        "plot_viewport",
        "plot_xy",
        "plot_xy_readout",
        "plot_live_readouts",
        "plot_color_actions",
        "plot_view_panel_window",
        "plot_y_range",
        "plot_clipboard",
        "plot_lane_heights",
        "plot_lane_popup",
        "plot_readout_panels",
        "plot_signal_panel",
        "plot_axis_panel",
        "plot_selected_list",
        "plot_selected_panel",
        "plot_style_drawer",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 排除本应用完全不用的大包，显著压缩 onedir 体积与启动扫描面。
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "IPython",
        "pytest",
    ],
    noarchive=False,
)

# Rust 扩展 fast_blf_core 以 abi3-py310 构建（见 crates/fast_blf_core/Cargo.toml
# 的 pyo3 features），产物是单个自包含的 ``fast_blf_core.pyd``；PyInstaller 会沿
# ``hiddenimports`` 自动抓取它以及 PySide6 自带的 Qt DLL。
# 因此这里**不要**用 ``collect_dynamic_libs("fast_blf_core")`` 之类再去捞额外 dll ——
# abi3 扩展没有旁挂的动态库，强行收集只会把无关 DLL 带进包、徒增体积与 EDR 误报面。

pyz = PYZ(a.pure)


# ------------------------------------------------------------------ 图标与版本 --
# Windows exe 用 icon.ico，macOS .app 用 icon.icns（均由 scripts/make_icons.py 随仓库提交）。
import re as _re

def _read_workspace_version(root: Path) -> str:
    cargo = root / "Cargo.toml"
    if cargo.is_file():
        m = _re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    return "1.0.1"

_APP_VERSION = _read_workspace_version(ROOT)
_ICON_ICO = ROOT / "packaging" / "icon.ico"
_ICON_ICNS = ROOT / "packaging" / "icon.icns"
if sys.platform == "win32" and _ICON_ICO.is_file():
    _EXE_ICON = str(_ICON_ICO)
elif sys.platform == "darwin" and _ICON_ICNS.is_file():
    _EXE_ICON = str(_ICON_ICNS)
else:
    _EXE_ICON = None


# ------------------------------------------------------------------ 可执行体 --
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # onedir 关键：依赖不塞进 exe，交给下面的 COLLECT
    name="FastBLFConverter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # 不做 UPX 压壳：加壳会明显提高被杀软/EDR 误报的概率
    console=False,  # 等价 --windowed，无控制台窗口
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_EXE_ICON,  # Windows exe 图标；其他平台为 None（详见上面「图标」一节）
)


# -------------------------------------------------------------------- 目录集 --
# 只生成目录（COLLECT），不生成单文件；这正是 SPEC.md 要求的绿色 onedir 形态。
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FastBLFConverter",
)

# macOS 生成标准 .app 捆绑包（Apple Silicon / Universal 均适用，支持 Retina 高清渲染）。
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="FastBLFConverter.app",
        icon=str(_ICON_ICNS) if _ICON_ICNS.is_file() else None,
        bundle_identifier="com.fastblf.converter",
        info_plist={
            "CFBundleName": "Fast BLF Converter",
            "CFBundleDisplayName": "Fast BLF Converter",
            "CFBundleShortVersionString": _APP_VERSION,
            "CFBundleVersion": _APP_VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
