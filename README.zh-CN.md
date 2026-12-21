<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2.png">
    <img alt="Fast BLF Converter" src="docs/assets/banner-v2.png">
  </picture>
</p>

<p align="center">
  <a href="README.md"><strong>English</strong></a> · <strong>简体中文</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-1.0.2-1C1B19.svg" alt="Version 1.0.2">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-245B7A.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%20%E7%BB%BF%E8%89%B2%E7%89%88%20%7C%20macOS-2E6F56.svg" alt="Platform">
  <img src="https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-C24D2C.svg" alt="双语自适应">
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><strong>下载最新绿色版</strong></a>
  ·
  <a href="#适用场景">适用场景</a>
  ·
  <a href="#核心优势">为什么选择它</a>
  ·
  <a href="#3-步快速上手">3 步上手</a>
  ·
  <a href="#常见问题-faq">常见问题</a>
  ·
  <a href="#技术架构与本地开发">技术架构与开发</a>
</p>

---

**Fast BLF Converter** 是一款面向汽车道路试验、台架标定与总线诊断工程师打造的 **Vector `.blf`（CAN / CAN FD）与 INCA `.dat`（MDF 3.x）波形分析与批量导出工作台**。

它可以轻松应对数百 MB 至数 GB 的整车路试日志：流畅看波形、用双游标精确测时差与变化量、像 CANalyzer 一样只截取你关心的时间片段，并一键导出规整的 **CSV、Parquet、Excel 或离线交互式 HTML 报告**。软件**免安装、完全离线运行**，并会根据电脑系统语言**自动切换英文 / 简体中文**。

## 界面预览

> 均为 v1.0.0 实机界面截图，自动随 GitHub 浅色 / 深色主题切换。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-plot-light.png">
    <img src="docs/assets/screenshot-plot-light.png" alt="Fast BLF Converter 波形分析工作区" width="100%">
  </picture>
  <br>
  <sub><b>波形分析工作区</b>：全宽泳道内嵌仪表顶条（实时 min/max 与 A/B 游标读数）、清晰区分的多标签页视图、顶部/底部轻浮游标条与悬浮仪表控制条。</sub>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-main-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-main-light.png">
    <img src="docs/assets/screenshot-main-light.png" alt="Fast BLF Converter 批量导出工作区" width="100%">
  </picture>
  <br>
  <sub><b>批量导出工作区</b>：多文件自动拼接队列、多通道 DBC 信号选择器、右侧常驻导出配置栏，支持类 CANalyzer 时间范围截取（可一键填入波形视窗或 A/B 游标区间）及 CSV / Parquet / Excel 导出。</sub>
</p>

---

## 适用场景

当大型商业总线软件在分析电脑上缺少授权、启动沉重，而自己写脚本又扛不住几 GB 日志或容易出 Bug 时，Fast BLF Converter 正好覆盖以下高频工程场景：

### 1. 整车道路试验与耐久路试日志复盘
- 直接拖入一整个文件夹的多片 `.blf` 或 INCA `.dat` 分段录波，自动按录制时间无缝拼接为一条连续时间线。
- 面对数小时的 GB 级录波也能快速定位故障时刻，无需把整份数据硬塞进表格，只导出关键几十秒即可。

### 2. 动力总成、新能源三电（BMS）与热管理标定
- 在同一份数据上新建多个**独立视图标签页**（如「动力总成」「BMS 热管理」「效率 MAP」），按需开启**时间轴联动**，切换视角零等待。
- 现场直接新建**计算信号（`ƒ`）**（机械功率、电功率、差值、微分、积分、滑动平均、一阶低通等），或一键切入 **X-Y 关系图**观察外特性曲线与工况分布。

### 3. 偶发异常、尖峰与通信丢帧排查
- 无论把数小时波形缩得多小，完整保留真实峰谷包络，**绝不漏掉单个周期的瞬时尖峰或跳变**。
- 拉出 **A/B 双游标**直接在每条泳道顶条读出 `A / B / Δy` 及区间 `Δt`、`1/Δt`；配合一键 **独奏（`S`）**、**异常值过滤**与**水平参考线**快速完成合格性判定。

### 4. 数据分析与后处理流水线（Python / MATLAB / Excel）
- 彻底告别不同周期报文混在一张表里的满屏空值：默认**按报文周期拆分为独立子表**，也支持统一**固定频率重采样宽表**（支持阶梯保持、线性插值与最大保持时长防掉线失真）。
- 像 CANalyzer 一样支持**按时间范围截取导出**，既可手填起止秒数，也能一键从波形视窗或 A/B 游标回填，导出文件小巧精准、不易触发 Excel 行数上限。

