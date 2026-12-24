<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2.png">
    <img alt="Fast BLF Converter — 面向 Windows 与 macOS 的车载日志分析桌面工具" src="docs/assets/banner-v2.png">
  </picture>
</p>

<p align="center">
  <a href="README.md"><strong>English</strong></a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><img src="https://img.shields.io/github/v/release/nevergow/fast-blf-converter?style=flat-square" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-brightgreen.svg?style=flat-square" alt="MIT 许可证"></a>
  <a href="https://github.com/nevergow/fast-blf-converter/actions/workflows/ci.yml"><img src="https://github.com/nevergow/fast-blf-converter/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center">
  <a href="#下载与安装"><strong>下载桌面版</strong></a> ·
  <a href="#快速上手">快速上手</a> ·
  <a href="#导出格式与限制">导出格式</a> ·
  <a href="#命令行与-ai-接入mcp">CLI 与 MCP</a> ·
  <a href="#已知限制">已知限制</a> ·
  <a href="#开发者指南">开发者指南</a>
</p>

# Fast BLF Converter

Fast BLF Converter 是一款面向 Windows 和 macOS 的离线桌面日志分析工具，可直接读取 Vector BLF（CAN / CAN FD）与 INCA DAT / ASAM MDF 3.x & 4.x（`.dat`、`.mdf`、`.mf4`）车辆测试数据，在保留瞬时极值的前提下查看信号波形，并将结果导出为 CSV、Parquet、多 Sheet Excel 或离线交互式 HTML 报告。桌面发行包无需安装 Python，也不需要管理员权限。

## 下载与安装

前往 [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest) 下载对应系统的桌面包。软件内置简体中文与英文界面，可完全离线使用。

| 平台 | Release 资产 | 启动方式 | 说明 |
| --- | --- | --- | --- |
| Windows x64 | `FastBLFConverter-portable.zip` | 完整解压到任意目录，运行 `FastBLFConverter.exe`。 | `onedir` 绿色便携版，免安装、不写注册表、无需管理员权限；请勿在压缩包预览窗口中直接双击运行。 |
| macOS（Apple Silicon `arm64`） | `FastBLFConverter-macos-arm64.dmg` | 打开 DMG 镜像，将 `FastBLFConverter.app` 拖入「应用程序」。 | 开源构建未做 Apple 商业公证（首次打开见下方提示）。构建配置设置 `MACOSX_DEPLOYMENT_TARGET=12.0`（未在全部历史 macOS 版本逐一实测）。 |

> [!NOTE]
> **macOS 首次打开提示**：由于开源构建未做 Apple 公证，拖入 `/Applications` 后首次打开若提示「无法验证开发者」或「已损坏」，在终端执行一次以下命令即可：
> ```bash
> xattr -cr /Applications/FastBLFConverter.app
> ```

**发布说明**：完整的版本更新、升级提示与已知限制见 [V2.0.7 发布说明](docs/releases/v2.0.7.md)（历史版本见 [V2.0.6](docs/releases/v2.0.6.md)、[V2.0.5](docs/releases/v2.0.5.md)、[V2.0.4](docs/releases/v2.0.4.md)、[V2.0.3](docs/releases/v2.0.3.md)、[V2.0.2](docs/releases/v2.0.2.md)、[V2.0.1](docs/releases/v2.0.1.md)、[V2.0.0](docs/releases/v2.0.0.md)）。

## 快速上手

按以下步骤即可完成打开日志、查看波形与首次导出。如果手头没有真实日志，可直接使用仓库自带的合成样例 [`fixtures/`](fixtures/README.md)（`fixtures/multi_channel.blf` 与 `fixtures/demo.dbc`）。

### 1. 打开 Vector BLF（CAN / CAN FD）并匹配 DBC

1. **导入日志**：将 `.blf` 文件或包含滚动日志的文件夹直接拖入窗口，或点击 **文件 → 添加文件**（`Ctrl+O`）。多文件会自动按录制时间顺序合并。
2. **按通道绑定 DBC**：在左侧 **数据源** 栏中，右键对应 CAN 通道（`Ch1`、`Ch2`…，可通过 **添加通道…** 扩展至 1–64 通道）选择 **添加 DBC…**，或直接把 `.dbc` 文件拖到目标通道行。单个 DBC 解析失败只在该通道行红字提示，不弹窗、不影响其他通道。
3. **选信号并加载波形**：通过搜索框（`Ctrl+F`）按信号名、报文名、单位或 CAN ID 筛选，勾选目标信号后点击 **开始预览**。

