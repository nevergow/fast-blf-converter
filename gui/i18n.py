#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast BLF Converter 双语国际化模块（简体中文 / English，按系统语言自动切换）。

设计目标：
* 默认 `language = "auto"`：启动时读取客户端系统语言（`QLocale.system()` + `locale` 回退），
  简体/繁体中文环境自动显示中文，其他所有语言环境自动显示地道工程英文；
* 支持在设置抽屉中实时切换「跟随系统 / 简体中文 / English」并即时刷新全界面，无需重启；
* 支持通过环境变量 `FBC_LANG=en|zh|auto` 覆盖（便于自动化测试与英文截图生成）；
* 中文模式下零改写原样透传，100% 保持既有测试与中文排版契约。
"""

from __future__ import annotations

import locale
import os
import re
from typing import Iterable

from PySide6.QtCore import QEvent, QLocale, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMenu,
    QSpinBox,
    QTabBar,
    QTreeView,
    QTreeWidget,
    QWidget,
)

LANGUAGE_AUTO = "auto"
LANGUAGE_ZH = "zh"
LANGUAGE_EN = "en"
VALID_PREFS = (LANGUAGE_AUTO, LANGUAGE_ZH, LANGUAGE_EN)

_LANG_PREF: str = LANGUAGE_AUTO
_RESOLVED_LANG: str | None = None
_APP_FILTER: _I18nEventFilter | None = None

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def has_cjk(text: str | None) -> bool:
    return bool(text and _CJK_RE.search(str(text)))


def detect_system_language() -> str:
    """检测系统语言：中文环境返回 ``'zh'``，其余全部返回 ``'en'``。"""
    env_override = str(os.environ.get("FBC_LANG") or "").strip().lower()
    if env_override in (LANGUAGE_ZH, "zh_cn", "zh-cn", "zh_tw", "zh-tw"):
        return LANGUAGE_ZH
    if env_override in (LANGUAGE_EN, "en_us", "en-us", "en_gb", "en-gb"):
        return LANGUAGE_EN

    candidates: list[str] = []
    try:
        sys_loc = QLocale.system()
        for lang_tag in (sys_loc.uiLanguages() or []):
            if lang_tag:
                candidates.append(str(lang_tag).lower())
        name = sys_loc.name()
        if name:
            candidates.append(str(name).lower())
    except Exception:  # noqa: BLE001
        pass

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = str(os.environ.get(env_key) or "").strip().lower()
        if val and val not in ("c", "posix"):
            candidates.append(val)
    try:
        loc_lang, _enc = locale.getlocale()
        if loc_lang:
            candidates.append(str(loc_lang).lower())
    except Exception:  # noqa: BLE001
        pass

    if not candidates:
        return LANGUAGE_EN
    first = candidates[0]
    if first.startswith("zh") or "chinese" in first:
        return LANGUAGE_ZH
    return LANGUAGE_EN


def get_language_pref() -> str:
    return _LANG_PREF


def current_language() -> str:
    global _RESOLVED_LANG
    env_override = str(os.environ.get("FBC_LANG") or "").strip().lower()
    if env_override in (LANGUAGE_ZH, "zh_cn", "zh-cn"):
        return LANGUAGE_ZH
    if env_override in (LANGUAGE_EN, "en_us", "en-us"):
        return LANGUAGE_EN
    if _LANG_PREF in (LANGUAGE_ZH, LANGUAGE_EN):
        return _LANG_PREF
    if _RESOLVED_LANG is None:
        _RESOLVED_LANG = detect_system_language()
    return _RESOLVED_LANG


def is_english() -> bool:
    return current_language() == LANGUAGE_EN


def set_language_pref(pref: str) -> str:
    """设置语言偏好（``auto`` / ``zh`` / ``en``）并返回最终生效语言。"""
    global _LANG_PREF, _RESOLVED_LANG
    norm = str(pref or LANGUAGE_AUTO).strip().lower()
    if norm not in VALID_PREFS:
        norm = LANGUAGE_AUTO
    _LANG_PREF = norm
    _RESOLVED_LANG = detect_system_language() if norm == LANGUAGE_AUTO else norm
    return current_language()


# ---------------------------------------------------------------------------
# 精准词典：覆盖顶栏 / 左侧数据舱 / 波形画布与浮层 / 批量导出 / 设置 / 对话框
# ---------------------------------------------------------------------------
ZH_TO_EN: dict[str, str] = {
    # 顶栏与模式切换
    "数据源": "Sources",
    "配置 ▾": "Presets ▾",
    "波形": "Waveform",
    "预览": "Waveform",
    "批量导出": "Batch Export",
    "转换": "Export",
    "开始预览": "Load Plot",
    "刷新预览": "Refresh",
    "导出 ▾": "Export ▾",
    "正在加载…": "Loading…",
    "加载中…": "Loading…",
    "设置": "Settings",
    "全局设置": "Settings",
    "切换浅色 / 深色主题": "Toggle Light / Dark Theme",
    "保存 / 加载 / 导入 / 导出 / 删除配置预设": "Save, load, import, export, or delete presets",
    "切换左侧数据与信号抽屉": "Toggle data & signal sidebar",
    "工作区模式切换": "Switch workspace mode",
    "时间轴联动：切换视图时同步时间窗口": "Link time axis across view tabs",
    "新建视图（Ctrl+T）": "New View Tab (Ctrl+T)",
    "关闭此视图": "Close view tab",
    "重命名标签页…": "Rename Tab…",
    "复制标签页": "Duplicate Tab",
    "关闭标签页": "Close Tab",
    "关闭其他标签页": "Close Other Tabs",
    "重命名视图标签页": "Rename View Tab",
    "输入新的标签页名称：": "Enter new tab name:",

    # 左侧 BLF / DBC 抽屉
    "BLF 文件": "Log Files",
    "DBC 信号": "DBC Signals",
    "+ 添加": "+ Add",
    "+ 添加文件": "+ Add Files",
    "+ 添加 DBC": "+ Add DBC",
    "+ 添加或拖入 .blf / .dat 文件": "+ Add or drop .blf / .dat files",
    "搜索报文 / 信号 / CAN ID (Ctrl+K)...": "Search messages, signals, CAN ID (Ctrl+K)…",
    "搜索报文 / 信号 / CAN ID (Ctrl+K)…": "Search messages, signals, CAN ID (Ctrl+K)…",
    "搜索 DBC、报文、信号或 CAN ID (Ctrl+F)...": "Search DBC, messages, signals, CAN ID (Ctrl+F)…",
    "搜索 DBC、报文、信号或 CAN ID (Ctrl+F)…": "Search DBC, messages, signals, CAN ID (Ctrl+F)…",
    "全部": "All",
    "有数据": "Active",
    "已选": "Selected",
    "固定或取消固定侧栏": "Pin or unpin sidebar",
    "已固定侧栏（点击取消固定）": "Sidebar pinned (click to unpin)",
    "未固定侧栏（点击固定）": "Sidebar unpinned (click to pin)",
    "排序方式": "Sort Order",
    "按录制时间升序": "Recording Time (Oldest First)",
    "按录制时间降序": "Recording Time (Newest First)",
    "按文件名升序": "File Name (A → Z)",
    "按文件名降序": "File Name (Z → A)",
    "按添加顺序": "Added Order",
    "移除选中文件": "Remove Selected",
    "清空全部文件": "Clear All Files",
    "勾选所有可见信号": "Check All Visible",
    "取消全部勾选": "Uncheck All",
    "展开全部": "Expand All",
    "折叠全部": "Collapse All",
    "重新扫描": "Rescan Files",
    "仅显示有数据": "Active Only",
    "仅显示当前日志中有实际帧数据的信号": "Show only signals with actual frames in the current log",
    "仅显示已勾选的信号": "Show only checked signals",
    "常用信号": "Frequent",
    "选择多个 .blf 文件加入队列（Ctrl+O），或直接拖入窗口": "Add .blf / .dat files (Ctrl+O) or drop into window",
    "开始解析 BLF 文件（手动触发，可与 DBC 并行）": "Scan log files",
    "排序、移除选中或清空 BLF 文件": "Sort, remove, or clear log files",
    "为通道绑定 DBC 文件": "Bind DBC file to channel",
    "解析当前已绑定的 DBC 文件": "Parse bound DBC files",
    "点击折叠或展开「BLF 文件」栏": "Collapse or expand Log Files section",
    "点击折叠或展开「DBC 信号」栏": "Collapse or expand DBC Signals section",

    # 波形工作区 & 悬浮仪表条
    "车道": "Lanes",
    "同单位": "By Unit",
    "叠加": "Overlay",
    "单轴": "Single Y",
    "X-Y": "X-Y",
    "适配": "Fit",
    "全量复位 (R)": "Fit All (R)",
    "适配时间轴 (X)": "Fit Time Axis (X)",
    "适配 Y 轴量程": "Fit Y Range",
    "适配当前窗口 Y 轴": "Fit Y Range to Window",
    "撤销缩放 (Ctrl+Z)": "Undo Zoom (Ctrl+Z)",
    "重做缩放 (Ctrl+Y)": "Redo Zoom (Ctrl+Y)",
    "撤销视图缩放（Ctrl+Z）": "Undo View Zoom (Ctrl+Z)",
    "重做视图缩放（Ctrl+Y）": "Redo View Zoom (Ctrl+Y)",
    "全量复位（R / F）": "Fit All (R / F)",
    "游尺": "Cursor",
    "双游标": "A/B",
    "实时读数": "Live readouts",
    "当前值": "Current",
    "当前": "Current",
    "信号": "Signal",
    "单位": "Unit",
    "设为 A": "Set A",
    "设为 B": "Set B",
    "移动光标查看各信号数值": "Move the pointer to read signal values",
    "将最近一次定位的时间设为游标": "Place a cursor at the last sampled time",
    "修改曲线颜色": "Change curve color",
    "选择曲线颜色": "Choose curve color",
    "曲线样式": "Curve style",
    "视图与参考线": "View & Ref Lines",
    "视图与坐标轴": "View & Axes",
    "置顶": "Pin",
    "窗口置顶显示": "Keep window on top",
    "关闭": "Close",
    "设置 Y 轴范围": "Set Y-Axis Range",
    "设置 Y 轴范围…": "Set Y-Axis Range…",
    "恢复自动范围": "Restore Auto Range",
    "恢复自动": "Restore Auto",
    "最小值": "Min",
    "最大值": "Max",
    "请输入有效的数字": "Please enter valid numbers",
    "最小值必须严格小于最大值": "Min must be strictly less than Max",
    "保存为默认配置": "Save as Default",
    "将当前导出格式、时间口径、重采样和输出目录规则保存为默认配置，下次打开自动恢复": "Save current export format, time format, resampling, and output directory rule as default for future launches",
    "输出目录规则": "Output Directory Rule",
    "每次询问": "Ask every time",
    "与源文件同目录": "Same folder as source",
    "固定目录": "Fixed folder",
    "选择或输入固定输出目录…": "Choose or enter fixed output folder…",
    "浏览…": "Browse…",
    "选择固定输出目录": "Choose Fixed Output Folder",
    "已保存为默认导出配置": "Saved as default export configuration",
    "复制截图": "Copy Screenshot",
    "已复制到剪贴板": "Copied to clipboard",
    "恢复等高": "Reset Equal Heights",
    "将所有泳道一键恢复为等高排布": "Reset all lanes to equal height",
    "同步主视图": "Synced with Main",
    "解除联动": "Detached",
    "已与主视图同步时间范围、缩放和游标；点击解除联动": "Synced with main view (time range, zoom, cursors); click to detach",
    "已解除联动，可独立缩放与测量；点击重新同步主视图": "Detached for independent zoom/measurement; click to re-sync",
    "复位": "Reset",
    "全屏": "Fullscreen",
    "退出全屏": "Exit Fullscreen",
    "参考线": "Ref Lines",
    "视图": "View",
    "+ 信号": "+ Signals",
    "ƒ 公式": "ƒ Formula",
    "计算信号": "Computed",
    "已过滤": "Filtered",
    "开启单游尺 C": "Enable Cursor C",
    "关闭单游尺 C": "Disable Cursor C",
    "开启 A/B 游标测量": "Enable A/B Cursors",
    "关闭 A/B 游标": "Disable A/B Cursors",
    "单游尺 C（拖动竖线或双击画布定位，Esc 清除）": "Single Cursor C (drag line or Esc to clear)",
    "A/B 双游标测量（直接拖动竖线，Esc 清除）": "A/B Dual Cursors (drag lines or Esc to clear)",
    "水平参考线管理": "Manage horizontal reference lines",
    "坐标轴、概览、配色方案与参考线": "Axes, minimap, palettes, and reference lines",
    "最大化曲线画布：一键收起 / 还原两侧栏（快捷键 M）": "Maximize plot canvas (M)",
    "打开信号库（Ctrl+K）": "Open signal drawer (Ctrl+K)",
    "新建计算信号": "New computed signal",
    "查看并恢复已隐藏信号": "Show or restore hidden signals",
    "清除游标 (Esc)": "Clear cursors (Esc)",
    "保存波形截图 (PNG)": "Save Plot Image (PNG)",
    "保存波形截图 (PNG)…": "Save Plot Image (PNG)…",
    "导出当前时间窗口 (CSV)": "Export Current Window (CSV)",
    "导出当前时间窗口 (CSV)…": "Export Current Window (CSV)…",
    "导出离线交互报告 (HTML)": "Export Offline HTML Report",
    "展开坐标轴与视图设置": "Open Axis & View Settings",
    "添加平行参考线…": "Add Reference Line…",
    "刷新": "Refresh",
    "修改颜色": "Change Color",
    "在左侧添加 BLF 与 DBC，勾选或拖入需要查看的信号后点击「开始预览」":
        "Add log & DBC files on the left, select signals, then click Load Plot",
    "请先在左侧「BLF 文件」栏添加 .blf 日志文件":
        "Add .blf or .dat log files in the left Sources drawer",
    "支持直接将 .blf 文件或文件夹拖入窗口，再为对应通道绑定 DBC":
        "Drop .blf / .dat files or folders directly into the window, then attach a DBC file",
    "为避免全选信号自动导入导致卡顿，预览数据需手动点击开始加载":
        "Select the signals you want to inspect and click Load Plot to render waveforms",
    "暂无可见信号 · 请在右侧「图例 · 已选信号」栏勾选或拖入信号":
        "No visible signals — select signals from the Sources drawer",
    "正在加载预览数据，请稍候…": "Loading waveform data…",
    "可随时点击上方 × 按钮中止加载": "Click × above at any time to cancel",
    "仅缩放时间轴": "Zoom X Only",

    # X-Y 轴选择条
    "X 轴": "X Axis",
    "Y 轴": "Y Axis",
    "暂无信号": "No signals",
    "请再添加 1 个信号": "Select at least 1 more signal",
    "互换 X 轴与 Y 轴信号": "Swap X and Y signals",
    "+ 叠加 Y ▾": "+ Overlay Y ▾",
    "无其他可叠加信号": "No additional signals available",
    "仅保留主 Y 信号": "Keep Primary Y Only",
    "散点": "Scatter",
    "轨迹连线": "Line",
    "ZOH 保持": "ZOH Hold",
    "线性插值": "Linear",
    "绘制": "Plot",
    "绘制 ●": "Plot ●",
    "绘制 X-Y 图": "Plot X-Y",
    "重新绘制 X-Y 图 ●": "Replot X-Y ●",

    # 坐标轴与视图面板 / 曲线样式浮层
    "坐标轴与视图": "Axes & View",
    "图例 · 已选信号": "Legend · Selected",
    "时间轴格式": "Time Axis",
    "配色方案": "Color Palette",
    "显示均值包络": "Show Mean Curve",
    "显示概览缩略条": "Show Minimap",
    "显示单位": "Show Units",
    "横轴模式": "Horizontal Axis",
    "时间 (T-Y)": "Time (T-Y)",
    "自定义信号 (X-Y)": "Signal (X-Y)",
    "平行参考线": "Reference Lines",
    "+ 添加": "+ Add",
    "添加参考线": "Add Ref Line",
    "暂无参考线": "No reference lines",
    "曲线样式": "Curve Style",
    "目标信号": "Target Signal",
    "线型": "Plot Style",
    "折线": "Line",
    "阶梯": "Step",
    "散点图": "Scatter",
    "笔型": "Stroke",
    "实线": "Solid",
    "虚线": "Dash",
    "点划线": "Dash-Dot",
    "点线": "Dot",
    "线宽": "Line Width",
    "Y 轴范围": "Y-Axis Range",
    "自动": "Auto",
    "应用": "Apply",
    "异常值过滤": "Outlier Filter",
    "关闭": "Off",
    "物理限幅": "Min / Max Clamp",
    "尖峰抑制 (MAD)": "Spike Filter (MAD)",
    "重置": "Reset",

    # 批量导出页面
    "文件队列": "File Queue",
    "文件名": "File Name",
    "大小": "Size",
    "状态": "Status",
    "混合状态": "Mixed states",
    "拖入 .blf / .dat 日志文件至此": "Drop .blf / .dat log files here",
    "或点击右上角「+ 添加文件」": "or click \"+ Add Files\" in the top right",
    "通道 / DBC / 信号": "Channel / DBC / Signal",
    "ID · 周期": "ID · Cycle",
    "帧数": "Frames",
    "导出配置": "Export Configuration",
    "格式": "Format",
    "CSV\n通用文本": "CSV\nPlain Text",
    "Parquet\n列式压缩": "Parquet\nColumnar",
    "Excel\n多工作表": "Excel\nMulti-Sheet",
    "时间口径": "Timestamp Format",
    "相对时间（秒）": "Relative Time (s)",
    "相对时间（毫秒）": "Relative Time (ms)",
    "绝对时间": "Absolute Wall Clock",
    "绝对时间（日期 时间）": "Absolute Wall Clock",
    "绝对时间（墙钟）": "Absolute Wall Clock",
    "Unix 时间戳": "Unix Epoch (s)",
    "Unix 时间戳（秒）": "Unix Epoch (s)",
    "时间范围": "Time Range",
    "按时间范围截取": "Slice by time range",
    "起始 (s)": "Start (s)",
    "结束 (s)": "End (s)",
    "末尾": "End",
    "取波形视窗": "From Plot View",
    "取 A/B 游标": "From A/B Cursors",
    "将导出完整时间段": "Full recording will be exported",
    "请输入起止相对秒数，或一键取自波形视图": "Enter relative seconds, or grab from Waveform view",
    "结束时间须大于起始时间（或设为 0 表示到末尾）": "End time must exceed start time (or 0 for end of log)",
    "仅导出指定相对时间段内的数据（相对日志起点，单位秒）": "Export only data within the specified relative time window (seconds from log start)",
    "自动填入当前波形画布可见时间窗口": "Fill from current visible plot viewport",
    "自动填入波形画布 A/B 双游标之间的时间段": "Fill from A/B cursor interval in Waveform view",
    "时序策略": "Timeline Strategy",
    "按报文周期拆分": "Split by message cycle",
    "每个报文导出独立时序子表，保留完整采样率": "Export one table/sheet per message at native sample rate",
    "重采样频率": "Resample Rate",
    "保持原始时序": "Native timestamps",
    "保持原始时序（不重采样）": "Native timestamps (no resample)",
    "合并为单张宽表时建议选择重采样频率，否则会因周期不同产生空值":
        "Tip: choose a resample rate for wide tables to avoid sparse empty cells.",
    "填充方式": "Fill Policy",
    "阶梯保持": "Zero-order hold",
    "阶梯保持（上一帧）": "Zero-order hold (previous frame)",
    "不填充": "No fill",
    "不填充（留空）": "No fill (leave blank)",
    "最大保持时长": "Max Hold Gap",
    "不限": "Unlimited",
    "预估": "Summary",
    "开始转换": "Start Export",
    "中止当前任务": "Cancel current task",
    "扫描文件队列": "Scan file queue",
    "新建自定义通道": "Add custom channel",
    "批量添加文件": "Add Files",
    "批量添加文件夹": "Add Folder",

    # 全局设置抽屉
    "外观": "Appearance",
    "浅色": "Light",
    "深色": "Dark",
    "语言": "Language",
    "跟随系统": "System",
    "减少动效（禁用过渡动画）": "Reduce motion (disable animations)",
    "立即关闭工作区切换、主题扩散与抽屉滑动动画": "Disable workspace transitions and drawer animations",
    "工作区与智能建议": "Workspace & Suggestions",
    "启动时自动恢复上次工作区": "Restore last workspace on startup",
    "显示高频信号建议气泡": "Frequent signal suggestions",
    "清空记录": "Clear",
    "缓存与性能": "Cache & Performance",
    "帧缓存上限 (MiB)": "Frame Cache Limit (MiB)",
    "帧缓存目录": "Frame Cache Directory",
    "留空 = 系统临时目录": "Empty = system temp directory",
    "选择…": "Browse…",
    "清理缓存": "Clear Cache",
    "应用缓存设置": "Apply Cache Settings",
    "关于与更新": "About & Updates",
    "关于与版本更新": "About & Updates",
    "检查更新": "Check for Updates",
    "启动时静默检查更新（每天最多 1 次）": "Auto-check updates on startup (1/day)",
    "诊断与帮助": "Diagnostics & Help",
    "诊断与配置": "Diagnostics & Config",
    "打开日志目录": "Logs Folder",
    "打开配置目录": "Presets Folder",
    "复制诊断信息": "Copy Diagnostics",
    "快捷键": "Shortcuts",
    "快捷键速查": "Shortcuts",
    "快捷键速查 (?)": "Shortcuts (?)",
    "GitHub 项目主页 ↗": "GitHub Repo ↗",
    "已固定右侧栏（点击取消固定）": "Settings panel pinned (click to unpin)",
    "固定右侧栏（固定后点击外部不自动关闭）": "Pin settings panel (stay open on outside click)",
    "未固定侧栏（点击固定；取消固定后点击画布自动收起）": "Unpinned (click canvas to auto-hide; click to pin)",
    "固定侧栏": "Pin sidebar",

    # 配置预设菜单
    "保存当前配置…": "Save Current Preset…",
    "从文件导入配置…": "Import Preset from File…",
    "导出配置到文件…": "Export Preset to File…",
    "管理 / 删除配置…": "Manage / Delete Presets…",
    "打开配置目录": "Presets Folder",
    "暂无已保存的配置": "No saved presets yet",

    # 时间轴切片 & 解码与衍生指标导出
    "相对时间": "Relative",
    "绝对时间": "Absolute",
    "起始绝对时间": "Start Absolute Time",
    "结束绝对时间": "End Absolute Time",
    "解码与衍生指标": "Decoding & Derived Metrics",
    "附加枚举状态文本列 (_text)": "Append enum text column (_text)",
    "导出公式计算信号 (ƒ)": "Export computed signals (ƒ)",
    "ƒ 编辑公式": "ƒ Formulas",
    "导出公式列表": "Export formulas",
    "编辑": "Edit",
    "+ 新建": "+ New",
    "暂无导出公式 · 点击「ƒ 编辑公式」新建": "No export formulas · click “ƒ Formulas” to create one",
    "将随导出写入": "Included in export",
    "未导出（全局开关已关闭）": "Not exported (global switch off)",
    "未包含在导出中": "Not included in export",
    "公式无效，导出时跳过": "Invalid formula, skipped on export",
    "编辑列表中选中的公式（保留原 key 与绑定的输入信号）": "Edit the selected formula (keeps its original key and input bindings)",
    "新建计算信号公式": "Create a computed signal formula",
    "单击选中公式，双击或点击「编辑」打开真实公式编辑器": "Click to select a formula; double-click or click Edit to open the formula editor",
    "全局设置栏已固定（可继续操作主界面）": "Settings panel pinned",
    "全局设置栏已取消固定（点击外部自动关闭）": "Settings panel unpinned",
    "左侧栏已取消固定：点击曲线区域将自动收起": "Sidebar unpinned: click canvas to auto-hide",
    "左侧栏已固定": "Sidebar pinned",
    "可拖拽上方时间轴、输入起止时间，或一键取自波形视图": "Drag the timeline, enter bounds, or pick from the plot view",
    "结束绝对时间须晚于起始绝对时间": "End absolute time must be after start time",
    "添加并扫描日志文件后即可拖拽时间轴": "Add and scan log files to drag the timeline",

    # 常见提示 / 对话框
    "内核未就绪": "Core Engine Unavailable",
    "缺少输入或信号": "Missing Input or Signals",
    "时间范围无效": "Invalid Time Range",
    "选择输出目录": "Choose Output Directory",
    "确定": "OK",
    "取消": "Cancel",
    "保存": "Save",
    "删除": "Delete",
    "清空": "Clear",
}


# 动态格式化模板（按顺序匹配，仅在英文模式执行）
_PATTERN_RULES: tuple[tuple[re.Pattern[str], object], ...] = (
    (re.compile(r"^通道\s*Ch(\d+)(.*)$"), lambda m: f"Channel Ch{m.group(1)}{_tr_fragment(m.group(2))}"),
    (re.compile(r"^视图\s*(\d+)$"), lambda m: f"View {m.group(1)}"),
    (re.compile(r"^已选\s*·\s*(\d+)$"), lambda m: f"Selected · {m.group(1)}"),
    (re.compile(r"^(\d+)\s*个文件$"), lambda m: f"{m.group(1)} file" if m.group(1) == "1" else f"{m.group(1)} files"),
    (re.compile(r"^全选\s*[（(](\d+)/(\d+)[）)]$"), lambda m: f"Select All ({m.group(1)}/{m.group(2)})"),
    (re.compile(r"^已占\s*(.+?)[（(](\d+)\s*个缓存目录[）)]$"),
     lambda m: f"Used {m.group(1)} ({m.group(2)} cache dirs)"),
    (re.compile(r"^内核：(.+)$"), lambda m: f"Core: {m.group(1)}"),
    (re.compile(r"^运行环境：(.+)$"), lambda m: f"Platform: {m.group(1)}"),
    (re.compile(r"^配置目录：(.+)$"), lambda m: f"Config Dir: {m.group(1)}"),
    (re.compile(r"^日志目录：(.+)$"), lambda m: f"Log Dir: {m.group(1)}"),
    (re.compile(r"^参考线\s*(\d+)$"), lambda m: f"Ref Lines {m.group(1)}"),
    (re.compile(r"^叠加\s*\+(\d+)\s*▾$"), lambda m: f"Overlay +{m.group(1)} ▾"),
    (re.compile(r"^滤-(\d+)$"), lambda m: f"Filt-{m.group(1)}"),
    (re.compile(r"^恢复全部隐藏信号\s*\((\d+)\)$"), lambda m: f"Restore All Hidden ({m.group(1)})"),
    (re.compile(r"^开始预览（(\d+)\s*个信号）$"), lambda m: f"Load Plot ({m.group(1)} signals)"),
    (re.compile(r"^已就绪：(\d+)\s*个 BLF\s*·\s*已选\s*(\d+)\s*个信号$"),
     lambda m: f"Ready: {m.group(1)} log(s) · {m.group(2)} signals selected"),
    (re.compile(r"^已添加\s*(\d+)\s*个 BLF，请选择需要查看的信号$"),
     lambda m: f"{m.group(1)} log(s) loaded — select signals to plot"),
    (re.compile(r"^截取区间：([\d.]+)\s*s\s*→\s*([\d.]+)\s*s（时长\s*([\d.]+)\s*s）$"),
     lambda m: f"Slice: {m.group(1)} s → {m.group(2)} s (Δ {m.group(3)} s)"),
    (re.compile(r"^从\s*([\d.]+)\s*s\s*导出至日志末尾$"),
     lambda m: f"Export from {m.group(1)} s to end of log"),
    (re.compile(r"^截取\s*([^\s]+)\s*–\s*([^\s]+)\s*\(Δ\s*([^)]+)\)$"),
     lambda m: f"Slice {m.group(1)} – {tr(m.group(2))} (Δ {m.group(3)})"),
    (re.compile(r"^截取\s*([^\s]+)\s*–\s*([^\s]+)$"),
     lambda m: f"Slice {m.group(1)} – {tr(m.group(2))}"),
    (re.compile(r"^(\d+)\s*个 BLF 文件\s*·\s*已选\s*(\d+)\s*个信号$"),
     lambda m: f"{m.group(1)} log file(s) · {m.group(2)} signal(s)"),
    (re.compile(r"^(\d+)\s*个文件\s*·\s*(\d+)\s*个信号$"),
     lambda m: f"{m.group(1)} file(s) · {m.group(2)} signal(s)"),
    (re.compile(r"^([A-Z]+)\s*·\s*按报文拆表$"),
     lambda m: f"{m.group(1)} · Split by message"),
    (re.compile(r"^([A-Z]+)\s*·\s*单张宽表$"),
     lambda m: f"{m.group(1)} · Single wide table"),
    (re.compile(r"^(\d+)\s*个缓存目录$"),
     lambda m: f"{m.group(1)} cache dir(s)"),
    (re.compile(r"^(.+)（(\d+)\s*个缓存目录）$"),
     lambda m: f"{m.group(1)} ({m.group(2)} cache dirs)"),
    (re.compile(r"^当前版本\s*v?([\d.]+)$"),
     lambda m: f"Version {m.group(1)}"),
    (re.compile(r"^(.+)（双击改名 · 拖动排序 · 右键复制/关闭）$"),
     lambda m: f"{tr(m.group(1))} (Double-click to rename · Drag to reorder · Right-click for menu)"),
    (re.compile(r"^ƒ 公式 (\d+) 个 · 随导出$"),
     lambda m: f"ƒ Formulas: {m.group(1)} · included"),
    (re.compile(r"^ƒ 公式 (\d+) 个 · 全局导出关闭$"),
     lambda m: f"ƒ Formulas: {m.group(1)} · export off"),
)


def _tr_fragment(frag: str) -> str:
    if not frag:
        return ""
    out = frag
    for zh, en in (
        ("（未绑定 DBC）", " (No DBC)"),
        ("（已规范化）", " (Normalized)"),
        ("条报文", " msgs"),
        ("个信号", " signals"),
        ("帧", " frames"),
    ):
        out = out.replace(zh, en)
    return out


def tr(text: str) -> str:
    """将界面文案按当前语言翻译；中文模式下原样返回，英文模式走词典 + 模板翻译。"""
    s = str(text or "")
    if not s or not is_english():
        return s
    direct = ZH_TO_EN.get(s)
    if direct is not None:
        return direct
    if "\n" in s:
        lines = s.split("\n")
        translated = [tr(line) for line in lines]
        joined = "\n".join(translated)
        if joined != s:
            return joined
    for pattern, repl in _PATTERN_RULES:
        m = pattern.match(s)
        if m is not None:
            return repl(m) if callable(repl) else pattern.sub(str(repl), s)
    return s


# ---------------------------------------------------------------------------
# Qt 控件树实时双语刷新（支持中文 ↔ 英文无重启热切换）
# ---------------------------------------------------------------------------
def _source_text(obj: QObject, prop: str, current: str) -> str:
    """记住控件原始中文源文案，防止中→英→中切换丢失原文。"""
    saved = obj.property(prop)
    if isinstance(saved, str) and saved:
        # 若程序逻辑更新了新的中文动态文案（例如预估摘要、计数更新），同步更新源文本缓存
        if current and has_cjk(current) and current != saved:
            obj.setProperty(prop, current)
            return current
        return saved
    if current:
        obj.setProperty(prop, current)
    return current


def _translate_actions(actions: Iterable) -> None:
    for act in actions:
        if act is None or act.isSeparator():
            continue
        src = _source_text(act, "_i18n_text", act.text())
        if src:
            target = tr(src)
            if act.text() != target:
                act.setText(target)
        tip = _source_text(act, "_i18n_tip", act.toolTip())
        if tip and tip != act.text():
            t_tip = tr(tip)
            if act.toolTip() != t_tip:
                act.setToolTip(t_tip)
        sub = act.menu()
        if sub is not None:
            _translate_actions(sub.actions())


def translate_widget(widget: QWidget | None) -> None:
    """翻译单个 Qt 控件（文本、tooltip、placeholder、下拉项、特殊值文本等）。"""
    if widget is None:
        return
    # 跳过显式标记跳过翻译的控件（如语言名本身 "简体中文" / "English"）
    if widget.property("i18nSkip"):
        return

    # 1) ToolTip
    tip = _source_text(widget, "_i18n_tip", widget.toolTip())
    if tip:
        t_tip = tr(tip)
        if widget.toolTip() != t_tip:
            widget.setToolTip(t_tip)

    # 2) 自定义组件特殊处理
    cls_name = widget.__class__.__name__
    if cls_name == "ModeSwitch" and hasattr(widget, "_items"):
        src_items = widget.property("_i18n_mode_items")
        if not isinstance(src_items, list):
            src_items = list(widget._items)  # noqa: SLF001
            widget.setProperty("_i18n_mode_items", src_items)
        widget._items = [(k, tr(lbl)) for k, lbl in src_items]  # noqa: SLF001
        widget.updateGeometry()
        widget.update()
        return

    if cls_name == "ProgressButton" and hasattr(widget, "_idle_text"):
        src_lbl = _source_text(widget, "_i18n_text", str(widget._idle_text or widget.text() or ""))  # noqa: SLF001
        if src_lbl:
            target = tr(src_lbl)
            widget._idle_text = target  # noqa: SLF001
            if getattr(widget, "_state", "idle") == "idle":
                widget._display_text = target  # noqa: SLF001
                widget.setText(target)
            widget.update()
        return

    # 3) 标准 Qt 控件
    if isinstance(widget, (QAbstractButton, QLabel)):
        src = _source_text(widget, "_i18n_text", widget.text())
        if src:
            target = tr(src)
            if widget.text() != target:
                widget.setText(target)
        if hasattr(widget, "menu") and widget.menu() is not None:
            _translate_actions(widget.menu().actions())
    elif isinstance(widget, QGroupBox):
        src = _source_text(widget, "_i18n_title", widget.title())
        if src:
            target = tr(src)
            if widget.title() != target:
                widget.setTitle(target)
    elif isinstance(widget, QLineEdit):
        src_ph = _source_text(widget, "_i18n_ph", widget.placeholderText())
        if src_ph:
            target = tr(src_ph)
            if widget.placeholderText() != target:
                widget.setPlaceholderText(target)
    elif isinstance(widget, QComboBox):
        src_items = widget.property("_i18n_items")
        cur_items = [widget.itemText(i) for i in range(widget.count())]
        if not isinstance(src_items, list) or len(src_items) != len(cur_items):
            src_items = list(cur_items)
            widget.setProperty("_i18n_items", src_items)
        else:
            for i, txt in enumerate(cur_items):
                if has_cjk(txt):
                    src_items[i] = txt
            widget.setProperty("_i18n_items", src_items)
        for i, src in enumerate(src_items):
            target = tr(src)
            if widget.itemText(i) != target:
                widget.setItemText(i, target)
    elif isinstance(widget, (QDoubleSpinBox, QSpinBox)):
        src_sp = _source_text(widget, "_i18n_special", widget.specialValueText())
        if src_sp:
            target = tr(src_sp)
            if widget.specialValueText() != target:
                widget.setSpecialValueText(target)
    elif isinstance(widget, QTabBar):
        for i in range(widget.count()):
            txt = widget.tabText(i)
            # 仅对系统默认「视图 N」/「View N」标签页自动中英互译，绝不覆盖用户自定义名称
            m_zh = re.match(r"^视图\s*(\d+)$", txt)
            m_en = re.match(r"^View\s*(\d+)$", txt)
            if m_zh and is_english():
                widget.setTabText(i, f"View {m_zh.group(1)}")
            elif m_en and not is_english():
                widget.setTabText(i, f"视图 {m_en.group(1)}")
            tt = widget.tabToolTip(i)
            tkey = f"_i18n_tabtip_{i}"
            tsrc = _source_text(widget, tkey, tt)
            if tsrc:
                ttarget = tr(tsrc)
                if tt != ttarget:
                    widget.setTabToolTip(i, ttarget)
    elif isinstance(widget, QTreeWidget):
        hdr = widget.headerItem()
        if hdr is not None:
            for col in range(widget.columnCount()):
                txt = hdr.text(col)
                key = f"_i18n_hdr_{col}"
                src = _source_text(widget, key, txt)
                if src:
                    target = tr(src)
                    if txt != target:
                        hdr.setText(col, target)
    elif isinstance(widget, QTreeView):
        model = widget.model()
        src_model = model.sourceModel() if hasattr(model, "sourceModel") else model
        if src_model is not None and hasattr(src_model, "rowCount") and hasattr(src_model, "item"):
            for r in range(src_model.rowCount()):
                item = src_model.item(r, 0)
                if item is None:
                    continue
                cur_txt = item.text()
                src_txt = item.data(Qt.ItemDataRole.UserRole + 91)
                if not isinstance(src_txt, str) or (has_cjk(cur_txt) and cur_txt != src_txt):
                    src_txt = cur_txt
                    item.setData(src_txt, Qt.ItemDataRole.UserRole + 91)
                target = tr(src_txt)
                if cur_txt != target:
                    item.setText(target)
    elif isinstance(widget, QMenu):
        _translate_actions(widget.actions())

    if isinstance(widget, QDialog):
        src_wt = _source_text(widget, "_i18n_wtitle", widget.windowTitle())
        if src_wt:
            target = tr(src_wt)
            if widget.windowTitle() != target:
                widget.setWindowTitle(target)


def set_text(widget: QWidget | None, zh_text: str) -> None:
    """更新控件源中文文案并按当前语言同步显示，防止热切换后回退到旧缓存文本。"""
    if widget is None:
        return
    widget.setProperty("_i18n_text", zh_text)
    if hasattr(widget, "setText"):
        widget.setText(tr(zh_text))


def translate_widget_tree(root: QWidget | None) -> None:
    """递归翻译整个窗口或子树，并刷新所有关联菜单。"""
    if root is None:
        return
    translate_widget(root)
    for child in root.findChildren(QWidget):
        translate_widget(child)
    for menu in root.findChildren(QMenu):
        _translate_actions(menu.actions())


class _I18nEventFilter(QObject):
    """拦截弹出的菜单与对话框 Show 事件，确保动态创建的弹窗在英文模式下也自动翻译。"""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if is_english() and event.type() == QEvent.Type.Show:
            if isinstance(watched, QMenu):
                _translate_actions(watched.actions())
            elif isinstance(watched, QDialog):
                translate_widget_tree(watched)
        return False


def install_on_app(app: QApplication | None) -> None:
    global _APP_FILTER
    if app is None:
        return
    if _APP_FILTER is None:
        _APP_FILTER = _I18nEventFilter(app)
        app.installEventFilter(_APP_FILTER)


__all__ = [
    "LANGUAGE_AUTO",
    "LANGUAGE_EN",
    "LANGUAGE_ZH",
    "VALID_PREFS",
    "current_language",
    "detect_system_language",
    "get_language_pref",
    "has_cjk",
    "install_on_app",
    "is_english",
    "set_language_pref",
    "tr",
    "translate_widget",
    "translate_widget_tree",
]
