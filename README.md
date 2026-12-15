<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2.png">
    <img alt="Fast BLF Converter" src="docs/assets/banner-v2.png">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Core-Rust%20%2B%20PyO3-orange.svg" alt="Rust + PyO3">
  <img src="https://img.shields.io/badge/UI-PySide6%20Light%20%2F%20Dark-2563EB.svg" alt="PySide6">
  <img src="https://img.shields.io/badge/Platform-Windows%20Portable%20%7C%20macOS-16A34A.svg" alt="Platform">
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><strong>下载 Windows 绿色版</strong></a>
  ·
  <a href="使用说明.txt">详细使用说明</a>
  ·
  <a href="#3-步快速上手">3 步上手</a>
  ·
  <a href="#常见问题-faq">常见问题</a>
  ·
  <a href="#开发与维护">开发与构建</a>
</p>

---

**Fast BLF Converter** 是面向整车道路试验、台架标定与 CAN/CAN FD 总线分析工程师打造的高性能 **Vector `.blf` 示波器级波形分析、批量解码转换与离线报告工作台**。

应用采用**「预览 / 转换」双模式一体化工作台**设计：默认进入纯净示波器**预览模式**（左选信号、右全幅看波形，右侧按需滑出游标读数与图表样式栏），点击左上角拨片一键通过共享信号表 **Magic Move** 过渡至**转换模式**，批量拼接数百 MB 至数 GB `.blf` 分片并导出为 **CSV / Parquet / Excel** 或**单文件离线 HTML 报告**。Windows 绿色版**免安装、无需管理员权限、不写注册表、完全离线运行**，解压即可在企业内网与测试台架电脑上使用。

## 界面预览

> 截图均为 PySide6 实机界面，自动随 GitHub 浅色 / 深色主题切换；软件内点击右上角主题按钮可触发圆形擦除动效一键切换。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-plot-light.png">
    <img src="docs/assets/screenshot-plot-light.png" alt="Fast BLF Converter 示波器预览模式" width="100%">
  </picture>
  <br>
  <sub><b>预览模式（默认）</b>：左上角「预览 / 转换」迷你拨片 · 左侧信号树支持勾选与眼睛分离 · 画布内浮动信号标签与顶部缩略概览条 · 右侧按需滑出 A/B 游标读数与图表样式栏</sub>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-main-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-main-light.png">
    <img src="docs/assets/screenshot-main-light.png" alt="Fast BLF Converter 批量转换模式" width="100%">
  </picture>
  <br>
  <sub><b>转换模式</b>：左侧纯 BLF 分片队列 · 中间宽幅多通道 DBC 信号表（对齐显示 ID · 周期与帧数）· 右侧 Excel 式按需转换参数抽屉与原地进度主按钮</sub>
</p>

## 为什么选择 Fast BLF Converter

| 工程现场痛点 | Fast BLF Converter 的解法 |
|---|---|
| 看图与批量导出互相挤占空间、窗口来回切 | **预览 / 转换双模式单窗一体化**：默认全幅波形直通底边，左上角拨片一键切换批量转换，共享信号表平滑形变过渡 |
| 几百 MB 的 BLF 分片解析动辄等待数分钟 | Rust + Rayon 多核流式解码：单文件 33 MB/s，8 分片并行达 **162–183 MB/s（约 5× 提速）** |
| 不同周期报文合在一张表，满屏空值或插值失真 | 默认**按报文周期拆分为独立子表**（Excel 一报文一 Sheet）；宽表重采样支持**阶梯保持（不造值）**、**线性插值**、**不填充**与**最大保持时长**防掉线失真 |
| 只想放大看一段异常波形，却要整份重解 | **磁盘帧缓存 + min/max 包络金字塔**：一次解码、按需累积；缓存命中毫秒级秒开预览，缩放平移 **p95 3.8 ms**，绝不丢尖峰 |
| 现场缺少示波器级交互工具 | 内置 **A/B 双游标全信号读数表（`Δt`、`1/Δt`、`Δy`）**、顶部缩略概览条、画布内浮动信号胶囊、Excel 式图表样式抽屉、视图撤销/重做与一键导出 **PNG / 窗口 CSV / HTML 报告** |
| 真实项目 DBC 各种编码与高级语法导致报错 | 自动识别 **UTF-8 BOM / GB18030 / Windows-1252**，支持 **CAN FD 64B、IEEE 754 浮点、标准复用信号**，单通道坏 DBC 隔离不拖垮整批 |
| 报告发给同事后没装软件、断网打不开 | 一键导出**单文件离线 HTML 报告**（内嵌 ECharts 与数据，零外链），内置统计表搜索/排序与多图联动光标 |
| 公司电脑无管理员权限、杀软拦截安装包 | `--onedir` 纯绿色便携包，不加 UPX 壳、不做自解压、不写注册表，解压至任意目录即用 |