### 2. 打开 INCA DAT / ASAM MDF 3.x & 4.x 文件（无需 DBC）

INCA `.dat` 与 ASAM MDF 3.x / 4.x（`.mdf`、`.mf4`）文件自身包含通道组、信号名、单位及物理量换算公式（原生支持 MDF 4.x `##DZ` Deflate / 转置压缩块、`##DL` / `##HL` 分块链表、虚拟时间主通道与失效位），**不需要**绑定 DBC。

1. 直接将 `.dat`、`.mdf` 或 `.mf4` 文件拖入窗口，或通过 **文件 → 添加文件** 打开。
2. 跳过 DBC 绑定——解析出的信号会自动挂载到 **数据源** 中的 MDF 专属通道分组。
3. 勾选所需信号后，即可点击 **开始预览** 看波形，或直接切到 **批量导出**。

### 3. 查看波形与测量故障

- **示波器式交互**：滚轮缩放、左键拖动平移、右键拖框（或 `Shift` + 左键）局部放大，双击画布或按 `R` / `F` 复位全域视图；macOS 支持触摸板双指捏合缩放与双指平移/滚动。
- **缩放不丢尖峰**：缩小查看长时序日志时，每个显示区间都会保留真实的最小值与最大值，单帧电压跌落或电流过冲不会被抽稀抹平。
- **测量与计算**：开启 **A/B 游标** 实时测算时间差（Δt）、频率（1/Δt）与各信号变化量（Δy）；通过 **分析 → 计算信号** 编写公式信号，或切换 X-Y 图分析关联关系。
- **查找异常区间**：打开 **分析 → 事件检索…**，可按阈值/比较、状态变化或边沿斜率筛选信号，并可限定最短持续时间与时间窗；结果可一键跳转到对应波形、导出 CSV，或对状态变化直接添加标注。
- **给波形加书签**：以 A/B 游标或当前视窗为默认范围，通过 **分析 → 事件标注 → 添加事件标注…** 为时间段设置标签、说明与颜色。标注会显示在时间轴上，并随 `.fbc` 工程和离线 HTML 报告一起保存。
- **分享结果**：在 **导出 → 导出报告** 生成零外链离线交互式 HTML 报告，或按 `Ctrl+Shift+C` 将高清波形图复制到剪贴板。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark.png">
  <img src="docs/assets/screenshot-plot-light.png" alt="Fast BLF Converter 波形分析工作区" width="100%">
</picture>

### 4. 导出解码数据

1. 在顶部切换至 **批量导出** 工作区。
2. 设定导出时间范围；若已在波形图中定位异常区间，可直接点击 **取波形视窗** 或 **取 A/B 游标** 复用该范围。
3. 选择 **按报文周期拆分**（保留原始采样点且无空单元格），或取消拆表合并为单张重采样宽表（支持 `1`–`500 Hz` 网格、阶梯保持 / 线性插值 / 不填充，以及最大保持时长）。
4. 选择 CSV、Parquet 或 Excel（`.xlsx`），点击 **开始转换**。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-main-dark.png">
  <img src="docs/assets/screenshot-main-light.png" alt="Fast BLF Converter 批量导出工作区" width="100%">
</picture>

## 导出格式与限制

| 格式 | 适用场景 | 输出形态 | 已核实的限制与保护机制 |
| --- | --- | --- | --- |
| **CSV** | 通用排查、脚本读取、无 Parquet 工具环境 | 按报文拆表（`Merged_Ch{ch}_{MsgName}.csv`）或单张宽表 | 无 Excel 百万行上限；文件体积大于 Parquet。 |
| **Parquet** | 长时路试、大批量信号、Python / Polars / PyArrow 分析 | 按报文拆表（`Merged_Ch{ch}_{MsgName}.parquet`）或单张宽表 | 列式高压缩格式，推荐用于数百万行及以上的数据导出。 |
| **Excel（`.xlsx`）** | 中等规模数据汇总、表格汇报 | 拆表时生成多 Sheet 的 `Merged_Report.xlsx`（每通道/报文一个 Sheet）；宽表时生成单 Sheet 的 `Merged_All_Signals.xlsx` | 受 Excel 硬上限约束：单 Sheet 最多 **1,048,575 数据行**、**16,384 列**。若任一表超出配置上限或列数上限，自动无损降级为 CSV，不崩溃、不截断。 |
| **离线 HTML 报告** | 团队免装软件浏览波形与统计表 | 内嵌 ECharts 的单文件 `.html` | 断网可直接用浏览器打开；曲线采用保留峰谷值的分桶包络（CLI 默认 1,200 桶），并非完整原始逐帧表。 |