### 5. 跨部门问题汇报与供应商协同排障
- 一键生成**单文件离线 HTML 波形报告**，包含交互式联动缩放图表与可搜索统计表——发给同事、领导或供应商，对方**无需装软件、断网也能用浏览器直接放大看细节**。
- 将整套通道 DBC 映射、已选信号、多标签页布局、计算公式、参考线与导出策略保存为 **JSON 配置预设**，团队成员拖入窗口即可一键复现相同分析环境。

---

## 核心优势

| 工程现场常见痛点 | Fast BLF Converter 的解决方式 |
|---|---|
| **大体积路试日志打开慢、拖动卡顿** | 多分片高速解码并支持缓存复用，二次打开秒级就绪，缩放平移始终跟手顺滑。 |
| **缩小时容易把瞬时故障尖峰抽没了** | 全尺度保留真实最大值/最小值包络，任何微秒级毛刺都能清晰看见。 |
| **几小时的录波只想导出其中 30 秒** | 内置**时间范围截取**，支持手动输入区间或一键从波形视窗 / A/B 游标填入。 |
| **不同周期报文合表满屏空单元格** | 默认按报文周期拆表；需要宽表时提供重采样、阶梯保持（不造假值）、线性插值与掉线超时置空保护。 |
| **看波形和导出数据得来回切工具** | **波形分析 / 批量导出**单窗一体化，共享文件队列、DBC 绑定与信号勾选状态。 |
| **真实项目 DBC 各种编码和语法报错** | 自动兼容 UTF-8、GB18030 中文注释与 Windows-1252 符号，支持 CAN FD 64B、浮点与复用信号，单通道坏 DBC 隔离不拖垮整体。 |
| **导出时间戳和 CANalyzer 对不上** | 支持**相对时间（秒 / 毫秒）**、**绝对时间（与 CANalyzer 墙钟对齐）**与 **Unix 时间戳**自由切换。 |
| **公司电脑没管理员权限、杀软拦安装包** | **纯绿色便携包、免安装、不写注册表、100% 离线运行**，解压到任意目录双击即用。 |
| **跨国团队或英文系统使用习惯** | 内置**简体中文 / English 双语界面**，按电脑系统语言自动选择，也可在设置中随时热切换。 |

---

## 3 步快速上手

1. **下载解压即用**
   - 从 [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest) 下载 `FastBLFConverter-portable.zip`，解压至任意目录，双击 `FastBLFConverter.exe` 启动，无需安装。
2. **拖入日志并绑定 DBC**
   - 直接将一个或多个 `.blf` / `.dat` 文件（或整个日志目录）拖入窗口，分片自动按时间拼接。
   - 打开左上角 **数据源** 抽屉，为对应 CAN 通道添加 `.dbc` 文件（或直接把 `.dbc` 拖到通道行上）。
3. **看波形或批量截取导出**
   - **波形模式**：勾选想看的信号，点击 **开始预览**；可在底部悬浮条切换 **车道 / 同单位 / 叠加 / 单轴 / X-Y**，开启 **游尺 / 双游标 / 参考线**，或点击右上角 **导出 ▾** 保存 PNG 截图、当前窗口 CSV 与离线 HTML 报告。
   - **批量导出模式**：点击右上角切换至 **批量导出**，在右侧配置栏选定 **CSV / Parquet / Excel**，按需勾选 **按时间范围截取**（或点击 **取波形视窗 / 取 A/B 游标**），点击 **开始转换** 即可。

### 常用快捷键

| 范围 | 快捷键 | 功能 |
|---|---|---|
| 全局 | `Ctrl+O` | 添加日志文件（亦支持直接拖入 `.blf` / `.dat` / `.dbc` / `.json` 配置） |
| 全局 | `Ctrl+K` / `Ctrl+F` | 聚焦信号搜索框 |
| 全局 | `F5` | 重新扫描文件与通道 |
| 全局 | `Alt+1` / `Alt+2` | 切换 **波形** / **批量导出** |
| 全局 | `F1` / `Ctrl+/` | 打开快捷键速查 |
| 波形模式 | `Ctrl+T` / `Ctrl+W` | 新建 / 关闭当前视图标签页（双击改名、拖拽排序） |
| 波形模式 | `Ctrl+B` | 展开 / 收起左侧数据源抽屉 |
| 波形模式 | `M` | 最大化 / 还原波形画布 |
| 波形模式 | `R` / `F` | 适配全量视图 |
| 波形模式 | `←` / `→` / `+` / `-` | 平移 / 缩放时间轴 |
| 波形模式 | `Ctrl+Z` / `Ctrl+Y` | 撤销 / 重做视图缩放与平移 |
| 波形模式 | `Esc` | 清除游标或取消框选 |
| 批量导出 | `Ctrl+Enter` | 开始批量转换 |

