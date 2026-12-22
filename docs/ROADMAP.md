# Fast BLF Converter 开发任务清单 / Roadmap

> 本文是后续开发的持久任务清单。阶段 A–D 以已验收提交 `65ec141` 为起点，保留此前第 0–4 阶段的实现与验收记录。
> 当前执行顺序见「下一版本规划」与文末「当前执行入口」。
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
| 第一阶段 | 4 个 Bug 修复 | [x] 已完成并提交（历史 `533202f`） |
| 第二阶段 | 性能基线 + 4 项优化 + 复测 | [x] 2.0–2.5 全部验收并提交 |
| 第三阶段 | 9 项 UI 交互升级/新功能 | [x] 3.1–3.9 全部验收并提交 |
| 第四阶段 | AI CLI / SKILL / MCP / 测试 | [x] 4.1–4.7 全部验收并提交 |

阶段总览：原需求共 **4 个阶段**；另加第 0 阶段临时修复（会话中 Neil 确认先修基线失败）。
- 第一阶段：4 个 Bug
- 第二阶段：1 个基线压测 + 4 个优化项 + 1 个复测验收（共 6 个交付步）
- 第三阶段：9 项 UI 功能（每项独立模块/commit）
- 第四阶段：5 个 CLI 子命令 + 1 份外部 SKILL.md + 1 个 MCP Server 封装 + 测试（共 4.1–4.7）

## 下一版本规划

**开发基线 `65ec141`**（此前第 0–4 阶段全部验收）。本路线图按阶段 A → B → C → D 推进，保留原 N0–N11 编号，新增 B1、C1–C5、D1 用于阶段发布、外部数据、工程会话和专业 Toolbox。阶段 B 完成后可以独立发版，后续场景按产品需求逐项实施，版本号以各阶段发布时确定的实际版本为准。

### 已完成基线

- [x] 基础修复及四个痛点：DBC 信号筛选 Tab、枚举文字、导出公式入口、公式编辑/删除。
- [x] 多信号与长时长性能优化：视口裁剪、像素级极值包络、离屏缓存、传输减负，独立性能基线和复测报告均已验收。
- [x] UI 3.1–3.9：全视图 A/B/ΔY、跨视图改色、合并视图/参考线悬浮窗、Y 轴右键范围、模糊与通配符搜索、导出默认配置、高清截图剪贴板、泳道拖拽调高与等高复位、双击泳道独立弹窗。
- [x] AI 接口 v1.0：`cli/`（inspect、stats/eval、find-events、slice、export-report）、stdio MCP Server（`383b063`）、`skills/fast-blf-analysis/SKILL.md`（`fd940a3`）。`65ec141` 已记录全部通过的验收结果，详见历史第 4 阶段。
- [x] N0 v2 规范文档、Toolbox 协议、机器可读 JSON Schema 与带图公式编辑需求，文档示例校验通过。

### 需求来源与可执行契约

| 文档 | 范围 |
| --- | --- |
| [AI_INTERFACE_SPEC.md](AI_INTERFACE_SPEC.md) / [AI Schema v2.0](schemas/ai_interface_v2.schema.json) | 七个原语与 pipeline/run、输入输出 Schema、限额、错误码、时间语义、v1 兼容与最小示例 |
| [TOOLBOX_DEV.md](TOOLBOX_DEV.md) / [Toolbox Schema v1.0](schemas/toolbox_v1.schema.json) | 标准信号角色、DBC 指纹、mapping.json、纯计算插件及表格、图表、波形跳转 |
| [AI_MCP_GUIDE.md](AI_MCP_GUIDE.md) / [AI SKILL v1.0](../skills/fast-blf-analysis/SKILL.md) | 已验收的 CLI/MCP 调用和低 Token 工作流，后续 v2 在此基础上兼容扩展 |
| [formula_editor_redesign.md](tasks/formula_editor_redesign.md) / [带图 PDF](tasks/formula_editor_redesign.pdf) | 统一文本与拖拽编辑、格式化、函数分组、模板库及可复用计算变量设计 |

### 阶段 A：安全基线与 v2 通用计算底座（N1–N7）

