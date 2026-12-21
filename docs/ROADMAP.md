# Fast BLF Converter 开发任务清单 / Roadmap

> 本文是当前这轮「Bug 修复 + 性能优化 + UI 升级 + AI 接口」需求的持久任务清单（TODO），
> 供下一位 Agent 直接续做。状态快照：2026-12-21 10:51 CST。
>
> 相关文件：
> - 编码规范：`docs/CODING_AGENT.md`（模块拆分、双模式导入、spec 登记、测试/构建纪律）
> - 下一版本规范：[AI 对外接口](AI_INTERFACE_SPEC.md)、[Toolbox 二开](TOOLBOX_DEV.md)、[公式编辑器改版（含计算变量）](tasks/formula_editor_redesign.md)
> - 详细技术交接：`docs/HANDOFF.md`（当前 worktree、未提交文件、备份、验证命令、已知坑）
> - 原需求附件（会话外，已把任务全文整理进本文）：`/Users/wuzeqin/.hermes/attachments/pasted_content_2026-12-19_16-21-15-886_13eb00.txt`
> - `docs/tasks/step*.md` 是历史开发切片记录，**不是**本轮 TODO。

## 总体进度

| 阶段 | 内容 | 状态 |
|---|---|---|
| 第 0 阶段（追加） | 进度回调里程碑、转换独立取消 | [x] 已完成并提交 |
| 第一阶段 | 4 个 Bug 修复 | [x] 已完成并提交（main `533202f`，未 push） |
| 第二阶段 | 性能基线 + 4 项优化 + 复测 | [x] 2.0–2.5 全部验收并提交 |
| 第三阶段 | 9 项 UI 交互升级/新功能 | [x] 3.1–3.9 全部验收并提交 |
| 第四阶段 | AI CLI / SKILL / MCP / 测试 | [x] 4.1–4.7 全部验收并提交 |

阶段总览：原需求共 **4 个阶段**；另加第 0 阶段临时修复（会话中 Neil 确认先修基线失败）。
- 第一阶段：4 个 Bug
- 第二阶段：1 个基线压测 + 4 个优化项 + 1 个复测验收（共 6 个交付步）
- 第三阶段：9 项 UI 功能（每项独立模块/commit）
- 第四阶段：5 个 CLI 子命令 + 1 份外部 SKILL.md + 1 个 MCP Server 封装 + 测试（共 4.1–4.7）

## 下一版本规划

本版本需求以现有第四阶段的已验收能力为基础。当前第四阶段的 v1 收尾仍按原计划验收，其完成状态见后文。下一版本在统一分析接口中扩展能力，并完成已确认的公式编辑器改版；具体版本号待发布时确定。**本轮交付仅为开发规范、机器可读契约与 Roadmap，后续按下列切片实施。**

### 需求来源与可执行契约

| 文档 | 范围 |
| --- | --- |
| [AI_INTERFACE_SPEC.md](AI_INTERFACE_SPEC.md) / [AI Schema v2.0](schemas/ai_interface_v2.schema.json) | inspect、filter、derive、aggregate、detect、render、export、pipeline/run，含请求/响应 Schema、默认限额、错误码、最小示例及现有实现差异 |
| [TOOLBOX_DEV.md](TOOLBOX_DEV.md) / [Toolbox Schema v1.0](schemas/toolbox_v1.schema.json) | 标准信号角色、DBC 绑定、mapping.json、插件元信息、纯计算接口、表格/图表与波形跳转 |
| [formula_editor_redesign.md](tasks/formula_editor_redesign.md) / [带图 PDF](tasks/formula_editor_redesign.pdf) | 统一公式输入与拖拽、格式化、函数分类、个人模板、可复用计算变量及其 DBC 绑定建议 |

### 下一版本实施清单