宽表重采样内置 `20,000,000` 网格点上限与可配置内存预算（默认 `1536 MB`），防止长时高频日志合并宽表时触发内存溢出。

## V2.0.7 更新要点

**V2.0.7** 的主要修复（[完整发布说明](docs/releases/v2.0.7.md)）：

- **共轴弹窗保留实时信号元数据**：打开的弹窗不再只沿用冻结的会话初始信息，而是合并主画布当前的逐信号元数据；增量更新、刷新、重命名、重新打开后，名称不再退化为内部 key，单位、枚举与来源信息保持一致。
- **样式与显示覆盖实时同步**：颜色、线型、线宽、均值显示、自定义画笔样式、单位覆盖与小数位设置同步到已打开的弹窗，并继续共享数据会话而不重新取数。
- **外部数据保留来源信息**：CSV / Excel 的来源种类与来源标识由外部数据面板同步到主画布和弹窗，不同文件中的同名信号仍可按真实来源区分。

## V2.0.6 更新要点

**V2.0.6** 的主要修复（[完整发布说明](docs/releases/v2.0.6.md)）：

- **Excel 多 Sheet 配方保留真实工作表**：导入配方不再依据对话框控件的可见性判断工作表，始终记录用户在对话框中选择的 Sheet；预览与正式导入使用同一工作表、数据起始行、时间列、时间格式、清洗规则与日期系统，预览中绝对时间（`iso`）标绿后，正式导入不再因读取了其他 Sheet 而报无有效时间行。
- **粘贴配方先校验再整体生效**：粘贴配方会按 `sheet_name` 重新读取对应工作表，校验表头指纹、列索引范围、时间列与时间格式映射；无效配方整体拒绝且不留下半应用状态，合法配方应用后刷新工作表、表头、列控件与预览。
- **预览仅校验选中的数值列**：未选中的字符串列（如工步类型）与时长列（如 `HH:mm:ss`）保持中性显示，不计入异常数值；选中数值列中的真实无效数字仍会报错并计数。
- **正式导入失败给出真实诊断**：错误信息报告实际工作表、时间列名称与索引、时间格式、成功/失败行数以及少量失败时间样例，便于区分真实无效时间与 Sheet/列配置错误。
- **CI 修复**：GitHub Actions 测试任务补充安装 `openpyxl`（时间范围矩阵测试依赖），修复上次 `main` 上的 CI 构建失败。

## V2.0.5 更新要点

**V2.0.5** 的主要修复与改进（[完整发布说明](docs/releases/v2.0.5.md)）：

- **图例移除真正清干净**：移除信号或「清空全部」后，图例、顶部信号标签、实时读数与波形同步清除；已加载缓存仍保留，重新添加不会重复也不会让已删除信号复活。眼睛只控制显隐——已加载缓存、当前视图已选、当前可见现在是三种明确分离的状态。
- **独立与混合数据源的适配 / 缩放 / 平移修复**：画布改为跟随会话实时时间范围，不再使用 `set_session` 时的一次性快照；Rust 会话在加载、偏移调整、合并、拆分、删除与重新导入后按真实来源重算边界。适配覆盖参与绘图的真实时间范围，滚轮缩放、框选缩放、左右平移与恢复全局视图对 BLF、MDF、Excel/CSV 及其任意混合都正常。
- **外部表格导入默认不勾选**：CSV / Excel / TSV 首次导入不再全选数值列或自动出图；可在文件卡片勾选，或使用「其他数据」组头的全选 / 全不选 / 批量选择入口。时间列仍作为必需映射单独管理，已保存配方可恢复明确映射，但不会把所有信号自动加入图表。
- **共轴信号在图例中按组展示**：共享 Y 轴的信号归入可折叠的父级分组栏，显示组名与信号数量，组头右键菜单支持折叠、重命名与解除共轴；组内信号保留各自颜色、眼睛、单位、读数与菜单。层级来自真实 `axis_groups`，随工程保存与重开恢复。
- **DBC 通道按需管理、信号来源更清晰**：只显示已绑定 DBC、有观测数据、手动添加或工程明确配置的 CAN 通道；可在信号库中按需添加、绑定 DBC、删除通道，通道号保持不变，删除前确认受影响的绑定、已选与计算信号（不会删除原始数据文件）。MDF / Excel / CSV 信号按真实数据来源独立分组，同名文件按目录消歧，没有数据的来源分类保留添加入口。

## V2.0.4 更新要点

**V2.0.4** 的主要修复与改进（[完整发布说明](docs/releases/v2.0.4.md)）：