> 以上性能数据来自 187 MB / 408 万帧真实互操作样本实测，详见文末「[验证与性能实测](#验证与性能实测)」。

## 3 步快速上手

1. **下载解压**
   获取 `FastBLFConverter-portable.zip`，解压到任意普通目录（例如 `D:\Tools\FastBLFConverter`），双击 `FastBLFConverter.exe` 启动，无需安装。
2. **拖入 BLF 并绑定 DBC**
   - 直接将一个或多个 `.blf` 文件（或整个日志文件夹）拖入窗口，分片会按时间顺序自动拼接；
   - 在信号树的通道节点上右键选择 **添加 DBC…**（或直接把 `.dbc` 拖到通道节点上），按 CANalyzer 习惯为每个通道绑定对应 DBC，软件自动触发解析（也可随时按 `F5` 重新扫描）。
3. **直接看波形或切换转换批量导出**
   - **看图分析（预览模式）**：勾选信号即刻绘制波形；点信号右侧**眼睛图标**可在不取消导出勾选的前提下临时隐藏/显示曲线；画布工具条支持一键展开右侧 **A/B 游标读数**、**图表样式** 或直接点击 **导出 ▾** 保存 PNG 截图、当前窗口 CSV 与离线 HTML 报告；
   - **批量转换（转换模式）**：点击左上角 **`预览 | 转换`** 拨片（或 `Ctrl+Tab`）切换至转换模式，在局部栏点击 **参数** 展开右侧转换参数抽屉选择格式（CSV / Parquet / Excel）、时间口径与拆分/重采样策略，点击 **开始转换**（`Ctrl+Enter`），按钮原地变为进度条。

### 常用快捷键

| 范围 | 快捷键 | 功能 |
|---|---|---|
| 全局 | `Ctrl+Tab` / `Alt+1` / `Alt+2` | 切换 **预览模式** / **转换模式**（多标签页预览模式下 `Ctrl+Tab` / `Ctrl+Shift+Tab` 切换标签页） |
| 全局 | `F1` / `Ctrl+/` | 打开 **快捷键与操作速查面板** |
| 全局 | `Ctrl+O` | 添加 BLF 文件（亦支持直接拖入 `.blf/.asc/.dat/.dbc/.json` 配置预设） |
| 全局 | `F5` | 重新扫描信号（刷新 BLF + 通道信号树） |
| 全局 | `Ctrl+F` | 聚焦信号搜索框 |
| 预览模式 | `Ctrl+T` / `Ctrl+W` | 新建 / 关闭当前信号标签页（双击标签重命名，拖拽调序） |
| 预览模式 | `Ctrl+B` | 折叠 / 展开左侧信号栏 |
| 预览模式 | `M` | **一键最大化 / 还原曲线画布**（同时收起 / 恢复两侧栏，保留 A/B 游标线） |
| 预览模式 | `R` / `F` | 适配全量视图（Fit All） |
| 预览模式 | `←` / `→` | 左右平移时间窗口 |
| 预览模式 | `+` (`=`) / `-` | 放大 / 缩小时间轴 |
| 预览模式 | `Ctrl+Z` / `Ctrl+Shift+Z` (`Ctrl+Y`) | 撤销 / 重做视图缩放与平移 |
| 预览模式 | `Esc` | 退出框选或清除 A/B 测量游标 |
| 转换模式 | `Ctrl+Enter` | 开始批量转换 |

## 核心功能一览

### 1. 双模式一体化工作台与克制动效
- **严格两层功能层级**：顶层全局栏（44 px）跨模式静止不变，仅保留应用标识、左上角 **`预览 | 转换`** 迷你拨片、会话/预设切换与右侧全局设置/主题按钮；画图操作全部收归画布局部栏，转换操作全部收归转换局部栏，全界面**零底栏、无调试噪音**。
- **共享信号表 Magic Move 过渡**：预览与转换模式共享同一份信号树模型与勾选状态；切换模式时信号表从左栏平滑滑动展宽至转换工作区（或反向收拢），支持在设置中开启**减少动效**。
- **勾选与眼睛分离（方案 A）**：复选框统一维护待导出信号集合；预览模式下每路已选信号独立提供**眼睛开关**，可隐藏干扰曲线或双击独显，绝不影响导出勾选。
- **Excel 式按需右侧抽屉**：游标读数、图表样式、转换参数与全局设置均采用右侧平滑滑出抽屉，按需展开、用完即关，不阻断波形观察；转换主按钮点击后**原地变为进度条**，删除文件支持可撤销 Toast 提示。

### 2. 示波器级曲线预览（帧缓存加速 · 多标签页 · 计算信号）
- **浏览器式多标签页视图（共享会话 + 按页懒加载）**：同一套 BLF 与 DBC 下支持新建、重命名、复制、拖拽重排多个标签页，各自独立维护信号选择、缩放视窗、Y 轴范围、平行参考线与单位覆盖，支持一键开启 **时间轴联动**；跨页切换复用底层 Rust `PlotSession` 零重解析。
- **Rust 端原生计算信号引擎**：在「已选信号」栏右键选择 **`新建计算信号 (ƒ)…`** 创建派生信号（如 `A - B`、电功率、微分、积分、滑动平均、一阶低通等 **11 个工程预设**与自定义公式），默认采用兼容 CANalyzer `on signal` 语义的并集 + ZOH 对齐（亦支持按触发信号与固定频重采样），无缝参与缩放、统计、X-Y 散点图与异常值过滤。
- **21 套专业配色与多信号视觉区分**：内置 Tableau 10/20、Matplotlib、D3、Nature/Science/Lancet/NEJM/JCO 学术期刊、ggplot2、Seaborn、ColorBrewer、Okabe-Ito/IBM 色盲友好及 Glasbey 32/64 共 21 套配色方案；超出色板容量后自动结合黄金角色相与实线/虚线/点划线区分，轻松驾驭 60+ 信号同屏分析。
- **自定义显示单位与小数位**：右键已选信号可按需覆写显示单位与固定小数位（0–6 位），仅改显示不改原始数值，同步作用于 Y 轴刻度、同单位合并分组、游标读数、参考线标注与 CSV 导出。
- **高频信号建议气泡**：自动记录常用信号（30 天衰减排序，支持换 DBC 同名降级匹配）并在信号树上方以气泡形式一键勾选，可在右键或全局设置中随时关闭。
- **画布内浮动信号胶囊与规整刻度**：信号名与单位以半透明胶囊浮于车道左上角，大幅扩展横向波形视野；Y 轴采用规整 nice ticks 刻度，车道模式支持**吸顶时间轴**与**视口虚拟滚动**（96 车道渲染仅约 **2.4 ms**）。
- **四视图模式与缩略概览条**：支持 `车道（每信号一行，默认）` / `同单位合并` / `多 Y 轴叠加`（同单位共轴，超过 4 条自动归一化）/ `单 Y 轴` 零重查瞬间切换；缩放后自动显示顶部 **Minimap 缩略概览条**，支持拖动视口框与边缘手柄快速漫游。
- **右侧 A/B 游标读数、平行参考线与图表样式抽屉**：
  - 打开 **A/B 游标** 以清晰**实线 + 柔和区间底色**标注游标，并在右侧滑出全信号表格读数（实时显示 `Δt`、`1/Δt`、`Δy`）；
  - 平行参考线支持清晰「编辑 / 删除」操作与删除一键撤销；已选信号移出同样支持 Toast 一键撤销；
  - 画布栏支持 **一键最大化 / 还原**（快捷键 `M`），瞬间收起左右两侧栏并保留 A/B 游标线，让波形占满窗口全宽；
  - 支持单轴滚轮缩放、右键框选放大、视图历史撤销/重做，以及画布栏一键轻导出 **高清 PNG / 当前窗口 CSV / 离线 HTML 报告**。

### 3. 高性能解码与批量转换
- **批量拼接与多通道路由**：转换模式左侧专注纯 BLF 分片队列（DBC 仅挂在信号树通道节点，零重复），支持 1–64 个 CAN 通道独立绑定、替换、移除与打开目录。
- **完备的协议解码**：支持经典 CAN 与 **CAN FD（最高 64 字节）**、标准帧/扩展帧、Intel/Motorola 跨字节位序、有符号补码、**IEEE 754 32/64 位浮点信号（`SIG_VALTYPE_`）** 与 **标准复用信号（`M` / `mN`）**。
- **渐进披露导出策略**：
  - **CSV / Parquet / Excel** 三格式导出；Excel 默认按报文分 Sheet，单表超过 **1,000,000 行**自动降级为 CSV 并清晰提示原因（避开 Excel 1,048,576 行硬上限）。
  - **4 种时间列口径**：相对秒（默认）、相对毫秒、**绝对时间**（按 BLF 文件头录制墙钟原样输出，与 CANalyzer 对齐）、Unix 时间戳。
  - **按需展开宽表重采样**：勾选拆表时自动隐藏无关项；切换宽表后按需披露采样率、填充策略（阶梯保持 / 线性插值 / 不填充）与最大保持时长，底层采用两遍流式重采样 + 内存预算护栏，大跨度高频导出不再 OOM 闪退。

### 4. 离线自包含 HTML 报告、完整配置预设与软件内更新
- **单文件离线 HTML 报告**：内嵌 Apache ECharts 5.5.1 与降采样数据，**零 CDN、零外链请求**，包含文件清单、DBC 摘要、**全量真值统计表（即时筛选与排序）**、**多图联动十字准线**与打印排版优化。
- **完整配置预设与启动自动恢复工作区**：
  - 保存配置时一并持久化「通道 DBC 映射 + 已选信号与顺序 + 导出策略 + 配色/线宽/平行参考线/共轴组/异常值过滤/自定义单位与小数位/多标签页/计算信号」，即使未打开过波形预览也不遗漏；
  - 加载 / 导出 / 删除配置采用可搜索的摘要选择器，也支持将外部 `.json` 配置直接拖入窗口应用；
  - 关闭窗口自动保存当前工作区快照（`configs/last_workspace.v1`），下次启动自动恢复（可在全局设置中关闭）。
- **版本信息、在线检查更新与排障工具**：右上角 **⚙** 滑出全局设置抽屉，支持双主题切换、减少动效、缓存上限/目录管理、高频信号建议开关、启动恢复开关、**关于与在线检查更新**（GitHub Releases 自动校验 SHA-256，Windows 绿色版更新自动保留 `configs/` 目录并重启，macOS 下载校验后自动打开 `.dmg`）、**一键复制诊断信息**以及 **快捷键速查（`?` / `F1`）**。

## 下载与安全合规

- **正式版本下载**：[GitHub Releases Latest](https://github.com/nevergow/fast-blf-converter/releases/latest) → `FastBLFConverter-portable.zip`（约 72 MB，解压后约 207 MB）。每个 Release 均附带由构建机现算的文件大小与 `SHA-256` 校验值。
- **企业环境友好**：纯普通用户权限运行；不写注册表；不向 `C:\Program Files` 或 `%TEMP%` 静默释放可执行文件；打包时**不使用 UPX 加壳**、**不使用 PyInstaller `--onefile` 自解压**，显著降低企业 EDR / 杀毒软件误报概率。

## 常见问题 (FAQ)

<details>
<summary><b>导出来的表格里有很多空单元格怎么办？</b></summary>

不同报文的发送周期不同（例如 10 ms 与 100 ms），直接合进一张宽表就会在非采样时刻留空。推荐勾选 **按报文周期拆分为独立时序子表**；若必须合并宽表，请设置合适的重采样频率并选择填充方式：
- **阶梯保持（默认）**：沿用最近一次真实采样值，绝不伪造中间值（适合状态位、档位、计数器）；
- **线性插值**：两点连线，适合连续物理量；
- **最大保持时长（ms）**：超过该时间无新帧则置空，防止传感器掉线被旧值掩盖。
</details>

<details>
<summary><b>导出时间与 CANalyzer 里看到的对不上？</b></summary>

在转换模式的右侧 **转换参数** 抽屉（或预览模式的 **图表样式** 抽屉）中将 **时间格式** 切换为 **绝对时间**，程序将严格按照 BLF 文件头记录的录制墙钟时间输出，与 CANalyzer 保持一致。
</details>

<details>
<summary><b>为什么某些 DBC 显示「已规范化」？会不会改坏信号？</b></summary>

真实车厂 DBC 常包含 UTF-8 BOM、GB18030 中文注释、Windows-1252 单位符号（如 `°C`、`µs`）或非标准属性注释。程序会自动执行保守规范化（且校验 `BO_`/`SG_` 定义数量绝不减少），悬停在 DBC 节点上可查看具体规范化明细。
</details>

<details>
<summary><b>遇到杀软拦截或运行报错如何排查？</b></summary>

如遇企业安全策略拦截，将解压后的整个 `FastBLFConverter` 文件夹加入白名单即可。如遇解析/转换异常，点击右上角 **⚙ 全局设置 → 打开日志目录** 获取 `gui.log`（Windows 位于 `%LOCALAPPDATA%\fast_blf_converter\logs\`），内含完整上下文与错误栈。
</details>

## 已知限制

1. **BLF 容器压缩算法**：当前支持最常见的无压缩与 zlib 压缩容器；若遇到 LZMA 等特殊压缩容器，会明确返回带文件名的 `BLF_PARSE` 错误，不会静默丢帧。
2. **Excel 单表行数上限**：Excel 单 Sheet 物理上限为 1,048,576 行；程序在超过 1,000,000 行时会自动改为导出 CSV 并弹出明确提示。
3. **Windows 可执行文件构建平台**：Windows `.exe` 必须在 Windows 环境（或 GitHub Actions `windows-latest`）中编译与打包，macOS 无法交叉产出原生 Windows 便携包。

---

# 开发与维护

> 以下内容面向二次开发、自动化测试与发版维护人员；日常使用者无需阅读。

## 系统架构

```text
gui/main.py · plot_view.py · ui_kit.py · check_delegate.py · report_html.py (PySide6 双模式浅/深双主题)
    │  QThread 异步调度 & Signal 节流回调（主线程零阻塞）
    ▼
fast_blf_core (Rust / PyO3 abi3 扩展)
    ├── decoder.rs + bit_slice.rs + dbc_norm.rs  ──► BLF 流式解析 · CAN FD/浮点/复用解码 · Rayon 多核并行
    ├── exporter.rs                              ──► 两遍流式重采样 · Polars 合并 · CSV / Parquet / Excel 导出
    └── frame_cache.rs + plot_session.rs + series.rs ──► 磁盘帧缓存 · min/max 包络金字塔 · 毫秒级视口查询
```

| 模块 | 职责 |
|---|---|
| `crates/fast_blf_core/src/bit_slice.rs` | Intel/Motorola 跨字节位提取、有符号补码与 IEEE 754 浮点解码 |
| `crates/fast_blf_core/src/dbc_norm.rs` | DBC 编码自动检测（UTF-8 BOM / GB18030 / Windows-1252）与保守语法规范化 |
| `crates/fast_blf_core/src/decoder.rs` | BLF 流式扫描/解码、64 通道 O(1) DBC 路由、复用信号与 CAN FD 支持、Rayon 并行分片 |
| `crates/fast_blf_core/src/exporter.rs` | 两遍流式宽表重采样、内存预算闸门、同名信号消歧、CSV/Parquet/Excel 导出与百万行防呆 |
| `crates/fast_blf_core/src/frame_cache.rs` | 一报文一文件随机读磁盘帧缓存、分块外部排序、LRU 租约防误删与并发锁保护 |
| `crates/fast_blf_core/src/plot_session.rs` | `PlotSession` 会话管理、后台异步预取、多分辨率 min/max 包络金字塔（256 MiB 预算） |
| `crates/fast_blf_core/src/series.rs` | 离线图表/HTML 报告全量分桶抽稀与真均值统计 |
| `crates/fast_blf_core/src/lib.rs` | PyO3 胶水层、GIL 释放、结构化错误码与进度回调 |
| `gui/main.py` | 双模式主工作台：两层工具条、共享信号表 Magic Move 过渡、纯 BLF 队列、按需右侧参数/全局设置抽屉、预设与异步调度 |
| `gui/plot_view.py` | 自绘 QPainter 嵌入式示波器工作区：画布内浮动胶囊、缩略概览条、三视图模式、全信号 A/B 游标读数与 Excel 式图表样式抽屉 |
| `gui/ui_kit.py` | 零外部依赖动效与交互组件：`ModeSwitch`、`ProgressButton`、`MagicMoveOverlay`、`ThemeWipeOverlay`、`SlideDrawer`、`ToastBanner` |
| `gui/check_delegate.py` | 自绘三态复选框与方案 A 信号树委托（预览模式色点 + 眼睛可见性切换、转换模式右对齐 `ID · 周期` 与帧数列） |
| `gui/report_html.py` | 零外链自包含 HTML 报告生成（内嵌 ECharts、统计表筛选/排序、联动十字准线与打印样式） |
| `gui/theme_tokens.py` / `icons.py` | 浅/深双主题 Design Tokens、动效时长令牌与纯矢量图标集 |

## 图标与 README 横幅管线

项目采用**参数化多尺寸矢量图标体系（方案 A）**：以「深炭圆角方形底板 + 脉冲折线箭头（波形 → 表格语义） + 三行数据横条」为统一视觉符号，由 [`scripts/make_icons.py`](scripts/make_icons.py) 一键生成全套多尺寸资产，解决小尺寸图标在任务栏/标题栏糊成一团的问题：

```bash
python3 scripts/make_icons.py --preview   # 生成全部图标 + README 横幅 + 多尺寸审阅图
```

| 生成产物 | 说明 |
|---|---|
| `gui/assets/icon.png` | 512×512 主应用图标 |
| `gui/assets/icons/icon_{16..256}.png` | 16 / 24 / 32 / 48 / 64 / 128 / 256 px 独立重绘分层图（小尺寸加粗主轮廓、大尺寸带柔和光晕），由 `gui/main.py::apply_app_icon` 按槽位装载 |
| `packaging/icon.ico` / `packaging/icon.icns` | Windows exe 多尺寸资源图标与 macOS 应用图标 |
| `docs/assets/banner-v2.png` / `banner-v2-dark.png` | README 顶部浅/深色自适应横幅（1760×440），通过 `<picture>` 按系统/GitHub 主题自动切换 |

## 规格与设计文档

- [`docs/SPEC.md`](docs/SPEC.md) —— 产品规格与企业合规硬约束
- [`docs/INTERFACE.md`](docs/INTERFACE.md) —— 冻结的 Python API、回调协议与错误码契约
- [`docs/DEPS.md`](docs/DEPS.md) —— 依赖实测事实（含 Motorola 位序对拍、时间口径基准、Polars API）

## 验证与性能实测

| 验证维度 | 实测结果 |
|---|---|
| Rust 单元 + 集成测试 (`cargo test -p fast_blf_core`) | **172 / 172 全绿**（72 单元 + 96 E2E/回归 + 4 宽表预算护栏；另 4 项重型基准默认 ignored） |
| 端到端验收 (`tests/acceptance.py`) | **56 / 56 通过**（覆盖三格式导出、Excel 行优先逐格回读、百万行降级、坏 DBC 隔离、4 种时间口径与宽表同名消歧） |
| 报告与 GUI 回归 (`pytest`) | **15 / 15 通过**（`tests/test_report_html.py` + `tests/test_gui_regressions.py`，含双模式切换、方案 A 眼睛分离、动效抽屉、画布最大化与游标重建回归） |
| GUI 离屏无人值守自检 | **10 项全过**：`--selftest` / `--selftest-deep` / `--selftest-config` / `--selftest-fill` / `--selftest-parse` / `--selftest-progress` / `--selftest-progress-monotonic` / `--selftest-plot` / `--selftest-plot-perf` / `--dump-check-states` |
| 预览渲染与车道虚拟滚动 | 单帧渲染 **3.53 ms**；**96 车道视口仅 2.38 ms**；切换时间口径 p95 **0.041 ms**；缓存二次打开 **7.7 ms** |
| 位序与协议正确性 | Intel/Motorola 与 `cantools` **1,440 组随机对拍 0 不一致**；CAN FD 64B / IEEE 754 浮点 / 复用信号均含专项单测 |
| 187 MB / 408 万帧吞吐（release） | 单文件 scan **32.7 MB/s**；8 分片并行 **162–183 MB/s（5.0–5.6×）**；帧缓存命中开预览 **68 ms**；缩放/平移 p95 **3.1 ms** |
| 大跨度宽表内存护栏（release） | 12,800 s / 2,612 万帧 / 189 信号 @50 Hz 峰值由 **1,588 MB 降至 863 MB**；坏时间戳文件 **0.14 s** 返回结构化错误 |

## 本地开发（macOS / Linux）

```bash
# 1. 安装 Rust 工具链（如未安装）
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal

# 2. 创建虚拟环境并安装 maturin（按本机 Python 路径调整）
python3 -m venv .venv
.venv/bin/pip install maturin PySide6 pytest openpyxl

# 3. 运行 Rust 测试（macOS 如复用 Anaconda Python 需设置 DYLD_FALLBACK_LIBRARY_PATH）
cargo test -p fast_blf_core

# 4. 编译并安装 PyO3 扩展
.venv/bin/maturin develop --release --features extension-module

# 5. 运行端到端验收 + pytest + GUI 离屏自检
cargo run -p fast_blf_core --example make_fixtures
.venv/bin/python tests/acceptance.py
.venv/bin/pytest tests/test_report_html.py tests/test_gui_regressions.py
QT_QPA_PLATFORM=offscreen .venv/bin/python gui/main.py --selftest
```

## 构建 Windows 绿色版

### 方式一：GitHub Actions 云端真机打包（推荐）

仓库内置 [`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml)，会在 `windows-latest` 上编译 Rust release 扩展、用 PyInstaller 生成 `--onedir` 绿色目录、执行冻结态真 `.exe` 自检，并打成标准 UTF-8 编码的 `FastBLFConverter-portable.zip`：

```bash
# 1) 手动触发一次构建（仅产出 Artifact，不发 Release）
gh workflow run build-windows.yml --ref main

# 2) 查看构建进度并下载产物
gh run list --workflow=build-windows.yml --limit 1
gh run download <run-id> -n FastBLFConverter-portable-windows -D ./ci-out
```

如需发布正式版本，更新 `Cargo.toml` 的 `[workspace.package].version` 与 `docs/releases/v<ver>.md` 后推送 tag 即可全自动创建 Release 并附带校验和：

```bash
git tag v<ver> && git push origin v<ver>
```

### 方式二：在 Windows 本机打包

在安装有 Rust、Python 3.10+ 的 Windows 机器上直接双击或运行：

```bat
build_windows_portable.bat
```

产物输出在 `dist\FastBLFConverter\` 与 `dist\FastBLFConverter-portable.zip`。

## 变更历史

<details open>
<summary><b>v0.10.2</b> —— BLF 按录制时间自动/手动排序、修复同单位首个图例胶囊选中、全核 `series_for_plot` 与写盘聚合优化</summary>

> 完整发布说明见 [`docs/releases/v0.10.2.md`](docs/releases/v0.10.2.md)。

- **BLF 文件自动与手动排序**：拖入多文件时 O(1) 读取文件头录制时间自动升序排列（并在 BLF 栏提供按录制时间 / 自然文件名 A→Z / Z→A / 文件大小排序菜单）；Rust 建缓存阶段同步强制按时间序读取，彻底解决多文件乱序拖入导致流式预览时间折返与多余全盘排序的问题。
- **修复同单位多信号子图首个图例胶囊无法选中**：`_hit_lane_key` 优先按精确胶囊矩形命中（覆盖 `unit_lanes` 与 `lanes` 共轴组），不再被同组高位曲线抢占焦点，悬停显示手型光标并联动高亮右侧图例。
- **全核解析与写盘补强**：将 `series_for_plot` 迁移至多核 `stream_blf_parallel`，Windows 放宽段写句柄上限至 512 并新增 16 MiB 写盘聚合；放宽大对象容器边界扫描至 16 MiB，并在 `gui.log` 记录 `[perf] fast_blf` 吞吐与压缩比诊断日志。

</details>

<details>
<summary><b>v0.10.1</b> —— BLF 多核读取提速 3–8×、按信号异常值剔除（手动调阈值）、预览进度条与 AB 游尺时间差优化</summary>

> 完整发布说明见 [`docs/releases/v0.10.1.md`](docs/releases/v0.10.1.md)。

- **BLF 多核读取与预览建缓存大幅提速**：修复 93.5% 跨边界容器单线程回退，引入三跳边界定位、线程局部 zlib 解压复用、3 阶段重叠流水线、工作线程段预打包与并行流式预览，并将批量转换迁移至多核引擎，压缩 BLF 扫描 / 预览建缓存 / 批量转换吞吐提升 **2.7× ~ 8.4×**。
- **按信号异常值剔除（可手动调阈值）**：Rust 内核新增 `set_signal_filter`，支持 **有效区间（上下限）**、**尖峰毛刺（5 点滑动中值 `Δy`，保留真实阶跃）**、**统计离群（`k × MAD` 滑条与精确输入）** 三种模式，在图例 `⚙` 曲线设置弹窗中按信号独立配置，波形 / Y 轴 / 游标 / X-Y / 导出全链路同步生效。
- **Bug 修复**：修复预览构建进度按钮固定宽度导致文字显示不全的问题；升级 AB 游尺 `Δt` 自动换算为分 / 小时 / 天（如 `+2h 15m 30.50s`、`+1天 2h 5.50s`）并同步至游标读数抽屉。

</details>

<details>
<summary><b>v0.10.0</b> —— 原生支持 ETAS INCA `.dat`（ASAM MDF 3.x）、启动绝对时间计算与 macOS Apple Silicon 双平台自动发布</summary>

> 完整发布说明见 [`docs/releases/v0.10.0.md`](docs/releases/v0.10.0.md)。

- **原生支持 ETAS INCA `.dat` / `.mdf`（ASAM MDF 3.x）**：新增纯 Rust 多核 MDF 3.x 解析引擎，无需 DBC 直接拖入即可预览波形与批量导出（CSV / Parquet / Excel / 离线 HTML）；支持全部数值位宽/字节序、排序与未排序块、Linear / Tabular / Rational 等物理换算公式与多片 `.dat` 按启动时间自动拼接；绝对时间优先按 MDF `HDBLOCK` 启动时间计算（缺省自动回退文件属性时间）。
- **macOS Apple Silicon 自动编译发布**：`FastBLFConverter.spec` 新增 macOS `.app` 捆绑包配置，GitHub Actions 打标签时并行构建 Windows 绿色版 `.zip` 与 macOS Apple Silicon `.dmg`，均通过冻结态自检后统一发布到 GitHub Release。

</details>

<details>
<summary><b>v0.9.1</b> —— 坐标轴与视图重构、参考平行线、X-Y 轴信号绘图、Common Axis 共轴分组、导出进度/绝对时间绑定与并行刷新</summary>

> 完整发布说明见 [`docs/releases/v0.9.1.md`](docs/releases/v0.9.1.md)。

- **右侧层级重构 & 交互修复**：将「坐标轴与视图」独立为图例栏下方的平级可折叠栏，信号行 `⚙` 改为轻量曲线样式弹窗；修复右栏折叠下坠留白、颜色首行裁切、小图标过小、单游尺双击定位，并在图例中展示曲线线型与可开关的 Y 值单位；修复清空/重导 BLF 重置 DBC 信号勾选的缺陷。
- **参考平行线 · X-Y 轴绘图 · Common Axis 共轴分组**：支持为任意曲线/窗口添加多条自定义样式的阈值平行线并随 PNG 截图导出；新增 CANalyzer 风格 **X-Y 轴信号绘图**（Rust `xy_series` 支持 ZOH / 线性插值对齐与 2D 网格抽稀）；新增图例多选右键 **共轴分组（Common Axis）**，与车道 / 同单位 / 叠加 / 单轴四模式无冲突协作。
- **并行刷新与导出增强**：Rayon 并行化视口计算、金字塔构建与分片排序，新增 `info_for_keys` 与字节级预取进度（图例显示「加载中…」）并实现增量刷新；PNG / CSV / HTML 预览导出接入统一进度弹窗，预览 CSV 时间列严格绑定 X 轴绝对/相对时间格式。

</details>

<details>
<summary><b>v0.9.0</b> —— CANalyzer 风格右侧图例与 Y 值列、同单位合并视图、纯拖拽单/双游尺、跨天绝对时间轴与 14 GB+ 流式预览</summary>

> 完整发布说明见 [`docs/releases/v0.9.0.md`](docs/releases/v0.9.0.md)。

- **右侧 CANalyzer 风格交互图例 & 极简左侧双栏**：左侧栏精简为 **BLF 文件 + DBC 信号** 两栏；已选信号移至画布右侧作为交互式图例，采用**正方形色块** + 紧凑信号名 + 右侧等宽 **Y 值列**，曲线样式与 Y 轴设置默认收起、点击行内 `⚙` 按需展开。
- **四种模式 · 纯拖拽游尺 · 跨天绝对时间轴**：新增第四种模式**「同单位合并（`unit_lanes`）」**（同单位曲线融合共享 Y 轴）；新增纯拖拽**单游尺 `C`** 并将 **A/B 双游标** 升级为纯拖拽（空白点击不跳位，拖动显示曲线交点与顶部 `X/Δt`）；绝对时间 X 轴新增左侧日期/跨天徽章、跨日高亮刻度、午夜虚线分割线与 `Nd HH:MM:SS.mmm` 跨天 `Δt`。
- **14 GB+ 多 BLF 三级流水线加速 & 边加载边提前显示**：SIMD `zlib-rs` + `FxHashMap` + 读盘/并行解压过滤/写缓存三级流水线（实测 187 MiB 扫描 **2,675 MiB/s**、冷建缓存 **2,240 MiB/s**、热缓存 **0.9 ms**）；建缓存期间 O(1) 内存流式推送 `preview_chunk`，大容量数据无需等待 100% 即可提前显示并实时生长曲线。

</details>

<details>
<summary><b>v0.8.0</b> —— 高速多核并行 BLF 引擎、手动 ▶/■ 并行解析、防 OOM、双向轴滚轮缩放与交互修复</summary>

> 完整发布说明见 [`docs/releases/v0.8.0.md`](docs/releases/v0.8.0.md)。

- **4 GB+ 大文件性能与防 OOM 重构**：新增零每帧堆分配、多核并行 `zlib-rs` 容器解压的 `fast_blf.rs`；帧缓存由两遍串行重构为单遍流式落盘（字节级平滑进度 + 毫秒级取消 + 128 句柄 LRU）；自适应金字塔桶宽将单信号内存封顶 ≤ 4.4 MiB，叠加 32 KiB 粗时间索引与批量 `read_at` 大幅加速首帧渲染。
- **手动 `▶ / ■` 并行解析 & 单 DBC 右键解析**：取消自动解析，BLF 与 DBC 顶部各配播放/红色停止图标按钮；新增独立 off-GIL `core.parse_dbc`，BLF 扫描与 DBC 解析真正并行互不阻塞，支持右键单独解析单个 DBC。
- **交互与布局全面修复**：修复三栏全折叠整体下移留白；支持 BLF 解析中直接删除及多选批量删除；修复拖入第二个 DBC 覆盖 Ch1 无法选通道的问题；补充 BLF 拖拽高亮反馈并消除入列短暂空白；修复曲线预览 Y 轴 / X 轴滚轮只能放大不能缩小的问题及 Minimap 首次空白、`Alt+滚轮` 滚动等细节。

</details>

<details>
<summary><b>v0.7.0</b> —— 缩放保线修复、三栏可折叠/可拖拽工作台、独立「已选信号」栏、显式开始预览与即时 DBC 解析</summary>

> 完整发布说明见 [`docs/releases/v0.7.0.md`](docs/releases/v0.7.0.md)。

- **缩放保线与样式抽屉修复**：Rust `PlotSession::compute_view` 窗内 0 帧返回左右边界锚点，前端 `PlotCanvas` 接入 Liang-Barsky 线段裁剪，彻底修复放大到两帧之间曲线消失的问题；修复「图表与曲线样式」抽屉色板撑宽导致的右侧裁切。
- **三栏可折叠 / 可拖拽侧栏**：预览侧栏支持横向拖拽与 **BLF 文件 / DBC 信号 / 已选信号** 三栏纵向拖拽与一键折叠（默认全展开并记住状态）；BLF 栏与 DBC 栏平级，均配有醒目添加、删除与长文件名自动省略。
- **拖拽悬停选通道 & 即时 DBC 解析**：拖入 `.dbc` 悬停信号树实时高亮选中目标通道、松手直绑；绑定 DBC 后无需等待 BLF 即自动解析并显示完整状态（`未解析 / 解析中… / ✓ 已解析 / ✗ 解析失败`）。
- **显式「开始预览」& 独立「已选信号」管理栏**：禁止自动导入 BLF（超 50 信号二次确认，支持加载中取消与 `Ctrl+Enter` 启动）；独立平铺管理所有已选信号，解除默认 3 信号上限，支持双击快选、拖入添加、栏内排序、双击独奏、以及画布 `Shift+滚轮` / 触控板横滑 / 中键平移 / 右键菜单。

</details>

<details>
<summary><b>v0.6.0</b> —— 预览/转换双模式工作台、共享信号表 Magic Move、Excel 式按需抽屉、实线 A/B 游标与一键最大化画布</summary>

> 完整发布说明见 [`docs/releases/v0.6.0.md`](docs/releases/v0.6.0.md)。

- **双模式架构与两层工具条**：重构为「预览模式（默认） / 转换模式」单窗一体化工作台；全局顶栏 44 px 跨模式静止不变，画图与转换动作各自收归局部栏，全界面零底栏、无调试噪音。
- **共享信号表 Magic Move & 方案 A 眼睛分离**：左上角迷你双态拨片切换模式时，信号表在左栏与宽表间 240 ms 平滑形变过渡；预览模式支持独立眼睛开关隐藏曲线而不影响导出勾选。
- **示波器视觉与交互升级**：画布内半透明浮动信号胶囊 + 68 px 规整 Y 轴刻度、28 px 顶部 Minimap 缩略概览条、**实线 A/B 游标与区间高亮**、全信号右侧游标读数表、Excel 式图表样式抽屉，以及 **`M` 一键最大化 / 还原画布**（同时收起/恢复两侧栏）。
- **转换体验与动效体系**：新增 `gui/ui_kit.py`（`ModeSwitch`、`ProgressButton`、`MagicMoveOverlay`、`ThemeWipeOverlay`、`SlideDrawer`、`ToastBanner`）；转换参数与全局设置改为右侧滑出抽屉，转换主按钮原地变为进度条，支持全局「减少动效」开关。

</details>

<details>
<summary><b>v0.5.0</b> —— 核心协议与性能深度升级、方案 A 多尺寸图标、双主题工作台、A/B 游标与低频曲线修复</summary>

> 完整发布说明见 [`docs/releases/v0.5.0.md`](docs/releases/v0.5.0.md)。

- **Rust 核心正确性与协议扩展**：
  - 新增 IEEE 754 32/64 位浮点信号（`SIG_VALTYPE_`）与标准复用信号（`M`/`mN`）解码；
  - 修复 Excel 导出行优先列序（`row_idx, col_idx`）并新增 openpyxl 逐格回读端到端验收；
  - 修复 `frame_cache` 空文件/截断文件边界与 `series` 桶边界统计问题；
  - 并行扫描/解码与通道预分配路径优化，清理全量编译器 warning。
- **方案 A 多尺寸参数化图标体系**：
  - 全新深炭圆角方形 + 脉冲箭头与数据横条设计，针对 16/24/32/48/64/128/256/512 px 分别调优线宽与光晕，彻底解决小尺寸模糊；同步重绘浅/深色 README 横幅。
- **GUI 主工作台与双主题**：
  - 新增浅色 / 深色双主题自由切换（`gui/theme_tokens.py`、`theme_light.qss`）与全套自绘矢量图标（`gui/icons.py`）；
  - 支持文件夹与 `.dbc` 直接拖放、单通道 DBC 替换/移除/打开所在目录、主窗体常用快捷键（`F5` / `Ctrl+F` / `Ctrl+Enter`）。
- **示波器预览与 HTML 报告升级**：
  - 车道模式新增**吸顶时间轴**与**视口虚拟滚动**（96 车道渲染仅 2.17 ms）；
  - 新增 **A/B 双游标测量（`Δt` / `1/Δt` / 逐信号 `Δy`）**、视图撤销/重做栈、PNG 截图导出与当前视口 CSV 导出；
  - HTML 报告新增统计表即时搜索/列排序、多图联动十字准线与打印排版优化。
- **工程与打包加固**：
  - PyInstaller 打包脚本改用 Python `zipfile` 写入标准 UTF-8 条目，修复中文文件名（`使用说明.txt`）跨平台解压乱码；
  - 窗口态开启 UTF-8 stdio 兜底、`disable_windowed_traceback=True` 与顶层异常日志记录，修复 Windows 冻结态自检问题。

</details>

<details>
<summary><b>v0.4.1</b> —— 修复 70% 静默闪退（两遍流式重采样 + 内存闸门）、预览交互重做、滚动日志落盘</summary>

> 完整说明见 [`docs/releases/v0.4.1.md`](docs/releases/v0.4.1.md)。

- 宽表重采样改为两遍流式（`CHUNK_ROWS=20000`）+ 2000 万点网格硬上限 + 分配前预算闸门，峰值内存由 1,588 MB 降至 863 MB，坏时间戳文件 0.14 s 返回可操作错误，CSV 输出与旧版逐字节一致。
- 启动即写滚动日志（10 MB × 5），记录 `faulthandler` 原生崩溃栈、未捕获异常、Rust panic hook 与宽表预检参数；新增「打开日志目录」入口。
- 预览窗支持单轴滚轮缩放、右键框选放大、`FIT X / FIT Y / FIT ALL` 与底部跟随读数条。

</details>

<details>
<summary><b>v0.4.0</b> —— 磁盘帧缓存 + PlotSession 会话、三种显示模式、单调加权进度条、预设 schema v2</summary>

- 引入一报文一文件磁盘帧缓存与多分辨率 min/max 包络金字塔（256 MiB 预算 + 外部排序 + 租约防误删），187 MB 样本缓存命中 68 ms 秒开预览、缩放平移 p95 3.1 ms。
- 预览窗支持车道 / 多 Y 轴 / 单 Y 轴三模式、信号自定义颜色与线型持久化、统一三态全选复选框。
- 转换进度合并为单调加权条（Phase 1: 0–70%，Phase 2: 70–100%），永不回退；配置预设完整保存 6 项导出策略与曲线样式。

</details>

<details>
<summary><b>v0.3.0</b> —— 真实解析进度、粘性通道节点、填充策略三选一 + 最大保持时长、画图预览与离线 HTML 报告</summary>

- 解析进度改为按文件完成度真实推进；通道节点粘性只增不减并支持手动添加 1–64 通道。
- 填充策略支持阶梯保持（默认，不造值）/ 线性插值 / 不填充 + 最大保持时长（ms）防掉线失真。
- 首次上线 QPainter 曲线预览、Rust 侧分桶抽稀接口 `series_for_plot` 与单文件离线 HTML 报告。

</details>

<details>
<summary><b>v0.2.0</b> —— 通道级 DBC 树、配置预设、时间口径 4 选 1、宽表同名消歧与 DBC 编码容错</summary>

- 通道级 DBC 树与单通道失败隔离；配置预设保存/加载；4 种时间列口径精确对齐 CANalyzer；宽表同名信号按报文前缀消歧；DBC 自动去除 BOM、判别 GB18030 / Windows-1252 编码并保守跳过元数据语句。

</details>

## 许可与第三方声明

本项目基于 **MIT License** 开源，详见 [`LICENSE`](LICENSE)。

随包分发的第三方资源：`gui/assets/echarts.min.js`（Apache ECharts 5.5.1，**Apache License 2.0**），文件头部许可声明完整保留，溯源与校验信息见 [`gui/assets/NOTICE.txt`](gui/assets/NOTICE.txt)。