| 编号 | 内容及依赖 | 验收目标 |
| --- | --- | --- |
| [x] N0 | 对外规范、Toolbox 规范、JSON Schema、公式编辑器交互文档与本清单 | 文档链接、请求/响应示例及 Schema 验证通过，既有 4.1–4.5 实现和差异明确 |
| [ ] N1 | 安全基线与版本兼容（N0） | `serde_json` 从当前锁定 1.0.154 升级至 ≥1.0.157，直接约束和 lock 均达标，依赖审计通过；恶意 AST/深层 JSON 拒绝，原 v1 公式语义回归通过 |
| [ ] N2 | 统一 v2 请求/响应服务及 inspect（N1） | v1 命令兼容，v2 Schema、统一错误、时间原点、源身份、可持久化上下文与输出预算生效。默认折叠目录按数字骨架和单位跨报文合并，完整信号目录、有帧计数、查询/分页正确，默认 30 项 |
| [ ] N3 | filter 与精确片段上下文（N2） | 时间/条件 AST、枚举条件、持续片段边界与命中行数可复现，完整选择在后续原语及 CLI 跨进程调用中保留 |
| [ ] N4 | derive 函数库与命名计算变量核心（N2、N3） | 五类白名单向量函数、真实 dt/时序/滚动/跨列聚合、空值和除零语义黄金测试通过；v1 `diff` 兼容，计算变量/派生信号支持稳定 key、多级依赖、循环检测、上游失效及 DBC 映射恢复 |
| [ ] N5 | aggregate / detect（N3、N4） | 任意分位数、标准差、积分、条件时长、极值时间、按时间桶/枚举分组；阈值持续、状态跳变、斜率边沿；精确统计与事件结果均受限、可分页并经原始数据验证 |
| [ ] N6 | render / export（N5，复用 4.4、4.5） | 无 Qt 桌面窗口生成 1200×600 PNG（含时轴、单位、图例、网格、事件标注），min/max 保留尖峰；摘要、默认 80 桶包络、准确 Parquet/CSV 子集及离线 HTML 报告交接，输出限制和实际表行数验证 |
| [ ] N7 | pipeline/run（N2–N6） | 单次 DSL 执行 filter → derive → aggregate/detect → render/export，明确前序引用、失败步骤与返回摘要，共享内核会话、缓存、选择范围，遵守总包限制 |
| [ ] N8 | 公式编辑器改版（N4，设计见带图文档） | 紧凑深浅双主题；行内信号引用、拖拽/补全、代码格式化、折叠函数分类及调用摘要；模板保存/检索/应用；独立命名变量库的跨公式引用、DBC 待绑定、恢复与自动重算设计确认后实施。现有预览/导出真实入口和旧预设兼容，界面按图验收 |
| [ ] N9 | 极简 Toolbox 基础协议（N2–N7） | `mapping.json` 角色/单位/DBC 指纹/电流方向/置信度/待复核项校验，可信登记纯算子、标准化上下文、表格/图表结果与公开波形跳转协议，一个通用测试算子跨入口验收；具体电池业务 UI 另行定义 |
| [ ] N10 | AI SKILL / MCP / Toolbox 统一适配（N7、N9，衔接 4.6–4.7） | 发布规范中约定的 SKILL 工作流，极薄 MCP 调用共享 v2/兼容 v1 服务，图片 content block、文本兼容及分页/截断策略正确，三出口用同一 Schema 和错误码 |
| [ ] N11 | 下一版本回归与交付（N1–N10） | 合成日志黄金验证（毛刺、非均匀采样、同名与枚举、无效 DBC 及跨片段），跨 CLI/MCP/Toolbox 数值与错误一致，GUI 全量回归、离屏自检、Windows 打包、性能和输出体积门槛通过 |

每个实施切片遵守 [CODING_AGENT.md](CODING_AGENT.md) 的模块拆分、真实入口验证和独立提交要求。计算逻辑及数据处理复用 Rust/Polars 已有内核能力，不增加面向 AI 或界面的全量原始波形数组出口。新 v2 契约明确区分于既有 v1 接口，实施中的不兼容差异记录在 AI 规范第 12 节。

---

## 第 0 阶段：基线失败修复（追加，已完成）

- [x] 0.1 进度：单 BLF GUI 解码有界帧里程碑，保留普通定时心跳
  - commit `106ed34` `fix(progress): report bounded decode milestones for single-BLF GUI conversions`
- [x] 0.2 取消：独立 `CancelToken`，无回调时也可取消正在运行的转换
  - commit `aee37ed` `fix(convert): cancel active conversions independently of progress callbacks`

---

## 第一阶段：修复明确 Bug（4 项，全部已完成）

每项排查根因、补自动化测试、全套通过、单独 commit。