---

## 常见问题 (FAQ)

<details>
<summary><b>导出的表格里有很多空单元格怎么办？</b></summary>

不同报文的发送周期不同（例如 10 ms 与 100 ms），直接拼成单张宽表就会在非采样时刻留空。推荐保持勾选 **按报文周期拆分**；若确实需要合并成一张宽表，请选择 **重采样频率**，并根据信号特性选用 **阶梯保持**（适合状态位/档位）或 **线性插值**（适合连续物理量），还可配置 **最大保持时长** 避免传感器掉线被旧值掩盖。
</details>

<details>
<summary><b>如何让导出时间和 CANalyzer 里看到的完全一致？</b></summary>

在右侧 **导出配置 → 时间口径**（或波形模式的 **视图** 浮层）中切换为 **绝对时间**，软件会严格按照日志文件头记录的墙钟时间输出，与 CANalyzer 对齐。
</details>

<details>
<summary><b>只想导出长录波中的某一段怎么操作？</b></summary>

在 **批量导出 → 导出配置 → 时间范围** 中勾选 **按时间范围截取**，填入相对日志起点的起止秒数即可；更顺手的做法是在波形视图中放大定位或放置 A/B 双游标后，切到批量导出页直接点 **取波形视窗** 或 **取 A/B 游标** 一键回填。
</details>

<details>
<summary><b>如何切换英文 / 简体中文界面？</b></summary>

软件默认自动检测电脑操作系统的显示语言（中文系统显示简体中文，其他语言系统自动显示英文）。你也可以随时在右上角 **设置（⚙）→ 外观 → 语言** 中即时切换（跟随系统 / 简体中文 / English），无需重启。
</details>

<details>
<summary><b>Excel 超过行数上限怎么办？</b></summary>

Excel 单个工作表物理上限为 1,048,576 行。数据量超过 100 万行时，软件会自动降级为高速 CSV 导出并给出明确提示，防止生成损坏文件；也可配合 **时间范围截取** 或直接选择 **Parquet** 格式。
</details>

---

## 技术架构与本地开发

> 本板块面向开发者、二次开发与构建维护人员；日常工程使用无需阅读。

### 系统架构

- **底层解码与导出核心（`crates/fast_blf_core`，Rust + PyO3）**：
  - 基于 Rayon 的多文件 / 多容器流式并行解码引擎，完整支持 `.blf`（无压缩 / zlib）与 INCA `.dat`（MDF 3.x）、Intel/Motorola 位提取、CAN FD 64B、IEEE 754 浮点及复用信号，并内置 DBC 编码自动识别与保守规范化。
  - 基于 Polars 的两遍流式分块重采样与内存预算护栏，支持时间窗口精确切片与 CSV / Parquet / 常量内存 Excel 原子落盘。
  - 一报文一文件磁盘帧缓存与多分辨率 min/max 包络金字塔（`PlotSession`），支持原生计算信号表达式求值与毫秒级视口查询。
- **桌面交互层（`gui/`，PySide6）**：
  - 全自绘 `QPainter` 高性能波形画布与视口虚拟滚动，内置浅色 `Alabaster & Graphite` 与深色 `Anodized Charcoal` 双主题体系。
  - 零外部工具链双语国际化模块（`gui/i18n.py`），支持系统语言检测与全界面热切换。
  - 零外链离线 HTML 报告生成器（`gui/report_html.py`，内嵌 Apache ECharts）。

### 本地构建与运行（macOS / Linux / Windows）

环境要求：**Rust 工具链（`rustup`）**、**Python 3.10+**。

```bash
# 1. 创建虚拟环境并安装依赖
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install maturin PySide6 pytest

# 2. 编译安装发布版内核扩展
maturin develop --release

# 3. 启动桌面程序
python gui/main.py
```

### 运行自动化测试

```bash
# Python 与 GUI 回归测试（离屏模式）
QT_QPA_PLATFORM=offscreen pytest tests/ -q

# Rust 内核单元与集成测试
cargo test -p fast_blf_core --release
```

### 打包与规格文档

- **Windows 绿色便携包**：在 Windows 环境下运行 `build_windows_portable.bat`（采用 `--onedir` 纯目录打包，不加 UPX 壳、不做自解压，兼顾企业安全软件合规）。
- **设计规格文档**：[`docs/SPEC.md`](docs/SPEC.md) · [`docs/INTERFACE.md`](docs/INTERFACE.md) · [`docs/DEPS.md`](docs/DEPS.md)。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