- [x] **N1 安全升级与兼容基线（依赖 N0）。** 将 Rust `serde_json` 直接依赖与锁文件解析版本均升级至 ≥ 1.0.157（`1.0.157`），确认 [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649.html) 与 [RUSTSEC-2026-0650](https://rustsec.org/advisories/RUSTSEC-2026-0650.html) 已满足修复版本，重新生成 `THIRD_PARTY_NOTICES.md` 并通过 `cargo deny` 许可证审计及全量回归。Rust `computed::parse_computed_spec`、Python `gui/computed_expr.py` 与 `cli/schema.py`（`loads_bounded`）均落地有界 JSON 体积（128 KiB）、嵌套深度（64）、AST 深度（32）与节点数（1024）校验，恶意深层 JSON、非法 AST 与任意脚本执行请求受控拒绝；保留已验收 v1 接口及旧公式 `diff` 导数语义。测试：`tests/test_n1_security_baseline.py`（6/6）+ Rust `computed` 新增 2 项单测；全量门禁 `sol-n1-security/run-yt_seaxb`（Rust 203+4 / Pytest 158 / Acceptance 56 / 9 项自检 / Git guard 全通过）。
- [x] **N2 共享 v2 请求/响应服务与 inspect 低 Token 升级（依赖 N1）。** 新增 `cli/v2_schema.py`、`cli/v2_context.py`、`cli/v2_inspect.py`、`cli/v2_service.py` 并扩展 `cli/main.py` 与 Rust `fast_blf_core`（`SignalPlan.comment`、`compute_source_identity`、线性时间无回溯 `regex_match_indices`）。落地 v2.0 统一包络、错误码映射、64 位 SHA-256 源身份、时间原点、可持久化 `ContextManifest`（含 `STALE_CONTEXT` 校验）及 64 KiB 响应预算；`inspect --schema-version 2.0` 与 `--request` 支持全量 DBC 目录（含零帧报文）和 `\d+ → {N}` 目录折叠（同单位跨报文、`count >= 3`、真实样例与编号范围），以及 `--has-data`/`--regex`/`--glob`/`--query`/`--message`/`--fields`/`--limit`/`--offset`（默认 30、上限 200）、注释 512 字截断与枚举 64 项截断，保留 v1.0 兼容。测试：`tests/test_n2_v2_inspect.py`（5/5，通过 JSON Schema Draft 2020-12 校验）；全量回归 Rust 203 / Pytest 177 / Acceptance 56 / 离屏自检全通过。
- [x] **N3 filter 精确片段（依赖 N2）。** 新增 Rust 共享 v2 表达式与对齐引擎 `crates/fast_blf_core/src/v2_expr.rs`（含严格 AST 白名单、三值逻辑、DBC 枚举文本精确映射、未知码归未知、分片段 ZOH 对齐与 `max_gap_s`、`[start, end)` / 末点 `end_inclusive=true` 片段归并）、`plot_session/v2_ops.rs`（`PlotSession.v2_filter` / `v2_origin`）以及 Python 模块 `cli/v2_session.py`、`cli/v2_expr_parse.py`、`cli/v2_filter.py` 并接入 `cli/v2_service.py` 与 `cli/main.py`（`filter` 子命令）。支持相对/绝对时间窗、多片段边界求交、分页展示同时持久化完整 NDJSON 选区与跨进程 `context_ref` 复用、空命中及结构化错误。测试：Rust `v2_expr` 3 项单测 + `tests/test_n3_v2_filter.py`（3/3，通过 JSON Schema 2020-12 校验）；全量回归 Rust 206 / CLI&AI Pytest / Acceptance 56 / 离屏自检全通过。
- [x] **N4 类 Excel 声明式公式库与命名计算变量底座（依赖 N2、N3）。** 在 `v2_expr.rs` 与 `plot_session/v2_ops.rs`（`PlotSession.v2_derive`）落地全 5 类 v2 纯函数（数学与限幅、`if/ifs/fillna/is_nan`、`shift/diff/dt/rate/cumsum/cumtrapz/lowpass/delay`、`rolling_mean/median/min/max/std` 点数与时长窗口如 `"5s"`、`row_min/max/mean/std/sum/spread` 通配符展开），严格白名单与空值/除零/跨缺失段保护，完整保留 v1 `diff` 导数语义。新增 `cli/v2_derive.py`（拓扑求值、跨进程 manifest 重放与 `derive` CLI 子命令）与 `cli/v2_variables.py`（`VariableStore` 稳定 key、拓扑排序、直接/间接循环检测、上游失效传播与 DBC SHA-256 指纹绑定恢复/候选提示）。测试：Rust `v2_expr` 4/4 + `tests/test_n4_v2_derive.py`（3/3，通过 JSON Schema 2020-12 校验）；全量回归 Rust 107 lib / Pytest N1–N4+v1 23/23 / Acceptance 56 / 离屏自检全通过。
- [x] **N5 aggregate / detect 精确分析（依赖 N3、N4）。** 新增 Rust 模块 `crates/fast_blf_core/src/plot_session/v2_analysis.rs`（`PlotSession.v2_aggregate` / `v2_detect`）与 Python 模块 `cli/v2_aggregate.py`、`cli/v2_detect.py` 并接入 `cli/v2_service.py` 与 `cli/main.py`（`aggregate` / `detect` 子命令）。聚合在原始/派生样本上精确计算 `min/max/mean/std(ddof=0)/quantile/trapz/duration_where/argmin/argmax`，支持 `group_by`（`time_bucket` 固定时间桶、`enum` DBC 枚举状态，跨边界线性插值精确分段积分）；事件检测支持 `threshold`、`state_change`（含 `min_duration` 与未知码 `null` 标签）及 `edge`（`rise/fall/either` 斜率突变），严格遵守选区片段边界与分页/64 KiB 预算。测试：Rust `v2_analysis` 单测 + `tests/test_n5_v2_aggregate_detect.py`（2/2，通过 JSON Schema 2020-12 校验与独立数值 Oracle 守恒验证）；全量回归 Rust 108 lib / Pytest 33/33 / Acceptance 56 / 离屏自检全通过。
- [x] **N6 render / export 与视觉初筛（依赖 N5，复用 v1 slice、export-report）。** 新增 Rust 导出原语 `crates/fast_blf_core/src/plot_session/v2_export.rs`（`PlotSession.v2_export_table` 支持原始与派生信号按选区精确片段输出 Zstd Parquet / CSV、拆分报文表或合并宽表、重采样及写前 `max_rows` / 64 文件预算校验）、纯标准库零 Qt 离屏 PNG 渲染器 `cli/v2_render.py`（默认 1200×600、复用 `PlotSession.view_keys` min/max 金字塔保留单帧尖峰、多单位泳道/清晰时间轴/浅色网格/图例/参考线/事件高亮及 <2 MiB 体积控制）与 `cli/v2_export.py`（覆盖 `summary` / `envelope`（默认 80 桶）/ `parquet` / `csv` / `html` 五种格式），并接入 `cli/v2_service.py` 与 `cli/main.py`（`render` / `export` 子命令）。测试：`tests/test_n6_v2_render_export.py`（2/2，零 PySide6 独立子进程渲染 + 5 种导出格式 + `max_rows` 拒绝 + Schema 2020-12 校验）；全量回归 Rust 108 lib / Pytest 35/35 / Acceptance 56 / 离屏自检全通过。
- [x] **N7 pipeline/run 一键串联（依赖 N2–N6）。** 新增 `cli/v2_pipeline.py`（接入 `cli/v2_service.py` 与 `cli/main.py` 的 `run` / `pipeline` 子命令），支持 1..16 步 JSON DSL 串联 `inspect / filter → derive → aggregate / detect → render / export`，在单一共享 `PlotSession` 内顺序执行、执行前完成类型化依赖校验（`input_from`、`annotations_from` 限 `detect`、`summary_from` 限 `aggregate`、非法/前向/重复引用报 `DEPENDENCY_ERROR` 退出码 12）、失败即时中断并回报 `details.failed_step` 与 `details.completed_steps`、缺省仅返回末步并严格执行 64 KiB 总响应预算（拒绝静默丢步）。测试：`tests/test_n7_v2_pipeline.py`（2/2，8 步单会话串联计数=1、CLI 真实调用与依赖/失败验证，全部通过 JSON Schema 2020-12 校验）。阶段 A 全量回归门槛通过（Rust workspace 全过 / Pytest 189/189 / Acceptance 56/56 / `--selftest` & `--selftest-plot` 全通过）。

**阶段 A 验收门槛。** 原语单项 Schema/错误码/数值黄金测试、真实 CLI 入口及 v1 兼容、无窗口渲染和全套回归通过。聚合精度、尖峰保留、时间边界及计算性能参照 [AI v2 契约](AI_INTERFACE_SPEC.md)；不存在外发百万行原始数组的路径。

### 阶段 B：公式编辑器改版、Toolbox 接口骨架、统一适配与阶段发布（N8–N11、B1）

- [x] **N8 公式编辑器界面改版（依赖 N4）。** 新增 6 个独立子模块并同步登记至 `packaging/FastBLFConverter.spec`：`gui/formula_formatter.py`（保持优先级与幂等的公式代码格式化）、`gui/formula_catalog.py`（时序计算 5 / 数学与条件 18 / 多信号聚合 6 三类可折叠函数目录与用途/用法摘要）、`gui/formula_templates.py`（`formula_templates.v1` 原子持久化与 rebind/keep 模式）、`gui/formula_editor_widget.py`（行号、语法高亮、行内 `∿`/`ƒ` 胶囊标签与点击详情浮窗、拖拽蓝色插入游标、智能补全弹层、完整 `QLineEdit` API 兼容）、`gui/formula_resource_panel.py`（信号/变量/函数/模板四栏资源面板与 `待绑定` 重绑定入口）及 `gui/formula_dialog_v2.py`（1100×630 紧凑 62%/38% 深浅双主题双栏工作台、4 列试算卡片、`存为...` 模板/变量菜单，接入 `cli/v2_variables.VariableStore` 并通过 `gui/computed_expr.ComputedSignalDialog` 100% 兼容既有导出/右键/预设/工作区入口）。已完成 10 张设计稿（`01..10*.png`）与深浅双主题真实 GUI 离屏截图逐项对照验收（修复胶囊宽度、模板滚动裁切与脚本模式导入）。测试：`tests/test_n8_formula_editor.py` + `tests/test_export_formula.py` + `tests/test_plot_formula_actions.py` + `tests/test_v011_features.py`（18/18）及 `--selftest` / `--selftest-plot` 全通过。
  - **开发需求和视觉设计依据（实施 N8 前必须完整阅读）：** [`docs/tasks/formula_editor_redesign.md`](tasks/formula_editor_redesign.md)。该 Markdown 是经过多轮交互确认的带图原始需求，包含最终布局、交互流程、模板与变量扩展设计及第 8/9 节验收要求。
  - **图片阅读版：** [`docs/tasks/formula_editor_redesign.pdf`](tasks/formula_editor_redesign.pdf)，已嵌入全部 10 张效果图。Markdown 预览不显示图片时直接阅读 PDF，或从原始 PNG 文件独立核对。
  - **原始设计图：** 仓库 `docs/assets/formula-editor-redesign/` 内的 [浅色函数页](assets/formula-editor-redesign/01-functions-light.png)、[深色函数页](assets/formula-editor-redesign/02-functions-dark.png)、[信号页](assets/formula-editor-redesign/03-signals.png)、[拖拽](assets/formula-editor-redesign/04-drag-insert.png)、[引用详情](assets/formula-editor-redesign/05-signal-detail.png)、[智能补全](assets/formula-editor-redesign/06-autocomplete.png)、[保存模板](assets/formula-editor-redesign/07-save-template.png)、[模板库](assets/formula-editor-redesign/08-template-library.png)、[变量库](assets/formula-editor-redesign/09-variable-library.png)、[存为变量](assets/formula-editor-redesign/10-save-variable.png)。
  - **视觉验收：** 按 Markdown 中对应设计图实现各状态、控件层级、紧凑双栏比例、行内标签和双主题。开发前实际查看每张相关效果图，完成后使用真实 GUI 入口逐一对照截图，并验证拖拽、格式化、复用模板、计算变量和 DBC 重绑定等行为。
- [x] **N9 极简 Toolbox 插件骨架（依赖 N2–N7）。** 新增 `cli/toolbox_mapping.py`（实现 `mapping.json` v1.0 Schema/语义校验器、DBC 字节 SHA-256 指纹核验、`standard_value = sign * (phys * factor + offset)` 规范化、电流方向与 `review_required` 门禁、`<config_dir>/toolbox/mappings/<id>/mapping.json` 原子持久化及 `generate_mapping_draft` 草稿生成器）与 `cli/toolbox_service.py`（静态可信插件注册表、只读 `ToolboxDataContext` 复用共享 `PlotSession`/v2 原语、`invoke_toolbox` 64 KiB 预算与标准 `tables`/`charts`/`warnings`/`artifacts`/`jump` 返回，内置通用示例算子 `analysis.role_range` 及方向校验算子 `analysis.current_summary`），并接入 `cli/main.py`（`python -m cli toolbox list` / `toolbox run --request ...`）。测试：`tests/test_n9_toolbox.py`（通过 `toolbox_v1.schema.json` Draft 2020-12 校验、mV→V 与 `discharge_positive` 符号翻转、待复核拦截、未知插件拒绝及真实 CLI 一致性）。
- [x] **N10 v2 SKILL、MCP 及 Toolbox 统一适配（依赖 N7、N9）。** 扩展 `cli/mcp_server.py` 在 100% 兼容既有 5 个 v1 `blf_*` 工具的基础上新增全套 8 个 v2 原语（`inspect`/`filter`/`derive`/`aggregate`/`detect`/`render`/`export`/`run`）与 2 个 Toolbox 工具（`toolbox_list`/`toolbox_run`），全部直接复用共享 `cli/v2_service.py` 与 `cli/toolbox_service.py`、`structuredContent` 结构化返回及 v2 错误码映射；`render` 在 PNG ≤ 2 MiB 时于 MCP 内容块追加 `image/png` base64 块（JSON 元信息中不含 base64）。同步更新 `skills/fast-blf-analysis/SKILL.md` 与 `docs/AI_MCP_GUIDE.md` 固化 v2 与 Toolbox 低 Token 工作流及错误恢复。测试：`tests/test_n10_v2_mcp_skill.py` + `tests/test_ai_mcp_server.py` + `tests/test_ai_skill_doc.py` + `tests/test_n9_toolbox.py`（9/9 全通过）。
- [x] **B1 打包与阶段发版（依赖 N1–N10；打包后执行 N11 阶段门槛）。** 新增 `cli/entrypoint.py` 独立冻结态 CLI/MCP 入口，完善 `packaging/FastBLFConverter.spec`：将全部 `cli/`、`gui/formula_*.py` 模块登记至 `hiddenimports`，在同一 `onedir` `COLLECT` 中并行产出 windowed GUI（`FastBLFConverter`）与 console CLI/MCP（`fast-blf-cli`，排除 `PySide6`），随包携带 `skills/fast-blf-analysis/`、`docs/schemas/` 与 `docs/AI_MCP_GUIDE.md` 并在 macOS `Info.plist` 登记 `.fbc` 文档类型；保留 LGPLv3 `onedir` 与 `QtVirtualKeyboard` 排除，同时修复 `gui/computed_expr.py` 无 Qt 环境下导入守卫确保纯无头 CLI 零 PySide6 依赖。
- [x] **N11 阶段回归与交付门槛（阶段 B 首次执行，C/D 各次发布复用）。** 新增统一合成黄金门禁 `tests/test_n11_golden_gate.py`（单份黄金日志同时覆盖单帧尖峰、非均匀采样、同名信号、DBC 枚举与未知码 `null`、缺失输入、`STALE_CONTEXT`、双分离片段、`CLI == MCP == Toolbox` 数值与错误一致性、64 KiB 预算、打包 Spec 完整性与零 PySide6 独立入口校验）。阶段 B 全量回归通过：Rust 208/208、Pytest 198/198、Acceptance 56/56、`--selftest` & `--selftest-plot`、`THIRD_PARTY_NOTICES.md --check` 全通过。

阶段 B 是独立可发布节点，包含 N8 公式编辑器整体改版。当前仓库已有 v1 CLI/MCP/SKILL 实现，现有 `FastBLFConverter.spec` 尚未声明完整 CLI/技能包入口及资源；直接复用这些已有实现进行打包完善。版本号、Tag 及目标发布产物根据该阶段实际验收确定。

### 阶段 C：多源台架数据导入与 `.fbc` 工程会话

依赖阶段 A 的公共数据与时间语义，以及阶段 B 的可复用 Toolbox 上下文和稳定打包入口。新数据源纳入统一上下文、信号目录和绘图查询，承接既有帧缓存/Polars 计算/极值包络能力。涉及对外 `source`、信号身份、映射结构的扩展时，先更新版本化 [AI 接口规范](AI_INTERFACE_SPEC.md)、[Toolbox 规范](TOOLBOX_DEV.md) 和相关 Schema，并保留 BLF/INCA 与旧 DBC 工作区兼容性。

- [ ] **C1 外部数据统一导入与信号接入。**

  - 统一拖入与「+ 添加」入口，按文件后缀自动分流。继续支持原有 BLF/MDF/DAT、DBC、配置 JSON，并新增外部测量文件 Excel 多 Sheet（`.xlsx` 为首要支持格式）与含备注、空行、混合列、包裹字符等情况的 CSV，`.fbc` 路由由 C5 接通。
  - 左侧栏独立可折叠「台架 / 外部数据」分组，每个文件提供「改配方」「调偏移 Δt」快捷入口，显示加载或待配置状态和所选 Sheet、信号数量等必要信息。
  - 为文件、Sheet、列建立稳定来源身份，外部信号与 DBC 信号统一进入选择树、画布、公式、统计和 Toolbox，支持名称消歧、单位与真实数据来源提示。外部列不依赖 DBC，任意来源的可计算信号都可按统一时间轴组合。
  - 完整文件在内核中解析、按选列流式读取或转为缓存，GUI 仅使用目录、有限预览、统计与极值包络，AI 接口仅交付有界摘要或明确范围的子集文件。长文件不能因预览或者绘图导入大量 Python 列表。
  - **验收。** 混合拖入多个真实 BLF/DBC/Excel/CSV 测试文件，可按来源显示、勾选、缩放及查询，执行一次跨来源公式、精确统计和 Toolbox 样例。损坏/无有效列文件给出独立错误，其余已加载文件仍工作。原有文件类型和 DBC 拖入行为通过回归。

- [ ] **C2 单屏导入预览、清洗与时间列识别（依赖 C1）。**

  - 预览弹窗以单屏所见即所得为原则，表格仅显示前 50 个原始行（含顶部备注与表头），不随文件长度复制更多数据到 GUI。Excel 可切换 Sheet，初始自动选中数据最多的 Sheet（根据有效数据行数排序，同分沿原工作簿顺序），候选信息由内核取得。
  - 以底色区分备注/非数据行（灰）、表头（蓝）、成功时间戳（绿）、失败值（红），并有文本/标识对应颜色含义。支持右键某行设置表头，选择时间与需要导入的列、单位，预览实际清洗和解析结果。
  - 清洗选项采用易理解文案，例如去除包裹反引号、配对引号、首尾空格、空行/备注行以及常用日期格式预设。原始文本保留供比对；非法数值/时间明确显示失败并记录数量，用户只导入明确选中的列。实际文件按预览中同一规则执行。
  - 自动识别绝对时间列前先剥离常见包裹符；兼容常见日期时间、`YYYY/MM/DD`、紧凑无分隔日期时间串、Excel 1900/1904 日期序列与日内小数，Unix 时间戳（秒/毫秒/微秒）及 `Date + Time` 双列拼合。结合解析成功率和单调递增程度评分，附实际样例及识别格式。对数值或日期格式歧义的候选提示确认，避免把普通数值、相对秒误识别成有效绝对时间。
  - 仅含相对时间的文件保留真实采样步长并提示配置绝对起点或 Δt 对齐。明确墙钟/时区选择与 v2 原点的转换关系，延续 BLF 现有时间语义。
  - **验收。** 合成/脱敏固定样例覆盖带 BOM/注释/重复表头 CSV、多 Sheet Excel、各类时间格式、相对时间、歧义日期/单位及坏值。实际导入的表头、列、数值、单位、微秒级时间与预览一致，可校验黄金样本、解析成功率和失败计数。预览响应与原始总行数解耦。

- [ ] **C3 多源时间对齐与偏移（依赖 C1、C2，复用 N3/N5）。**

  - 支持绝对时间统一原点对齐、为每个外部文件独立手动输入 Δt、按电流突变沿自动建议其与 BLF/主测量源的偏移。统一以秒表示偏移量，正 Δt 表示外部时间戳向后移动；保存原始时间和派生时间映射，调整偏移不修改原始数据文件。
  - 自动对齐复用内核事件/斜率检测，使用用户选择或经 mapping 复核的电流信号。展示匹配突变沿、候选偏移与置信度，可预览并调整/撤销；多事件不唯一、极性不明、无重合时明确提示调整输入或手动选择，避免无依据自动套用。
  - 对齐后的信号用于波形、定位游标、跨源公式和统计。修改 Δt 时仅失效依赖的对齐、包络和公式缓存、按原生路径重算，避免重复解码未改变的文件。
  - **验收。** 使用已知绝对起点及正负偏移的跨来源合成序列验证对齐方向、游标时间、公式与统计一致；检测能够找到预设突变偏移，歧义与缺失分支可恢复，除时间映射外原数值与尖峰保留。

- [ ] **C4 可复用设备导入配方与 AI 协作（依赖 C2、C3）。**

  - 将设备导入规则持久化为可读、带版本的配方 JSON，包含适用数据类型/Sheet、编码与分隔设置、表头特征及位置、清洗规则、时间列或 Date+Time 拼合、格式/原点/单位、选择列与单位、时间偏移策略。以规范化表头特征及必要的来源类型匹配同一设备。原始文件路径和每次测量的绝对起点/最终 Δt 由本次会话保存，配方保存可复用的规则。
  - 导入时对唯一匹配的配方执行样例校验，符合表头、时间解析与所选列预期时直接导入；未匹配、多配方竞争或校验异常时打开 C2 预览供选择/修订。左侧「改配方」支持重新预览和应用。
  - 提供「导出前 20 行样例给 AI」按钮，输出本地/剪贴板可用的少量原始样例及 Sheet/表头/列信息，供用户交给 AI 生成规则，输出范围严格封顶 20 行并保留用户可见的导出入口。支持粘贴配方 JSON，校验版本、字段/类型、时间和选列语义，在预览中核对后应用。配方为声明式数据，禁止任意脚本、eval、外部数据执行。
  - **验收。** 首次配置一份设备文件并保存规则，重启后使用同设备的新文件命中并直接导入；表头变化、多候选配方、非法/超限 JSON、列缺失时正确提示。验证外部 AI 样例输出 ≤20 行，规范配方能够复现实测时间、列选择和单位。

- [ ] **C5 `.fbc` 工程会话文件（依赖 C1–C4、N4、N9）。**

  - 采用仓库已有应用图标及 `.fbc` 扩展名，文件内部为带版本号的轻量 JSON 工程清单。数据文件和 DBC 优先保存相对工程文件的路径，并保留必要的规范来源身份/文件信息、跨卷或不可相对化时的路径表示。保存规则与原始数据分离，不复制全量波形进 `.fbc`。
  - 工程保存范围包括所有已加载文件与 DBC 通道映射、对应外部文件的导入配方/Sheet/选择列/时间起点与偏移、mapping.json 内容快照及来源、用户定义公式/计算变量（含依赖、绑定和单位）、参考线、信号选择或可见性、泳道顺序/高度比例、视图模式、多标签布局、时间范围、游标位置及必要的视图设置。优先复用现有 `gui/presets.py` 和工作区快照序列化、`MainWindow` 配置收集与 `PreviewWorkspace` 公开状态接口，工程 schema 独立版本化，旧 `.json` 预设继续可用。
  - 提供新建工程、保存/另存为、打开及文件拖入入口。打开 `.fbc` 根据文件路径与数据身份恢复工程、先加载数据源及 DBC，再导入外部配方/对齐、映射与变量，最后恢复可视化状态。macOS 文档类型关联随包登记；Windows 绿色便携包兼容系统「打开方式」关联后双击 `.fbc`，遵守当前用户态免管理员权限的发布约束。
  - 路径失效时提示缺失文件与「重新定位文件」入口；按相对路径、用户重定位后的关联路径重新校验源身份/DBC 指纹，允许逐个补齐或继续其余可用部分。待定位信号/变量显示相应状态，修复后更新引用/保存工程。无效 schema、文件损坏或取消操作提示可恢复原因，现有打开的工程不被破坏。
  - **验收。** 混合 BLF、DBC、Excel、CSV 的工作区保存后重启，通过打开、拖入与双击重新还原，逐项比较信号、配方/Δt、mapping、公式/变量、参考线、标签页、泳道比例、视图、时间窗及游标。移动整个工程相对目录后恢复；模拟单个源文件失效并手动重定位，再保存重启验证。旧预设和原工作区恢复回归通过，工程文件不含波形大数组并经 JSON schema 校验。

**阶段 C 门槛。** 先对导入配方、时间轴/数据源和工程 schema 设计做版本化接口登记，所有新入口按模块化约定独立开发。真实多源流程、合法/坏输入和跨源原语完整验证后执行 N11 阶段回归，再决定后续发布。

### 专项 UI 体验修复（U1–U5，本轮优先穿插完成）

- [x] **U1 Windows 界面显示效果优化。** 新增 `gui/platform_polish.py` 并注册至 `packaging/FastBLFConverter.spec`，接入 `gui/main.py`、`gui/theme_loader.py`、`gui/plot_selected_list.py` 与 `gui/plot_view.py`：Windows 启用 `HighDpiScaleFactorRoundingPolicy.PassThrough`（125%/150%/175% 缩放清晰）、DWM 深/浅色标题栏与 Win11 标题栏/边框底色融合（含全局事件过滤器与主题切换即时刷新）、Segoe UI Variable / Segoe UI + Microsoft YaHei UI 与 Cascadia Mono / Consolas 字体栈及 DirectWrite `PreferVerticalHinting`、全量 Fusion `QPalette` 同步与 Windows 精修 QSS overlay（菜单/下拉/滚动条/字重），同时保持 macOS 原生观感。单测 `tests/test_u1_windows_polish.py`（7/7），回归 `sol-u1-windows-polish/run-cvsssvp5` 全通过。
- [x] **U2 图例「信号名 / Y 值」两列列宽可调。** 在 `gui/plot_selected_panel.py` 表头新增可拖拽分隔句柄 `_LegendColResizeHandle`（悬停高亮 + `SplitHCursor`），支持自由调节「信号名」与「Y 值」列宽（安全夹紧、双击复位默认、宽度持久化到 `ui_prefs.v1`），并在 `gui/plot_selected_list.py` 委托绘制中严格对齐自定义列宽。单测 `tests/test_u2_legend_columns.py`，回归 `sol-u2-legend-cols/run-mkvg85ep` 全通过。
- [x] **U3 弹出窗口均支持调整大小。** 在 `gui/platform_polish.py` 新增 `FramelessResizeController`（八方向边缘缩放 + 右下角可视手柄 `_CornerResizeGrip`），解除 `ViewRefFloatingWindow`、`CurveStylePopover`、`ViewStylePopover`、`AboutDialog`、`ExportProgressDialog` 等弹出窗与对话框的宽高锁定，记忆用户调宽/调高尺寸并启用 `setSizeGripEnabled(True)`。单测 `tests/test_u3_resizable_popups.py`，回归 `sol-u3-resizable-popups/run-776kzzqf` 全通过。
- [x] **U4 信号标签折叠按钮图标修复。** 在 `gui/icons.py` 补齐 `"chevron-up"`、`"more-v"`、`"check-all"`、`"clear"` 矢量图标绘制分支，并完善 `SignalChipStrip` 展开/折叠双态提示（“收起信号标签栏”/“展开信号标签栏”），彻底解决展开时折叠按钮为空白正方形的问题。单测 `tests/test_u4_signal_chip_collapse_icon.py`，回归 `sol-u4-chip-icon/run-411649l9` 全通过。
- [x] **U5 实时读数面板支持独立弹出与全列可调列宽。** 为 `LiveReadoutPanel` 新增独立弹出按钮与浮动模式（复用可缩放置顶 `ViewRefFloatingWindow`，关闭自动回到底部并释放画布底部高度，`PreviewWorkspace` 与 `LanePopupWindow` 均支持），关闭末列强制拉伸并增加列分隔边框，全部 7 列均可自由拖动调宽、双击自适应并持久化至 `ui_prefs.v1`。单测 `tests/test_u5_live_readouts.py`，回归 `sol-u5-live-readouts/run-frtl8eoe` 全通过。

### 延后项（下阶段专项，本轮不实施）

- [ ] **R1 大文件模块化瘦身（下个阶段单独处理，本次不着急做）。** 对 `gui/plot_view.py`（当前约 10,900 行）和 `gui/main.py`（当前约 10,100 行）进行结构性拆分，将高频修改的功能模块抽离为独立子模块，将两文件体积逐步压至 **2000～3000 行左右**。

### 阶段 D：按需扩展（后续迭代）

- [ ] **D1 电池包 Toolbox 独立二开（依赖 N9、N10，涉及外部台架数据时依赖 C 阶段）。** 按可信插件协议独立增加分层规则工步分类（兼容路谱）、充放电统计与趋势图、DCR、慢充 dQ/dV 分析等算子。先为每种业务指标定义标准角色、单位、电流方向、条件/窗口、数据处理和黄金结果，再接 GUI 与 CLI/MCP。所有重计算保留在 Rust/Polars 内核，支持精准子集 Parquet 交接，遵循 Toolbox 求值与波形跳转协议。具体规则及界面在启动相应任务时另行细化并验收。
- [ ] 按选定业务范围执行 N11 阶段回归，验证变量与项目持久化、跨来源分析及插件结果；单独核对 UI 手感和专业指标后发布。

### 执行约束

每个切片遵守 [CODING_AGENT.md](CODING_AGENT.md) 的模块拆分、真实入口验证和独立提交要求。计算逻辑与数据处理复用 Rust/Polars 核心能力，公式、条件和配方采用声明式安全语义，CLI/MCP/GUI 共用底层契约与公开接口。核心计算、渲染性能、输出限额和原有工作区/CLI 行为在每个阶段均需回归验证。历史 0–4 阶段保留在下方供追溯。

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

## 第三阶段：UI 交互重设计与新增实用功能（9 项，已完成）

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

## 第四阶段：面向 AI Agent 的低 Token 分析接口与配套（已完成）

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

第 0–4 阶段已全部验收并推送至 `origin/main`。下一版本阶段 A 已完成 **N1 安全升级与兼容基线**（`sol-n1-security/run-yt_seaxb` 全量通过）。下一步：完成专项 UI 体验修复 U1–U5，随后按阶段 A（N2–N7）→ 阶段 B（N8–N11、B1）→ 阶段 C（C1–C5）→ 阶段 D（D1）持续推进；`plot_view.py`/`main.py` 瘦身（R1）留待下个阶段单独处理。