- [x] 1.1 DBC 信号栏筛选 Tab 状态错乱（全部 / 有数据 / 已选）
  - 修复点击“已选”无论是否有勾选下方均为空白；
  - 修复从“已选”切回“全部”依然空白、需连点两次“已选”才恢复；
  - 修复“有数据”与“已选”同时选中（3 个 Tab 严格互斥、单一状态来源、与画布实际勾选数实时同步）；
  - “有数据”按钮 tooltip：“仅显示当前日志中有实际帧数据的信号”，过滤逻辑正确。
  - 实现：`gui/dbc_filter.py` 等；commit `04124a5`；
  - 测试：`tests/test_dbc_filter.py`；全套 Rust 190+4 / pytest 72 / acceptance 56 / 9 GUI 自检通过。
- [x] 1.2 DBC 枚举文字解码未显示
  - 带 `VAL_` 枚举定义的信号在波形读数、图例、悬浮提示、游标面板中不能只显示数字；
  - Rust 解码 → 前端显示/悬浮/导出的完整链路正确映射枚举文本。
  - 实现：`crates/fast_blf_core/src/decoder/enum_values.rs`、`series/enum_values.rs`、`exporter/enum_text.rs`、`plot_session/enum_readout.rs`、`plot_session/signal_keys.rs`、`gui/plot_enum*.py`、`plot_format.py`、`plot_view.py` 等；
  - commits `891b700` + `4f53161`；
  - 测试：`tests/test_dbc_enum_native.py`、`tests/test_dbc_enum_session.py`、`tests/test_dbc_enum_gui.py`、`tests/test_dbc_enum_exports.py`（含窗口 CSV `_text`、HTML 状态定义转义、无效 factor 不反查、真实帧不误用桶均值）。
- [x] 1.3 导出界面点击“ƒ 编辑公式”无反应
  - 排查信号槽连接/弹窗唤起路径，修复后正常打开公式编辑对话框并同步刷新导出列表。
  - 实现：`gui/main.py` 接真实 `_open_computed_signal_dialog`；新模块 `gui/export_formula_panel.py`；`gui/i18n.py`、`packaging/FastBLFConverter.spec` 同步；
  - commit `6b26498`；测试 `tests/test_export_formula.py`（真实 Qt 对话框、保存/取消、列表同步、真实 CSV 导出开关）。
- [x] 1.4 已生成公式信号（如压差）缺少编辑入口
  - 在已选信号列表/图例/曲线右键新增“编辑公式”“删除公式”，带入原表达式打开编辑器，保存后自动重算并刷新画布。
  - 实现：把现有 `btn_legend` 放到默认可见全局工具栏（`gui/main.py`），复用已选面板真实右键 QAction；真实重算/删除由现有原生会话链路完成；
  - commit `533202f`；测试 `tests/test_plot_formula_actions.py`（真实右键菜单：取消、改表达式重算、导出列表、删除、X-Y、切页不复活）。

第一阶段最终验收（`main` = `533202f`）：
Rust 196/196 + ignored 4/4；pytest 98/98；acceptance 56/56；9 项离屏 selftest 全过；`main` ahead 7 未 push。

---

## 第二阶段：多信号 + 长时长渲染与交互性能优化（已完成）

- [x] 2.0 基线压测（至少 20–30 信号、数百万帧；监控内存峰值；统计缩放/平移/移动游标三段耗时 ms 与 FPS 估算）
  - [x] 2.0a 合成数据：24 信号、2,400,000 真实 CAN 帧、已知单帧电压/电流尖峰与黄金校验器
    - `tests/make_plot_perf_fixture.py`、`tests/test_plot_perf_fixture.py`
    - 数据独立核验：6 ID × 400,000 帧、时长 ~3999.998s、raw ±30000（±300V/±30A）
  - [x] 2.0b Rust 计时探针：`perf_timing.rs` + `plot_session/mod.rs`；`FBLF_PLOT_PERF=1` 时 `view()` 返回 `_perf_ns.rust_query` / `_perf_ns.pyo3_transfer`；默认不影响 payload
  - [x] 2.0c GUI 基准驱动：`tests/bench_plot_perf.py`、`tests/test_plot_perf_benchmark.py`、`docs/performance/baseline.json`；主窗口真实控件和原生会话；2.4M 帧、24 信号、各交互 20 次、24/24 黄金尖峰（全域和窄窗）通过；峰值 RSS 338.0 MiB；Rust 198 + ignored 4、Pytest 100、Acceptance 56、9 项离屏自检全部通过。提交 `f2e9f65`。完整数据见 JSON，日志见 HANDOFF。
  - 三段统计口径：
    1. Rust 侧 query/金字塔降采样耗时（`plot_session` / `pyramid.rs`）
    2. Rust→Python 数据转换与传输耗时
    3. Python/PySide6 路径构建与 QPainter 绘制耗时
