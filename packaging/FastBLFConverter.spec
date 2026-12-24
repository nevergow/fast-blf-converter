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
import shutil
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
        (str(ROOT / "skills" / "fast-blf-analysis"), "skills/fast-blf-analysis"),
        (str(ROOT / "docs" / "schemas"), "docs/schemas"),
        (str(ROOT / "docs" / "AI_MCP_GUIDE.md"), "docs"),
        (str(ROOT / "LICENSE"), "."),
        (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
        (str(ROOT / "LICENSES"), "LICENSES"),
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
        "formula_formatter",
        "formula_catalog",
        "formula_templates",
        "formula_editor_widget",
        "formula_resource_panel",
        "formula_dialog_v2",
        "external_recipes",
        "external_preview",
        "external_data_panel",
        "external_merge",
        "external_signal_tree",
        "sidebar_tree_toggle",
        "external_source_preflight",
        "external_import_dialog",
        "external_align_dialog",
        "project_session",
        "export_formula_panel",
        "export_defaults",
        "i18n",
        "blf_widgets",
        "signal_tree",
        "signal_search",
        "dbc_filter",
        "main_worker",
        "main_dialogs",
        "event_annotations",
        "event_search_logic",
        "event_search_model",
        "event_search_strings",
        "event_search_form",
        "event_search_chrome",
        "event_search_style",
        "event_search_panel",
        "event_search_dock",
        "platform_polish",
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
        "plot_session_range",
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
        "cli",
        "cli.main",
        "cli.mcp_server",
        "cli.schema",
        "cli.session_core",
        "cli.cmd_inspect",
        "cli.cmd_stats",
        "cli.cmd_events",
        "cli.cmd_slice",
        "cli.cmd_export",
        "cli.v2_schema",
        "cli.v2_context",
        "cli.v2_session",
        "cli.v2_expr_parse",
        "cli.v2_inspect",
        "cli.v2_filter",
        "cli.v2_derive",
        "cli.v2_variables",
        "cli.v2_aggregate",
        "cli.v2_detect",
        "cli.v2_render",
        "cli.v2_export",
        "cli.v2_pipeline",
        "cli.v2_service",
        "cli.toolbox_mapping",
        "cli.toolbox_service",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 排除本应用完全不用的大包及未使用的 PySide6/Qt 模块（含仅 GPLv3/商业授权的
    # QtVirtualKeyboard），消除 GPLv3 合规风险并压缩 onedir 体积与启动扫描面。
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "IPython",
        "pytest",
        "PySide6.QtVirtualKeyboard",
        "PySide6.QtQml",
        "PySide6.QtQmlCore",
        "PySide6.QtQmlMeta",
        "PySide6.QtQmlModels",
        "PySide6.QtQmlWorkerScript",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtQuickControls2",
        "PySide6.QtQuick3D",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtSvg",
        "PySide6.QtSvgWidgets",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtDBus",
        "PySide6.QtNetwork",
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtTest",
    ],
    noarchive=False,
)

# ------------------------------------------------------ Qt 未使用模块二进制过滤 --
# PyInstaller 的 PySide6 hook 仍可能通过插件（如 platforminputcontexts /
# imageformats / tls）把 QtVirtualKeyboard（仅 GPLv3/商业授权）、QtQml*、
# QtQuick、QtPdf、QtSvg、QtOpenGL、QtNetwork 等模块带入产物。
# 这里按跨平台路径子串（macOS .framework/.dylib、Windows Qt6*.dll）过滤掉
# 未使用的 Qt 模块及仅依赖它们的插件；保留 QtCore/QtGui/QtWidgets 及其运行时依赖
# （含 platforms、styles、常规 imageformats；macOS/Linux 上 QtGui 动态链接
# QtDBus，因此仅排除 PySide6/QtDBus Python 绑定，Windows 上完整排除 QtDBus）。
_QT_EXCLUDED_SUBSTRINGS = (
    "qtvirtualkeyboard",
    "qtqml",
    "qt6qml",
    "pyside6qml",
    "qtquick",
    "qt6quick",
    "qtpdf",
    "qt6pdf",
    "qtsvg",
    "qt6svg",
    "qtopengl",
    "qt6opengl",
    "qtnetwork",
    "qt6network",
    "qtwebengine",
    "qt6webengine",
    "pyside6/qtdbus",
    "plugins/platforminputcontexts/",
    "plugins/networkinformation/",
    "plugins/tls/",
    "imageformats/libqpdf",
    "imageformats/qpdf.",
    "imageformats/libqsvg",
    "imageformats/qsvg.",
    "iconengines/libqsvgicon",
    "iconengines/qsvgicon.",
    "plugins/generic/libqtuiotouchplugin",
    "plugins/generic/qtuiotouchplugin",
)
if sys.platform == "win32":
    _QT_EXCLUDED_SUBSTRINGS += ("qtdbus", "qt6dbus")


def _is_excluded_qt_entry(entry) -> bool:
    dest = str(entry[0]).replace("\\", "/").lower()
    src = str(entry[1]).replace("\\", "/").lower()
    return any(
        token in dest or token in src for token in _QT_EXCLUDED_SUBSTRINGS
    )


a.binaries = [entry for entry in a.binaries if not _is_excluded_qt_entry(entry)]
a.datas = [entry for entry in a.datas if not _is_excluded_qt_entry(entry)]