- **拖拽高亮按后缀分流**：CSV / TSV / XLSX / XLS 高亮「其他数据」（折叠时自动展开），BLF / DAT / MF4 高亮「BLF 文件」，DBC 高亮「DBC 信号」，`.fbc` 显示全窗口打开工程提示；新增旧版 `.xls` 支持。
- **预览绿 = 导入成功**：前 50 行预览改由 Rust 核心用与真实导入完全相同的清洗与时间解析求值；自动剥离时间末尾 `s` / `sec` 单位后缀，支持 Excel 风格自定义时间格式与常用预设，保存配方后即时刷新「待配置」状态。
- **其他数据信号可见可勾选**：每个 CSV / Excel 文件条目可展开列出信号名、单位与复选框，并同步进入下方信号树（支持搜索、眼睛显隐与公式），再导入 BLF 后仍可见；卡片精简，操作收进右键菜单，未勾选数据列时给出明确提示。
- **一键全部折叠 / 展开**：「其他数据」与「DBC 信号」标题栏右侧各新增一个紧凑按钮，可在全部折叠与全部展开之间切换，图标随当前状态同步。
- **手动多文件纵向拼接**：多选 2 个及以上同结构文件后右键「按时间合并为一个数据源…」，确认框显示各段文件名、时间范围与重叠/断档预估，可调整顺序与重叠策略（默认保留后一段）；合并后按清洗后的绝对时间升序拼接、去重重叠时间戳、列取并集缺失补 NaN、记录断档使画布不在缺口处拉直线，支持「拆分回独立文件」「移除单段」，合并组随 `.fbc` 工程保存还原。
- **MDF 识别健壮性**：MDF4 路由收紧到 4.xx 版本；文件起始时间读取 MDF4 `start_time_ns`；新增 L439-like MDF 4.10 合成夹具，覆盖非字节对齐信号与特殊信号名。

## V2.0.3 更新要点

**V2.0.3** 的主要修复与改进（[完整发布说明](docs/releases/v2.0.3.md)）：

- **外部台架数据导入**：导入弹窗默认使用「自动识别」时间格式并立即预览前 50 行；支持从 0 开始的相对秒时间戳；导入状态在切换 BLF、重新挂载与重启后保持正确，真实失败会显示具体错误原因。
- **事件标注管理**：画布右键菜单新增 **管理标注…**，靠近标注时可直接编辑或删除；管理弹窗列出时间、标题/备注与类型，支持跳转、编辑、单条删除与清空。
- **Y 轴刻度枚举文字**：仅含单个 `VAL_` 信号的泳道/坐标轴在整数刻度旁显示枚举文字（超长截断、防重叠抽稀并留白保护），完整文本仍可在悬浮与读数区查看。
- **百 MB BLF 加载提速**：精简预览装配中的重复 i18n 与色板查找（附计时探针脚本）；实时读数每行最左新增与画布、信号树双向同步的眼睛按钮；参考线卡片长信号名省略并保留 tooltip 与右侧按钮；左侧栏「其他数据」与 BLF/DBC 同级且三组统一向上折叠。

## V2.0.2 更新要点

**V2.0.2** 的主要新增能力（[完整发布说明](docs/releases/v2.0.2.md)）：

- **图形界面事件检索**：在 **分析 → 事件检索…** 中按阈值/比较、状态变化或边沿/斜率检索单个信号，并可限定最短持续时间与时间窗；结果表可跳转高亮、导出完整 CSV，状态变化事件可直接转成标注。
- **时间轴事件标注**：通过 **分析 → 事件标注 → 添加事件标注…**，以 A/B 游标或当前视窗为默认范围，为时间段添加标签、说明与颜色。标注显示在时间轴上，并随 `.fbc` 工程与离线 HTML 报告保存。
- **工程保存与最近工程**：**文件** 菜单新增 **打开工程…**（`Ctrl+Shift+O`）、**保存工程**（`Ctrl+Shift+S`）、**工程另存为…** 与 **最近工程**；旧版 `.fbc` 保持兼容，事件标注可与工程一起保存和恢复。

## V2.0.1 更新要点

**V2.0.1** 的主要新增能力与性能优化（[完整发布说明](docs/releases/v2.0.1.md)）：