- [x] 2.1 视口裁剪：滚动视口外不可见的泳道跳过查询与绘制
  - 用户授权恢复后解决浮层重复调整大小与层级问题。`plot_session/viewport.rs`、`gui/plot_viewport.py` 实现作用域查询、绘制裁剪及屏外有界读数，PNG/CSV 保留全信号。提交 `4b9f79e`。
  - 同口径 2.4M 帧、24 信号、20 次复测，波形查询 24→8 条，24/24 尖峰通过，Zoom/Pan 完成延迟 P50 降低 10.6%/8.9%，Hover/A/B 降低约 2%，绘制次数与基线相同，RSS 338.0→341.2 MiB。完整证据 `docs/performance/viewport.json`。
  - 针对性 21/21，Rust 198+4、Pytest 103、Acceptance 56、9 项离屏自检全部通过。历史两次失败及恢复记录见 HANDOFF。
- [x] 2.2 像素封顶与缩放精化：概览/全量显示严格按当前画布像素宽度分桶，只取 min/max 极值包络（通常 <= 2*width 点）；放大后按当前时间窗拉更精细数据
  - `gui/plot_resolution.py` 依据实际绘图区和 DPR 限制时桶，缓存及静态数据渲染按像素合并，保留 min/max、边界锚点和读数/导出源数据。散点模式保留两端极值。提交 `e46ac51`。
  - 同口径全量压测 24/24 尖峰通过，高清查询 1109→1025 桶，Zoom/Pan/Hover/A/B 完成延迟 P50 较 2.1 降低 2.6%–5.1%，RSS 341.2→332.2 MiB；P99 Zoom/B 小幅上浮约 0.7%。完整证据 `docs/performance/resolution.json`。
  - 针对性 17/17，Rust 198+4、Pytest 106、Acceptance 56、9 项离屏自检全部通过。
- [x] 2.3 动静分离与防抖：移动十字/A-B 游标时底层波形复用离屏 QPixmap 缓存，仅重绘游标与读数叠加层；拖动/缩放先快速预览，停手 60–100ms 后异步拉高清数据并丢弃过期请求
  - `gui/plot_render_buffer.py` 视口级静态离屏缓存及不透明实线批量栅格化，`gui/plot_refinement.py` 单飞 latest-only 高清查询（80ms 防抖）；提交 `1f9016c`。
  - 同口径全量复测 24/24 尖峰、40/40 高清请求应用、构造的 1 项过期请求丢弃通过；Hover/A/B 100 次绘制全部命中 backing 缓存。P50 完成延迟 Zoom/Pan 降至 305/303ms，Hover/A/B 约 31ms；RSS 339.7 MiB，完整证据 `docs/performance/refinement.json`。
  - 首测 Pan 高清完成延迟增加 32.8%，定向修复批量实线栅格化后复验通过；针对性 26/26、Rust 198+4、Pytest 109、Acceptance 56、9 项离屏自检全部通过。
- [x] 2.4 传输减负：尽量减少 Rust→Python 大批量 list/dict 分配和 Python 逐点循环
  - 用户授权恢复后，原生 `view_packed` / `view_keys_packed` 与 `gui/plot_transport.py` 只读 `PackedColumn` 兼容现有数值序列比较与索引，保持原生列表接口、位级数值和枚举导出语义。提交 `778cc17`。
  - 相同 2.4M 帧/24 信号/20 次压测，24/24 尖峰通过，Zoom/Pan 每交互 PyO3 Transfer P50 0.632/0.648→0.069/0.072ms（约下降 89%），Hover/A/B 下降 25%–35%；整体交互 P50 基本稳定，RSS 339.7→346.1 MiB。尾部延迟波动及全指标见 `docs/performance/transport.json`。
  - 针对性 29/29、Rust 198+4、Pytest 112、Acceptance 56、9 项离屏自检全部通过。历史失败与回滚、恢复证据见 HANDOFF。