# Rust 扩展 fast_blf_core 以 abi3-py310 构建（见 crates/fast_blf_core/Cargo.toml
# 的 pyo3 features），产物是单个自包含的 ``fast_blf_core.pyd``；PyInstaller 会沿
# ``hiddenimports`` 自动抓取它以及 PySide6 自带的 Qt DLL。
# 因此这里**不要**用 ``collect_dynamic_libs("fast_blf_core")`` 之类再去捞额外 dll ——
# abi3 扩展没有旁挂的动态库，强行收集只会把无关 DLL 带进包、徒增体积与 EDR 误报面。

pyz = PYZ(a.pure)

# ------------------------------------------------------ 无界面 CLI / MCP 控制台入口 (B1) --
# 与 GUI 共享同一 onedir 目录与原生 fast_blf_core，独立 console=True 可执行体，
# 便于在未安装 Python 的 Windows / macOS 环境直接调用 `fast-blf-cli --help` 或 `fast-blf-cli mcp`。
cli_a = Analysis(
    [str(ROOT / "cli" / "entrypoint.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "fast_blf_core",
        "cli",
        "cli.main",
        "cli.mcp_server",
        "cli.schema",
        "cli.session_core",
        "cli.cmd_inspect",
        "cli.cmd_stats",
        "cli.cmd_events",
        "cli.cmd_slice",
        "cli.cmd_export",
        "cli.v2_schema",
        "cli.v2_context",
        "cli.v2_session",
        "cli.v2_expr_parse",
        "cli.v2_inspect",
        "cli.v2_filter",
        "cli.v2_derive",
        "cli.v2_variables",
        "cli.v2_aggregate",
        "cli.v2_detect",
        "cli.v2_render",
        "cli.v2_export",
        "cli.v2_pipeline",
        "cli.v2_service",
        "cli.toolbox_mapping",
        "cli.toolbox_service",
        "gui.report_html",
        "gui.signal_search",
        "gui.computed_expr",
        "gui.presets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6",
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "IPython",
        "pytest",
    ],
    noarchive=False,
)
cli_a.binaries = [entry for entry in cli_a.binaries if not _is_excluded_qt_entry(entry)]
cli_a.datas = [entry for entry in cli_a.datas if not _is_excluded_qt_entry(entry)]
cli_pyz = PYZ(cli_a.pure)


# ------------------------------------------------------------------ 图标与版本 --
# Windows exe 用 icon.ico，macOS .app 用 icon.icns（均由 scripts/make_icons.py 随仓库提交）。
import re as _re

def _read_workspace_version(root: Path) -> str:
    cargo = root / "Cargo.toml"
    if cargo.is_file():
        m = _re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    return "2.0.5"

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

cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="fast-blf-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # 控制台 CLI & stdio MCP 入口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_EXE_ICON,
)


# -------------------------------------------------------------------- 目录集 --
# 只生成目录（COLLECT），不生成单文件；这正是 SPEC.md 要求的绿色 onedir 形态。
coll = COLLECT(
    exe,
    cli_exe,
    a.binaries,
    cli_a.binaries,
    a.zipfiles,
    cli_a.zipfiles,
    a.datas,
    cli_a.datas,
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
            "CFBundleDocumentTypes": [
                {
                    "CFBundleTypeName": "Fast BLF Converter Project",
                    "CFBundleTypeExtensions": ["fbc"],
                    "CFBundleTypeRole": "Editor",
                    "CFBundleTypeIconFile": "icon.icns",
                }
            ],
        },
    )


# --------------------------------------------------------- 开源合规声明随包落位 --
# 除 _internal/（及 macOS .app/Contents/Resources/）内已通过 datas 打包外，
# 同步复制 LICENSE、THIRD_PARTY_NOTICES.md、LICENSES/ 到发行目录顶层：
# * onedir 目录（dist/FastBLFConverter/，与可执行文件同级，Windows zip 直接可见）
# * macOS 下同步放到 dist/ 根（与 FastBLFConverter.app 同级，便于验收与 DMG 分发）
def _copy_compliance_notices(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        src_file = ROOT / filename
        if src_file.is_file():
            shutil.copy2(src_file, target_dir / filename)
    src_licenses = ROOT / "LICENSES"
    if src_licenses.is_dir():
        shutil.copytree(src_licenses, target_dir / "LICENSES", dirs_exist_ok=True)
    # 同步放置技能说明、Schema 与最小接入文档，免解压/免安装 Python 即可供 AI Agent 查阅
    src_skills = ROOT / "skills"
    if src_skills.is_dir():
        shutil.copytree(src_skills, target_dir / "skills", dirs_exist_ok=True)
    src_schemas = ROOT / "docs" / "schemas"
    if src_schemas.is_dir():
        shutil.copytree(src_schemas, target_dir / "docs" / "schemas", dirs_exist_ok=True)
    src_guide = ROOT / "docs" / "AI_MCP_GUIDE.md"
    if src_guide.is_file():
        (target_dir / "docs").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_guide, target_dir / "docs" / "AI_MCP_GUIDE.md")


_DIST_ROOT = Path(DISTPATH).resolve()  # noqa: F821 - PyInstaller 注入的全局变量
_copy_compliance_notices(_DIST_ROOT / "FastBLFConverter")
if sys.platform == "darwin":
    _copy_compliance_notices(_DIST_ROOT)