- **原生支持 ASAM MDF 4.x（`.mf4` / `.mdf` v4）**：新增纯 Rust MDF 4.00–4.20 解析与流式解码引擎（`crates/fast_blf_core/src/mdf4.rs`），支持 `##DT`、`##DZ`（Deflate 与 Transposition + Deflate）、`##DL` / `##HL` 分块链表、已排序与未排序多 CG（`rec_id_size = 1/2/4/8`）、虚拟时间主通道、失效位与 `##CC` 物理换算/枚举表，全面贯通 GUI 预览、计算信号、CLI/MCP 与批量导出。
- **计算信号未缓存依赖自动后台增量预取**：在已打开的预览会话中，选择任意未勾选的 CAN 或 MDF 信号编写公式时，系统会自动在后台仅增量补采缺失报文/信号并在完成后自动求值出图，无需手动勾选原始信号，也不会把原始输入信号强制画入画布。
- **界面响应性能与内存泄漏深度修复**：虚拟化公式编辑器信号列表（2,000–10,000 信号下弹窗打开提速约 60×–100×，补全修复为 $O(1)$ 查表）；绕开 Qt 6 `app.setStyleSheet()` 全树事件风暴并按顶层窗口应用缓存主题 QSS（浅/深色切换常规提速 4.7×，打开过公式弹窗后提速 37×–185×）；修复弹窗/右键菜单/色块控件泄漏、去重 `SignalChipStrip` 冗余重建并消除大信号下拉框 `polish` 卡顿。

## V2.0.0 核心特性

**V2.0.0** 的主要新增能力（[完整发布说明](docs/releases/v2.0.0.md)）：