- [x] 2.5 优化后同口径重跑压测：对比优化前后耗时与内存峰值，无 OOM 泄漏，极值毛刺不丢失
  - `tests/compare_plot_perf.py`、`tests/plot_perf_memory.py`、`tests/plot_perf_stability.py`，真实 2.4M 帧/24 信号/20 次同口径复测及 3×4 轮次（144 次额外交互），提交 `44fc3a0`。
  - `docs/performance/final.json`、`docs/performance/comparison.json` 自动对比通过，24/24 尖峰重复验证、40/40 高清请求应用、过期丢弃正确。交互完成 P50(ms) Zoom 1677.2→300.0，Pan 1418.5→302.6，Hover 1300.0→32.9，A 1354.9→28.2，B 1351.3→29.4。主压测 RSS 峰值 338.0→353.8 MiB；稳定性缓存数量及金字塔字节数恒定，末两轮 RSS 仅增约 0.4 MiB，清除会话后金字塔及波形缓存归零。
  - 针对性 smoke 与比较器各 1/1，Rust 198+4、Pytest 113、Acceptance 56、9 项离屏自检全部通过。完整指标与内存释放限制见 HANDOFF。
  - 每项独立 commit，并补自动化测试/离屏自检、全套通过。

---

## 第三阶段：UI 交互重设计与新增实用功能（9 项，待做）

每项独立模块与 commit。

- [x] 3.1 全视图统一的数值/双游标/ΔY 实时读数面板
  - 超越当前仅“车道”视图可见的限制；独立可停靠/可折叠轻量读数区（底部固定表格条）；
  - 车道、同单位、叠加、单轴、X-Y 所有视图都能看到各信号当前值、游标 C/A/B 值、ΔY（B-A）、Δt 及枚举文本，并支持 X-Y 悬停采点与“设为 A/B”跨视图同步。
  - 实现：`gui/plot_live_readouts.py`、`gui/plot_xy_readout.py`、`gui/plot_view.py`、`gui/plot_xy.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `850fba7`；
  - 测试：`tests/test_plot_live_readouts.py`（2/2）；全量门禁 `sol-31-live-readouts/run-d7eiflvb`：Rust 198+4、Pytest 115/115、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.2 全视图通用曲线颜色修改入口
  - 任意视图（车道、同单位、叠加、单轴、X-Y）下支持点击图例/胶囊/同单位胶囊/实时读数色块，以及已选信号列表/顶部胶囊/读数表/画布右键菜单打开统一取色器，所有视图与 X-Y 零重解码实时同步。
  - 实现：`gui/plot_color_actions.py`、`gui/plot_view.py`、`gui/plot_selected_panel.py`、`gui/plot_minimap.py`、`gui/plot_live_readouts.py`、`gui/plot_xy.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `2f1250d`；
  - 测试：`tests/test_plot_color_sync.py`（2/2）；全量门禁 `sol-32-color-sync/run-0p_x63eu`：Rust 198+4、Pytest 117/117、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.3 合并“视图”和“参考线”窗口并支持拖动与置顶
  - 修复折叠坐标轴和视图时缩到中间、上下大片空白的排版问题（浮窗与右侧停靠栏均紧贴高度且置顶对齐）；
  - 融合为紧凑双 Tab 面板（“视图与坐标轴” / “参考线”），独立工具窗支持标题栏自由拖动与“置顶（WindowStaysOnTopHint）”开关。
  - 实现：`gui/plot_view_panel_window.py`、`gui/plot_axis_panel.py`、`gui/plot_view.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `9b21443`；
  - 测试：`tests/test_plot_view_ref_window.py`（1/1）；全量门禁 `sol-33-view-ref-window/run-tyqmm_jv`：Rust 198+4、Pytest 118/118、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.4 自定义 Y 轴范围
  - 任意 Y 轴坐标轴区域（车道、同单位、叠加、单轴、X-Y）右键“设置 Y 轴范围…”与“恢复自动范围”；
  - 手动输入 min/max（严格校验 `min < max` 与有限数值），锁定该轴跨越 X 缩放/平移直至手动重置或双击该 Y 轴/主画布复位。
  - 实现：`gui/plot_y_range.py`、`gui/plot_view.py`、`gui/plot_xy.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `b9ee9e4`；
  - 测试：`tests/test_plot_y_range.py`（3/3）；全量门禁 `sol-34-y-range/run-m98knv6u`：Rust 198+4、Pytest 121/121、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.5 信号列表搜索增强
  - 模糊匹配：忽略大小写、多词乱序 AND（支持跨报文/CAN ID 与信号名组合）、单字段子序列匹配；通配符 `*` 与 `?`（如 `Cell_*_V`、`Cell_?_V`、`*Temp*`）；统一应用于主信号树、侧边信号面板与已加载快速选择器。
  - 实现：`gui/signal_search.py`、`gui/signal_tree.py`、`gui/plot_signal_panel.py`、`gui/plot_pickers.py`、`packaging/FastBLFConverter.spec`；commit `2d34d2d`；
  - 测试：`tests/test_signal_search.py`（3/3）；全量门禁 `sol-35-signal-search/run-5przkr29`：Rust 198+4、Pytest 124/124、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.6 导出配置保存为默认
  - 导出配置面板增加“保存为默认配置”按钮及“输出目录规则”设置（每次询问 / 与源文件同目录 / 固定目录），原子持久化至 `<config_dir>/export_defaults.v1`（不污染 `*.json` 预设与原预设 schema），下次启动自动恢复并在导出时按规则解析输出目录。
  - 实现：`gui/export_defaults.py`、`gui/main.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `96a0348`；
  - 测试：`tests/test_export_defaults.py`（2/2）；全量门禁 `sol-36-export-defaults-retry/run-dfdftjmx`：Rust 198+4、Pytest 126/126、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.7 一键复制波形高清图到剪贴板
  - 工具栏导出菜单与画布右键菜单新增“复制截图 (Ctrl+Shift+C)”，按高 DPI（`>= 2x` 或当前设备像素比）离屏渲染主波形区（含坐标轴、图例/信号名、单位、参考线、游标及读数，自动剔除微按钮与多余控件）写入剪贴板，并弹出约 1.5 秒非阻断提示“已复制到剪贴板”。
  - 实现：`gui/plot_clipboard.py`、`gui/plot_view.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `4b892e1`；
  - 测试：`tests/test_plot_clipboard.py`（1/1）；全量门禁 `sol-37-clipboard/run-v_umxtbu`：Rust 198+4、Pytest 127/127、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.8 泳道高度按需拖拽调节 + 一键恢复等高
  - 相邻泳道分隔线悬停显示上下拉伸光标（`SplitVCursor`）并拖拽实时调高，严格保证最小高度（48px）防重叠；
  - 记住相对高度比例，窗口缩放/移动游标/异步重绘均不跳回默认；提供悬浮条“恢复等高”按钮与右键“恢复等高”动作一键重置。
  - 实现：`gui/plot_lane_heights.py`、`gui/plot_view.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `7cc19b2`；
  - 测试：`tests/test_plot_lane_heights.py`（2/2）；全量门禁 `sol-38-lane-heights/run-agtz23fr`：Rust 198+4、Pytest 129/129、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 3.9 双击泳道弹出独立大图窗口
  - 双击任意泳道标题栏或空白区弹出独立可缩放/可拖到副屏窗口（支持全屏 `F11`、`Esc` 快速关闭，关闭不关闭共享会话且不影响主界面原泳道排布）；
  - 直接复用主画布底层 `PlotSession` 与金字塔缓存（静态模式浅引用，不重新解码也不复制大数组）；
  - 默认双向同步时间范围、缩放和 A/B 游标；提供“同步主视图 / 解除联动”开关，解除后完全独立缩放测量。
  - 实现：`gui/plot_lane_popup.py`、`gui/plot_view.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`；commit `9861269`；
  - 测试：`tests/test_plot_lane_popup.py`（1/1）；全量门禁 `sol-39-lane-popup/run-9bltaxuu`：Rust 198+4、Pytest 130/130、Acceptance 56/56、9 项离屏自检全部通过（Git guard 差异仅为外部同时写入的未跟踪设计图 `docs/assets/formula-editor-redesign/*`，工作区 diff 逐字节一致）。

---

## 第四阶段：面向 AI Agent 的低 Token 分析接口与配套（待做）

**设计铁律**：重计算全部留在 Rust/Polars 及现有内置公式引擎内，绝不向 AI 倾倒原始百万行波形数组，只返回高度浓缩 JSON 摘要。

- [x] 4.1 无界面 CLI：`inspect`
  - 统一紧凑 JSON Schema v1.0（`schema_version: "1.0"`），支持 `--help` 与结构化错误码/退出码；
  - 复用原生 `fast_blf_core.scan()` 与 `gui/signal_search.py`：返回文件元信息、起止时间、时长、帧数、通道、DBC 信号名/单位/枚举定义，支持 `--keyword`（模糊/通配符）、`--only-active` 与 `--limit` 防爆条数限制。
  - 实现：`cli/__init__.py`、`cli/__main__.py`、`cli/schema.py`、`cli/session_core.py`、`cli/cmd_inspect.py`、`cli/main.py`；commit `36980b0`；
  - 测试：`tests/test_ai_cli_inspect.py`（2/2）；全量门禁 `sol-41-cli-inspect/run-ig7rcowg`：Rust 198+4、Pytest 132/132、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 4.2 无界面 CLI：`stats` / `eval`
  - 新增原生 Rust `plot_session/analysis.rs`（`PlotSession.window_stats`）直接对原始/计算样本计算标量统计（`min`/`max`/`mean`/`p95`/极值时间戳 `t_min_val`/`t_max_val`/`first`/`last`/`delta_y`/梯形 `integral`/`duration_s` 与 DBC 枚举标签），零大数组传出；
  - 复用 `gui/computed_expr.py`（Qt 导入按需守卫以支持纯无界面运行）与原生 `add_computed_signal` 支持内置公式表达式与时间范围求值。
  - 实现：`crates/fast_blf_core/src/plot_session/analysis.rs`、`mod.rs`、`gui/computed_expr.py`、`cli/cmd_stats.py`、`cli/main.py`；commit `ce34ed1`；
  - 测试：Rust `analysis` 单测 2/2、`tests/test_ai_cli_stats.py`（2/2）；全量门禁 `sol-42-cli-stats/run-peorpmn3`：Rust 200+4、Pytest 134/134、Acceptance 56/56、9 项离屏自检、Git guard 全通过。
- [x] 4.3 无界面 CLI：`find-events`
  - 在 Rust `plot_session/analysis.rs` 新增 `PlotSession.find_events`，支持阈值+持续时间条件（`>`/`>=`/`<`/`<=`/`==`/`!=` + `min_duration_s`，如 `signal > 45` 且持续 `>= 10s`）及离散状态变化模式（`--state-change`），返回紧凑事件时间窗清单 `[{start, end, duration, peak, peak_time, samples, ...}]` 与 DBC 枚举标签；默认限制返回 50 条（上限 200）并报告 `total_matched` 与 `truncated`。
  - 实现：`crates/fast_blf_core/src/plot_session/analysis.rs`、`mod.rs`、`cli/cmd_events.py`、`cli/main.py`；commit `4470f22`；
  - 测试：Rust `analysis` 单测 3/3、`tests/test_ai_cli_events.py`（1/1）；全量门禁 `sol-43-cli-events/run-6dr24zb1`：Rust 201+4、Pytest 135/135、Acceptance 56/56、9 项离屏自检全部通过（Git guard 差异仅为外部未跟踪图标设计稿，工作区 diff 逐字节一致）。
- [x] 4.4 无界面 CLI：`slice`
  - 复用原生 `PlotSession.view_keys` 金字塔降采样极值包络（保留单帧电压/电流尖峰），默认封顶 80 桶（硬上限 200 桶，绝不倾倒原始百万行数组），对混合桶枚举保持 `null` 不猜测。
  - 实现：`cli/cmd_slice.py`、`cli/main.py`；commit `7bc00a6`；
  - 测试：`tests/test_ai_cli_slice.py`（2/2）；全量门禁 `sol-44-cli-slice/run-9ynbmb21`：Rust 201+4、Pytest 137/137、Acceptance 56/56、9 项离屏自检全部通过（Git guard 差异仅为外部并行的图标资源变更，已原样保留不暂存）。
- [x] 4.5 无界面 CLI：`export-report`
  - 复用现有离线 HTML（`gui/report_html.py` + `core.series_for_plot`）与 Parquet / CSV（`core.convert`）导出能力，支持写入 AI 传入的标题（`--title`）、文字结论（`--conclusion`）与事件标注（`--annotation` / `--annotations-json`），HTML 内嵌结论摘要块与事件标注表且保持零外链完全自包含，Parquet/CSV 同步输出 `report_summary.json`。
  - 实现：`gui/report_html.py`、`cli/cmd_export.py`、`cli/main.py`；commit `b589c8c`；
  - 测试：`tests/test_ai_cli_export.py`（2/2）；全量门禁 `sol-45-cli-export/run-68o0z2z7`：Rust 201+4、Pytest 139/139、Acceptance 56/56、9 项离屏自检全部通过（Git guard 差异仅为外部并行的下一版本规范文档与图标资源变更，已原样保留不暂存）。
- [x] 4.6 通用 AI 配套 `SKILL.md`
  - 新增 `skills/fast-blf-analysis/SKILL.md`（含标准 Agent Skill YAML frontmatter），完整指导外部 Agent（DeepSeek、Claude Code、Codex、Cursor 等）按 `inspect → stats/eval & find-events → 必要时 slice → export-report` 四步低 Token 漏斗调用 Rust 无界面 CLI 或等效 MCP 工具，并给出统一 JSON Schema v1.0 契约与错误码说明。
  - 实现：`skills/fast-blf-analysis/SKILL.md`；commit `fd940a3`；
  - 测试：`tests/test_ai_skill_doc.py`（2/2，自动校验 frontmatter、流程契约及全部文档参数与 `cli.main.build_parser()` 一致）；全量门禁 `sol-46-ai-skill/run-p891sflr`：Rust 201+4、Pytest 141/141、Acceptance 56/56、9 项离屏自检全部通过（Git guard 差异仅为外部并行提交 `38beb3a`，本项文件零漂移）。
- [x] 4.7 极薄 MCP Server 封装 + 文档 + 自动化测试
  - 新增纯 Python 标准库 JSON-RPC 2.0 stdio MCP Server（`cli/mcp_server.py`，亦可通过 `python -m cli mcp` 启动），零额外第三方依赖、零重复计算，直接转发至 `cli.cmd_*` 共享服务并暴露同等 5 个工具（`blf_inspect`、`blf_stats_eval`、`blf_find_events`、`blf_slice`、`blf_export_report`），保持与未来 v2 服务的统一边界；
  - 附最小接入说明文档 `docs/AI_MCP_GUIDE.md`（覆盖 CLI 速查与 Claude Desktop / Cursor / Codex 等客户端 stdio 配置）；同步修正 `skills/fast-blf-analysis/SKILL.md` 的顶层字段与错误码描述；
  - 新增端到端合成数据自动化测试 `tests/test_ai_mcp_server.py`（3/3：5 工具 JSON Schema 校验、真实子进程 stdio JSON-RPC 2.0 握手与全部 5 工具及错误处理测试、CLI 与 MCP 输出逐字段一致及紧凑 JSON 字节上限校验）。
  - 实现：`cli/mcp_server.py`、`cli/main.py`、`docs/AI_MCP_GUIDE.md`、`skills/fast-blf-analysis/SKILL.md`、`tests/test_ai_mcp_server.py`；commit `383b063`；
  - 测试：全量门禁 `sol-47-ai-mcp-final/run-p3wx7zvs`：Rust 201+4、Pytest 144/144、Acceptance 56/56、9 项离屏自检、Git guard 全部通过（exit 0）。

---

## 原需求中的执行与验证铁律（必须继续遵守）

1. 严格遵守 `docs/CODING_AGENT.md`：新逻辑放独立子模块（禁止继续往 `plot_view.py` / `main.py` / `plot_session/mod.rs` 堆大段代码）；新增 Python 模块同步更新 `packaging/FastBLFConverter.spec`。
2. 不破坏现有功能，不丢失电压/电流尖峰毛刺（保留 min/max 极值包络）。
3. 动手前跑通完整基线测试（Rust + Pytest 回归 + 离屏 GUI 自检 `QT_QPA_PLATFORM=offscreen`）。
4. 每修完 1 个 Bug、完成 1 个优化项或 1 项功能，立刻补对应自动化测试/离屏自检，跑通全套测试后单独做 1 次 `git commit`。
   - 2026-12-21 用户新增明确授权：验收通过并更新 Roadmap/HANDOFF 后，同步推送当前分支至 GitHub，保留独立本地提交；禁止 force push。
5. 任一步连续 2 次修复仍测试失败或性能退化，立刻回滚该步并停下说明原因（当前口径：首次失败仅在有新证据时允许一次针对性重试，第二次失败停、留证据报告，不自动第三轮/不自动切付费 worker）。
6. 全部完成后用简短通俗中文回答：
   - 4 个 Bug 各自根因与修复结果；
   - 性能最慢瓶颈与优化前后耗时（ms）/内存峰值对比；
   - 新/重设计 UI 功能分别怎么操作；
   - AI 接口（CLI/SKILL/MCP）新增文件、如何调用、全部测试是否通过。

## 当前执行入口（给接手的 Agent）

本轮 Roadmap 第 0–4 阶段（4 个 Bug + 性能基线与优化 2.0–2.5 + 9 项 UI 功能 3.1–3.9 + AI CLI / SKILL / MCP 4.1–4.7）已全部验收通过、独立提交并同步推送至 `origin/main`（最新功能提交 `383b063`）。后续可按需从下一版本规划 N1 起实施。