- **外部台架数据与可复用设备配方**：通过 **数据源** 中的外部台架数据分组或直接拖入，原生读取多 Sheet `.xlsx` 与非规整 `.csv` / `.tsv`（支持 UTF-8 / GB18030、注释行、反引号、10 类时间戳及拆分 `Date` + `Time` 列）；提供 ≤50 行原始预览、手动 Δt 与斜率突变沿对齐建议，并将声明式设备配方保存在 `<config_dir>/external_recipes/`。
- **公式编辑器界面改版**：支持内联信号胶囊、分类函数库、公式模板以及带依赖追踪的命名计算变量。
- **桌面包内置 `fast-blf-cli` 与 v2.0 AI/MCP 引擎**：打包配置（`packaging/FastBLFConverter.spec`）在桌面 `onedir` 目录中同步内置无界面控制台入口 `fast-blf-cli`（并随包附带 `skills/fast-blf-analysis/`、`docs/schemas/` 与 `docs/AI_MCP_GUIDE.md`）；新增 v2.0 组合原语（`inspect --schema-version 2.0`、`filter`、`derive`、`aggregate`、`detect`、零 Qt 离屏 PNG `render`、`export`、单会话 `run` 流水线）及 Toolbox v1.0（`toolbox list` / `toolbox run`）。
- **轻量 `.fbc` 工程会话**：版本化 JSON 清单（`schema_version: "1.0"`），仅记录相对路径与文件 SHA-256 / 大小指纹，不内嵌原始波形数组；可通过拖入窗口或 **文件 → 添加文件** 打开（保存入口现状见 [已知限制](#已知限制)）。
- **Windows 界面与弹窗打磨**：Windows 分数 HiDPI（`PassThrough`）、DirectWrite 字体栈、浅/深色 DWM 标题栏融合，支持实时读数弹出独立悬浮窗、所有弹窗可调大小以及图例/读数列宽拖动调节。

## 数据流概览

Vector BLF 日志按 CAN 通道绑定 DBC 后解码，INCA DAT / ASAM MDF 3.x & 4.x 文件无需 DBC 即可直接读取内嵌通道定义；外部台架 Excel/CSV 数据也会进入同一 Rust 核心会话，与总线波形对齐联动。

```mermaid
flowchart LR
    BLF["Vector BLF (.blf)"] --> DEC["CAN/FD 与 DBC 解码"]
    DBC["DBC 文件 (.dbc)"] --> DEC
    MDF["INCA DAT / MDF 3.x & 4.x (.dat, .mdf, .mf4)"] --> MDFP["MDF 3.x / 4.x 解析（无需 DBC）"]
    EXT["外部台架 Excel / CSV（V2.0.0）"] --> EXTP["外部数据表解析"]

    DEC --> CORE["Rust 内核 (fast_blf_core)"]
    MDFP --> CORE
    EXTP --> CORE

    CORE --> GUI["桌面波形界面"]
    CORE --> EXP["CSV / Parquet / Excel (.xlsx)"]
    CORE --> HTML["离线 HTML 报告"]
    CORE --> CLI["无界面 CLI 与 stdio MCP"]
```

## 命令行与 AI 接入（MCP）

Fast BLF Converter 提供无界面命令行（CLI）与纯标准库 stdio MCP 服务（`cli/mcp_server.py`），解码、统计、公式求值、事件检索与 PNG 渲染均在本地 Rust 内核（`fast_blf_core`）执行，避免把百万行原始数据直接塞入大模型上下文。

### 已核实的调用入口

- **源码环境**（无需安装 PySide6，环境搭建见 [开发者指南](#开发者指南)）：
  ```bash
  python -m cli --help
  python -m cli mcp
  ```
- **V2.0.0 桌面包内置入口**（当前发布流程不单独提供 CLI-only 独立压缩包，`fast-blf-cli` 随双平台桌面包交付）：
  - Windows（解压 `FastBLFConverter-portable.zip` 后）：`fast-blf-cli.exe --help` / `fast-blf-cli.exe mcp`
  - macOS（`FastBLFConverter-macos-arm64.dmg` 内的 `.app`）：`/Applications/FastBLFConverter.app/Contents/MacOS/fast-blf-cli --help`

### 最小已核实 CLI 示例

使用仓库自带样例（`fixtures/multi_channel.blf` 与 `fixtures/demo.dbc`）：

```bash
python -m cli inspect --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --only-active --keyword Spd
python -m cli find-events --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --condition "Spd >= 3" --min-duration 1
```

在内置样例上，`find-events` 返回 JSON（`schema_version: "1.0"`，`total_matched: 1`），定位到 1 段匹配区间：`3.00 s` 至 `4.99 s`（持续 `1.99 s`，峰值 `4.99 km/h`）。

### MCP 工具与延伸文档

stdio MCP 服务共暴露 **5 个 v1.0 兼容工具**（`blf_inspect`、`blf_stats_eval`、`blf_find_events`、`blf_slice`、`blf_export_report`）、**8 个 v2.0 组合原语**（`inspect`、`filter`、`derive`、`aggregate`、`detect`、`render`、`export`、`run`）以及 **2 个 Toolbox v1.0 工具**（`toolbox_list`、`toolbox_run`）。

- 完整 CLI 与 MCP 配置（含 Codex TOML / JSON `mcpServers`）：[docs/AI_MCP_GUIDE.md](docs/AI_MCP_GUIDE.md)
- Agent 技能说明：[skills/fast-blf-analysis/SKILL.md](skills/fast-blf-analysis/SKILL.md)
- v2.0 接口契约与 Toolbox 开发文档：[docs/AI_INTERFACE_SPEC.md](docs/AI_INTERFACE_SPEC.md) · [docs/TOOLBOX_DEV.md](docs/TOOLBOX_DEV.md)

## 性能基准

下表汇总的是历史版本在 **macOS Apple Silicon（`arm64`，10 逻辑核心）、Python 3.12、Qt 离屏模式** 下使用合成日志测得的基准数据，用于说明已验证的吞吐与响应规模，不代表所有机器和真实工况下的性能承诺。

| 测试场景 | 实测版本 | 输入规模与对比基线 | 实测结果 | 原始记录 |
| --- | --- | --- | --- | --- |
| 超大多文件 BLF 流式处理 | `v1.0.2` | 77 个合成 BLF 文件，14.06 GiB（3.14 亿帧），单选 1 个信号 | 扫描 `3.08 s`、首屏预览 `84 ms`、建盘缓存 `4.20 s`、缓存全段查询 `6.20 ms`、Parquet 导出（1,540 万行）`4.29 s`、峰值 RSS 约 `2.92 GiB` | [large-v1.0.2.json](docs/performance/large-v1.0.2.json) |
| 批量导出吞吐 | `v1.0.2` | 187 MiB 合成 BLF（408.2 万帧），160 信号 / 20 报文（按报文拆表，3 次中位数） | CSV `1.15 s`（约 `349 万行/秒`，115.2 MB）；Parquet `1.11 s`（约 `361 万行/秒`，4.34 MB） | [export-csv-v1.0.2.json](docs/performance/export-csv-v1.0.2.json) · [export-parquet-v1.0.2.json](docs/performance/export-parquet-v1.0.2.json) |
| 多核并行 BLF 引擎提速 | `v0.10.1` | 压缩 BLF（压缩比 8.3:1），本项目串行引擎对比并行引擎 | 扫描 `295 → 882 MB/s`（3.0×）、建预览缓存 `283 → 770 MB/s`（2.7×）、批量 CSV `64 → 539 MB/s`（8.4×） | [v0.10.1 更新记录](docs/releases/v0.10.1.md) |
| 波形交互与尖峰保留 | `v1.0.2` | 240 万帧、24 信号（960 万值），人工植入 24 个单采样点尖峰 | 缩放/拖动约 `0.30 s`、悬停与 A/B 游标 `18–24 ms`、峰值 RSS 约 `366 MiB`、**24/24 尖峰全部保留** | [waveform-v1.0.2.json](docs/performance/waveform-v1.0.2.json) |

## 已知限制

- **桌面发行平台范围**：官方 GitHub Releases 仅提供 Windows x64（`FastBLFConverter-portable.zip`）与 macOS Apple Silicon `arm64`（`FastBLFConverter-macos-arm64.dmg`）。不提供 Intel macOS（`x86_64`）或 Linux 桌面安装包（Linux CI 仅运行自动化无头测试）。
- **代码签名与公证**：开源发行包未做商业代码签名与 Apple 公证。macOS 首次启动需执行 `xattr -cr /Applications/FastBLFConverter.app`；Windows 首次运行可能触发 SmartScreen 提示。
- **MDF 版本范围**：原生支持 ASAM **MDF 3.x（3.00–3.30）** 与 **MDF 4.x（4.00–4.20，`.mf4`）** 的定长数值通道、虚拟时间主通道、失效位、`##DT`/`##DZ`（含转置压缩）/`##DL`/`##HL` 及 `##CC` 换算；非数值字符串/VLSD 通道与 MDF4 原始总线帧封装（Bus Logging）暂跳过。
- **Excel 单表上限**：`.xlsx` 导出受限于单 Sheet 1,048,575 数据行与 16,384 列；超限时自动切换为 CSV，不会静默截断。
- **无独立 CLI-only 发行包**：`fast-blf-cli` 随 V2.0.0 桌面发行包一并交付，不单独发布 CLI 压缩包。
- **CLI v1.0 的 DBC 限制**：v1.0 CLI 中除 `inspect` 外其余子命令均要求提供 DBC；v2.0 会话支持 BLF+DBC 与 MDF 输入。
- **事件检索条件范围**：GUI 事件检索支持单个信号的阈值/比较、状态变化、边沿/斜率三类条件，并可叠加最短持续时间与时间窗；暂不支持多条件组合检索。

## 常见问题与排查

### 桌面用户

- **macOS 提示「无法验证开发者」或「已损坏」**：将应用拖入 `/Applications` 后，在终端执行一次 `xattr -cr /Applications/FastBLFConverter.app`。
- **Windows 无法启动或提示缺少 DLL**：必须先将 `FastBLFConverter-portable.zip` 完整解压到普通目录再运行 `FastBLFConverter.exe`，不要在压缩包预览窗口里直接双击执行。
- **单个 DBC 解析报错**：将鼠标悬停在 **数据源** 中标红的通道或 DBC 行即可查看具体行列原因，其他通道的解码与导出不受影响。
- **定位异常日志**：通过界面菜单打开日志目录，优先查看 `gui.log`（10 MB 滚动轮转）或 `crash.log` 末尾记录。

### 开发者

- **macOS 运行 `cargo test` 报 `Library not loaded: @rpath/libpython…dylib`**：仓库的 [`.cargo/config.toml`](.cargo/config.toml) 包含原开发机的 Anaconda 路径。请先设置 `PYO3_PYTHON` 指向当前 `.venv`，再补齐 `DYLD_FALLBACK_LIBRARY_PATH`：
  ```bash
  python_lib="$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
  export DYLD_FALLBACK_LIBRARY_PATH="$python_lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
  cargo test -p fast_blf_core -- --test-threads=1
  ```
- **macOS 修改 Rust 后 Python 仍读到旧内核**：使用 `./scripts/dev_install.sh release`（或 `maturin build --release` 后执行 `pip install --force-reinstall --no-deps`），确保新编译的扩展明确安装到当前 `.venv`。
- **MCP 客户端无法连接**：在仓库根目录激活 `.venv` 后手动运行 `python -m cli.mcp_server`。若报 `No module named cli`，请检查配置中的 `cwd` 是否指向仓库根目录；若无法导入 `fast_blf_core`，请确认 `command` 对应的 Python 已安装编译后的 Rust 扩展。

## 开发者指南

核心解码、信号运算、波形缓存与数据导出由 **Rust**（`PyO3`、`can-dbc`、`Polars`、`blf_asc`、`rust_xlsxwriter`）实现并编译为 `fast_blf_core` Python 扩展；桌面界面基于 **PySide6**；CLI 与 MCP 复用同一套 Rust 内核且不依赖 PySide6。

### 环境要求

- Git
- Python `>= 3.10`（推荐 3.12，与 CI 一致）
- 稳定版 Rust 工具链（`rustup` / `cargo`）
- Windows 另需 Microsoft C++ Build Tools（MSVC）

### 源码运行

克隆仓库后，以下命令均在仓库根目录执行：

```bash
git clone https://github.com/nevergow/fast-blf-converter.git
cd fast-blf-converter
```

**macOS / Linux（`bash` / `zsh`）：**

```bash
python3 -m venv .venv
source .venv/bin/activate
export PYO3_PYTHON="$(python -c 'import sys; print(sys.executable)')"
```

**Windows（PowerShell）：**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PYO3_PYTHON = (Get-Command python).Source
```

**仅运行 CLI / MCP（无需 PySide6）：**

```bash
python -m pip install --no-deps .
python -m cli --help
```

**桌面开发与完整测试环境：**

```bash
python -m pip install "maturin>=1.15,<2" "PySide6>=6.6" pytest python-can
python -m maturin develop --release
python -c "import fast_blf_core as c; print(c.version(), c.__file__)"
python gui/main.py
```

在 macOS 本机开发中，也可使用 [`scripts/dev_install.sh`](scripts/dev_install.sh) 构建 release wheel、强制安装进 `.venv` 并校验扩展未链接 `libpython`。

### 运行测试

先激活 `.venv` 并设置离屏变量 `QT_QPA_PLATFORM=offscreen`（macOS / Linux 使用 `export QT_QPA_PLATFORM=offscreen`，Windows PowerShell 使用 `$env:QT_QPA_PLATFORM = "offscreen"`）：

```bash
cargo test -p fast_blf_core -- --test-threads=1
python -m pytest -q tests/
python tests/acceptance.py
python gui/main.py --selftest
python gui/main.py --selftest-config
python gui/main.py --selftest-plot
```

CI（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）按测试文件逐个运行 `pytest`，同时执行 `cargo deny check licenses`、`tests/acceptance.py` 与全部 5 项离屏自检（`--selftest`、`--selftest-deep`、`--selftest-config`、`--selftest-fill`、`--selftest-plot`）。

### 构建与打包

- **Windows 绿色便携包**：在项目根目录运行 [`build_windows_portable.bat`](build_windows_portable.bat)，通过 `packaging/FastBLFConverter.spec` 产出 `dist\FastBLFConverter\` 与 `dist\FastBLFConverter-portable.zip`。
- **macOS `arm64` `.app` / `.dmg` 与双平台发布**：定义在 [`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml)，支持手动触发（`workflow_dispatch`）或推送 `v*` tag 自动构建发布。

### 目录说明

| 路径 | 职责 |
| --- | --- |
| [`crates/fast_blf_core/`](crates/fast_blf_core/) | Rust 内核：BLF / MDF3 / MDF4 / 外部台架表解析、DBC 解码、表达式引擎、波形缓存与 CSV/Parquet/XLSX 导出。 |
| [`gui/`](gui/) | PySide6 桌面界面（`main.py`、`plot_view.py`、公式编辑器、外部台架数据面板、`.fbc` 会话与更新器）。 |
| [`cli/`](cli/) | 无界面 CLI（`main.py`、`entrypoint.py`）、v1/v2 服务、Toolbox v1.0 与 stdio MCP 服务（`mcp_server.py`）。 |
| [`packaging/`](packaging/) | PyInstaller 打包配置 `FastBLFConverter.spec`（`onedir` GUI + `fast-blf-cli`）与应用图标。 |
| [`skills/fast-blf-analysis/`](skills/fast-blf-analysis/) | AI Agent 技能说明（`SKILL.md`）。 |
| [`tests/`](tests/) 与 [`fixtures/`](fixtures/) | Rust / Python 自动化测试、端到端验收脚本与合成 BLF / DBC 样例。 |

## 许可证与第三方声明

Fast BLF Converter 采用 [MIT 许可证](LICENSE)。桌面发行包与源码构建包含第三方开源组件，包括 PySide6 / shiboken6 / Qt（`LGPL-3.0-only`，动态链接，已排除仅 GPLv3 授权的 `QtVirtualKeyboard`）、Apache ECharts（`Apache-2.0`）、CPython（`PSF-2.0`）及宽松许可的 Rust crates。完整清单与许可文本请查阅 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [`LICENSES/`](LICENSES/) 目录。

[Rust / Python 接口文档](docs/INTERFACE.md) · [AI 与 MCP 使用指南](docs/AI_MCP_GUIDE.md) · [第三方许可声明](THIRD_PARTY_NOTICES.md)
