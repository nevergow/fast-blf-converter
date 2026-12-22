# Fast BLF Converter Toolbox 二次开发规范

**契约版本 1.0 · 下一版本开发基线 · 待实施。** 本文定义标准角色、DBC 映射文件和可被 GUI、CLI 与 MCP 共同调用的算子协议。阶段 B 落地标准角色、映射、插件接口与最简示例，具体电池分析界面及业务算子在 Roadmap 阶段 D 分别实施。阶段 C 引入 Excel/CSV 外部信号时，先扩展数据来源身份、映射绑定及上下文协议，再复用同一算子服务。

关联 [AI 接口规范 v2](AI_INTERFACE_SPEC.md)、[内核接口](INTERFACE.md)、[模块化架构约定](CODING_AGENT.md)、[公式编辑器与计算变量](tasks/formula_editor_redesign.md) 与 [Roadmap](ROADMAP.md)。正式机器可读约束参见 [Toolbox JSON Schema v1](schemas/toolbox_v1.schema.json)（Draft 2020-12）中的 `Mapping`、`Plugin`、`Input`、`Result` 四个定义。

## 1. 模块职责与执行方式

Toolbox 由三个职责组成：标准角色解析与单位规范化、独立的纯计算算子、结果展示适配。Rust / Polars 原语与现有计算信号引擎负责实际数值处理。GUI Toolbox、CLI、MCP 通过同一算子注册表与统一 `invoke` 服务调用算子，接收相同的结构化结果及错误码。上下文、表格、图表和时间跳转协议与 `MainWindow`、`PreviewWorkspace`、画布完全解耦。

- 公共算子为预先安装并由宿主登记的可信实现，有明确 ID 与元信息。JSON 请求、公式、mapping 或模型生成参数仅能选择已登记算子和白名单 AST，禁止任意代码执行、动态脚本、任意模块导入、Shell 或自行注入 GUI 回调。
- 原始样本和大表保留在 Rust/Polars及工作目录，算子之间通过上下文句柄与声明式原语调用共享数据。默认返回受限的 JSON 表格和图表规范，深度建模使用 Parquet 子集。
- 新增逻辑放单一职责子模块，GUI 只装配面板、转发调用、渲染与时间跳转。禁止直接读取或写入主窗口、画布和原生会话私有状态。新增 GUI 模块按 `CODING_AGENT.md` 同步双模式导入及 PyInstaller hiddenimports。CLI/MCP 加载算子接口时无需启动 Qt 窗口。
- 同一组绑定、参数、源上下文及窗口的算子结果，在 GUI、CLI 和 MCP 上保持相同业务结构与数值。错误码遵循 AI 接口规范，参数、Schema 及绑定发生错误时阻止计算并给出明确修复入口。

## 2. 标准信号角色与单位

角色是计算语义标识，通过 mapping 将当前项目的实际 DBC 信号绑定到该角色。核心使用物理量，原始 DBC 的 factor/offset 已由解码器应用，mapping 仅对解码后的物理量追加单位/方向换算。

| 标准角色 | 标准单位 | 含义与约束 |
| --- | --- | --- |
| `pack_voltage` | V | 电池包总电压 |
| `pack_current` | A | 电池包电流，标准方向为充电为正、放电为负 |
| `pack_power` | W | 有符号电池包电功率，同一方向约定。可通过已声明的 `pack_voltage * pack_current` 计算，但需沿用映射后的同步时序 |
| `soc` | % | 荷电状态，统一百分数口径；源为 0..1 时乘 100，不能再次应用已由 DBC 解码完成的缩放 |
| `pack_mode` | enum | DBC 枚举原始码与可读标签同时保留，未知码 label 为 `null`。跨 DBC 状态名称有差异时需人工确认等价状态 |
| `max_cell_temp` | ℃ (`°C`) | 最高单体温度 |
| `min_cell_temp` | ℃ (`°C`) | 最低单体温度 |
| `max_cell_voltage` | V | 最高单体电压 |
| `min_cell_voltage` | V | 最低单体电压 |
| `cell_voltages` | V | 多个单体电压的有序信号集合，`element_index` 唯一并按实际单体编号排序 |

上表的温度单位 JSON 规范字符串为 `°C`，UI 可显示 `℃`。基本角色可以在未来次版本扩展，需登记标准单位、含义、数值类型、单/多值约束及兼容规则。单值角色在同一映射上下文只能有一个有效绑定。每个多值成员使用完整规范 key 和明确 index，避免跨报文同名信号混淆。

### 2.1 电流方向与规范化公式

唯一标准电流方向为 `charge_positive`。来源 DBC 若使用放电为正（`discharge_positive`），mapping 中 `sign=-1`。对所有数值角色统一采用：

```text
standard_value = sign * (decoded_physical_value * factor + offset)
```

`factor` 非零且有限、`offset` 有限，`sign` 只取 ±1。通常只有 `pack_current` 及带符号方向的 `pack_power` 允许负号，其他角色应为 +1。DBC 物理解码阶段已进行的缩放不能被重复叠加。单位换算例：mV→V 的 `factor=0.001`；kW→W 的 `factor=1000`；K→℃ 的 `factor=1, offset=-273.15`；下游能量积分以秒为时间基准。

`source_current_direction` 明确标注 `charge_positive`、`discharge_positive` 或 `unknown`。只凭电流值的正负、名称或一次波形无法判定真实方向时，必须保留 `unknown`、`review_required=true` 与原因。人工结合车辆定义、充放电状态/功率关系核对再确认 `sign`。依赖方向的算子在方向或绑定待复核时返回 `BAD_ARGS` 与待复核项，避免错误累计能量。直接功率信号的充放方向也须同样核实。枚举角色使用 DBC 标签与原始码语义，mapping 因子为 1、偏移 0、符号 +1。

## 3. mapping.json 文件规范

### 3.1 身份和持久化

`mapping.json` 按 DBC 配置保存到 `presets.config_dir()` 下独立目录，例如 `toolbox/mappings/<mapping-id>/mapping.json`，避开已有整套工作区配置 `*.json` 的根目录扫描。采用 UTF-8、版本化结构及原子写入。可作为分享的独立文件被宿主显式导入。也可由外部 AI 在用户工作目录下生成，再通过同一校验接口加载。

- `dbc_fingerprints` 逐通道保存原始 DBC 文件字节的 SHA-256（小写十六进制），路径为可选定位信息。通道+内容指纹为绑定作用域，文件移动且内容不变时可继续复用。内容指纹变化或通道重新分配时，标记受影响映射待确认，而非按名称自动借用旧规则。
- `bindings` 记录规范 `signal_key`（遵守 `signal_keys.rs` 完整帧 ID 重名规则）、`source_name`、`frame_id`、`role`、`source_unit`、标准 `unit`、`factor/offset/sign`、方向、AI `confidence`、`review_required` 及原因；多值角色带 `element_index`。
- 信号 key、原名、通道、报文 ID、单位与当前实际目录二次核对。缺失、重名、单位换算未知、指纹不匹配、角色冲突、方向不明进入待绑定/复核状态。已确认的映射记录不被未经确认的 AI 修订覆写。下游调用校验其必需角色与质量状态。
- 映射文件仅描述数据身份及变换；不存放脚本、执行命令、任意函数或未审查的路径执行权限。映射值基于版本化 Schema 校验，并校验跨字段一致性。

以下为最小多角色示例。路径和 SHA-256 为示意值，`confidence` 表示模型或映射器对角色识别的估计，人工复核状态独立于置信度。

```json
{
  "schema_version":"1.0",
  "dbc_fingerprints":[{"channel":1,"sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","path":"/data/bms.dbc"}],
  "canonical_current_direction":"charge_positive",
  "bindings":[
    {"signal_key":"ch1/BMS/PackVolt_mV","source_name":"PackVolt_mV","frame_id":"0x180","role":"pack_voltage","source_unit":"mV","unit":"V","factor":0.001,"offset":0,"sign":1,"confidence":0.99,"review_required":false},
    {"signal_key":"ch1/BMS/PackCurrent","source_name":"PackCurrent","frame_id":"0x180","role":"pack_current","source_unit":"A","unit":"A","factor":1,"offset":0,"sign":-1,"source_current_direction":"discharge_positive","confidence":0.9,"review_required":true,"review_reason":"核对充放电方向后确认符号"},
    {"signal_key":"ch1/BMS/SOC","source_name":"SOC","frame_id":"0x180","role":"soc","source_unit":"%","unit":"%","factor":1,"offset":0,"sign":1,"confidence":0.98,"review_required":false},
    {"signal_key":"ch1/Cells1/Cell_V_01","source_name":"Cell_V_01","frame_id":"0x201","role":"cell_voltages","source_unit":"V","unit":"V","factor":1,"offset":0,"sign":1,"element_index":1,"confidence":0.97,"review_required":false},
    {"signal_key":"ch1/Cells1/Cell_V_02","source_name":"Cell_V_02","frame_id":"0x201","role":"cell_voltages","source_unit":"V","unit":"V","factor":1,"offset":0,"sign":1,"element_index":2,"confidence":0.97,"review_required":false}
  ]
}
```

### 3.2 外部 AI 生成与修订流程

1. `inspect` 获取该测量和 DBC 的概览，利用数字骨架目录找到候选单体电压/温度组。
2. 使用 `--query` / `--regex` / `--glob` / `--message` 与 `--has-data` 定位信号，明确选用 `--fields name,unit,message,frame_id,comment,enum_values` 查询所需元数据，使用分页处理全部所需候选。
3. 以真实规范 key、通道、原名与单位写入 mapping。通过本地文件计算 DBC SHA-256，填写候选角色、变换系数与偏移、方向、AI 置信度和需要人工审核的项。`inspect` 的候选和折叠模板用于识别，不直接作为实际角色信号绑定。
4. 通过 `aggregate`、`detect` 或 `render` 对少量候选按时间窗核对数值范围、状态变化及物理关系。电流方向尤其需要明确 DBC 定义或人工确认，视觉不能替代确认。
5. 将生成或修订的 `mapping.json` 交由统一 `Mapping` schema 与语义校验器检查，展示差异和待复核项。保存后作为特定 DBC 配置的已校验映射复用。更换 DBC 后重新验证不匹配项，再运行需要其角色的算子。

## 4. 插件（算子）协议

### 4.1 元信息与登记

插件必须提供静态、可验证的元数据，宿主通过 ID 绑定到可信算子实现。`parameter_schema` 使用 JSON Schema Draft 2020-12，定义参数类型、大小限制、默认值、必要项及描述。宿主按该 schema 校验实际 parameters，语义校验在共享计算服务完成。

以下为通用信号统计算子示意，不代表已实现的业务插件。

```json
{
  "schema_version":"1.0",
  "id":"analysis.role_range",
  "name":"标准角色范围统计",
  "description":"对所选时间窗的标准化电压计算范围与平均值",
  "required_roles":["pack_voltage"],
  "parameter_schema":{
    "$schema":"https://json-schema.org/draft/2020-12/schema",
    "type":"object",
    "properties":{"include_mean":{"type":"boolean","default":true}},
    "additionalProperties":false
  },
  "supports_waveform_jump":true
}
```

插件实现以独立单元登记，供 CLI、MCP 与 GUI 共用。宿主初始化时只加载明确登记且可审计的实施模块，禁止按模型传入的任意路径或模块名加载代码。新算子先定义参数/结果/依赖与测试，再接展示层。

### 4.2 纯计算输入与输出

建议共享服务的类型接口按如下语义设计，具体 Rust/Python 类型命名在实施时与现有内核调用对齐。

```text
invoke(plugin_id, input: ToolboxInput) -> Result<ToolboxResult, ApiError>
calculate(normalized_context: DataContext, parameters: TypedParameters)
    -> Result<ToolboxResult, ApiError>
```

外部 `ToolboxInput` 包含 `schema_version`、已登记 `plugin_id`、AI v2 格式的 `context_ref`、经验证的 `mapping` 和 `parameters`，见 `$defs/Input`。服务解析上下文和必要角色，构造只读 `DataContext`。它携带源身份、选区及标准角色的类型、单位、数值访问句柄与规范化规则，可调用 filter/derive/aggregate/detect/render/export 等共享原语。计算函数只能通过这个稳定接口获取数据，避免直接操作窗口、画布或 `PlotSession/SessionInner` 私有状态。

| 数据 | 约束 |
| --- | --- |
| `tables` | 最多 8 张；列定义含 id、名称、单位、number/string/boolean 类型，行元素与列顺序及类型一致，可为 `null`；每表默认最多返回 50 行、硬上限 200，含 `total_rows,truncated` |
| `charts` | 最多 8 张；`line/scatter/bar/envelope` 声明式图表规格，含标题、横纵轴名称和单位、最多 16 条序列；每序列默认 ≤80 点、硬上限 200，包络点应包含 min/max 并保留尖峰 |
| `warnings` | 至多 10 条，报告映射/数据质量提示 |
| `artifacts` | 受限文件清单，路径、MIME、字节数、可选行数。大数据产物使用 Parquet 子集，复用 `export`，文件默认为调用者授权工作目录 |

总 compact JSON 上限与 AI v2 一致为 64 KiB。按表行、序列和图表限制裁剪展示，保留明确截断标识；计算始终基于完整选区。需要更多明细时按更小范围重算或导出文件，不能隐式丢弃参与计算的数据。表格数值来自精算，图表降采样值仅用于可视化。

结果示例：

```json
{
  "schema_version":"1.0",
  "tables":[{"id":"range","name":"电压统计","columns":[{"id":"metric","name":"统计项","unit":"","type":"string"},{"id":"value","name":"电压","unit":"V","type":"number"}],"rows":[{"cells":["Maximum",403.2],"jump":{"start":14.9,"end":15.1,"signals":["ch1/BMS/PackVolt_mV"]}},{"cells":["Mean",398.5]}],"total_rows":2,"truncated":false}],
  "charts":[{"id":"voltage","title":"电压范围","kind":"envelope","x_label":"时间","x_unit":"s","y_label":"电压","y_unit":"V","series":[{"name":"pack_voltage","points":[{"x":15,"y":402.1,"min":401,"max":403.2,"jump":{"start":14.9,"end":15.1,"signals":["ch1/BMS/PackVolt_mV"]}}]}],"truncated":false}],
  "warnings":[],"artifacts":[]
}
```

### 4.3 可选波形跳转回调

`supports_waveform_jump=true` 时，表格行和图表事件点可以附加 `jump` 对象，包含源相对秒的 `start,end` 与可选实际信号 key 列表。时间区间必须与同一源上下文对应。GUI 适配负责把点击事件转成 Qt Signal 或统一的波形导航公开接口调用，定位主波形时间窗口及相应信号，可复用当前共享会话。用户未点击时纯计算结果不会主动切换视图。

CLI / MCP 返回同一 `jump` 数据，调用方可将区间继续用于 filter、render 或其他分析，不需要 GUI。与上下文不匹配或过期的跳转提示用户刷新，禁止由插件直接操作主窗口。

## 5. CLI、MCP、GUI 接入方式

以下为待实施入口，全部由同一服务注册算子和校验映射：

| 入口 | 调用方式 |
| --- | --- |
| GUI Toolbox | 按元信息列出可用算子和参数控件，检查 `required_roles`，用户确认后调用 `invoke`，渲染标准表格/图表 JSON |
| CLI | `python -m cli toolbox list` 查看登记 ID/元信息，`python -m cli toolbox run --request request.json` 传入 `$defs/Input`，返回标准 Result / 公共错误 |
| MCP | 暴露 `toolbox_list` 和 `toolbox_run`，输入/输出 Schema 同 CLI；Toolbox 插件的具体 parameter_schema 经元信息发现 |

Toolbox 可以先独立作为 headless 接口实施、测试后再接 GUI 面板。变量和命名表达式使用既有 `ComputedSignalSpec` 的后续版本，不为 Toolbox 另建公式语言。跨入口、映射修订、导出与波形导航的用法文档在相应实现验收时补齐。

## 6. 下一版本验收要求

| 场景 | 通过标准 |
| --- | --- |
| mapping 导入与持久化 | 合法 Schema 可保存恢复，DBC 内容变化、重名、缺失、非法系数或冲突角色明确待复核或报错 |
| 统一单位和电流方向 | 合成电压、电流、功率、温度和 SOC 黄金序列换算一致，反向电流可正确翻转，未知方向阻止方向相关计算 |
| 角色集合 | 同角色单值/多值约束、单体编号顺序、跨报文身份及 DBC 枚举转换正确 |
| 纯算子 | 无 Qt 窗口环境可测试，复用共享核心，参数 Schema 验证和错误码与 AI 接口一致 |
| 结果及跳转 | 表格/图表符合 Schema，空值与分组结果准确；用户点击可正确跳实际波形，CLI/MCP 同时保留跳转元信息 |
| 资源边界 | 限额、分页、文件交接与公共 v2 契约一致，不传出全量原始样本，不接受任意代码执行 |
| 三入口一致性 | 同一映射、上下文和参数的算子调用得到相同的业务结果及错误，用户当前 GUI 编排与已发布功能通过回归 |

先实现标准角色、mapping 校验及共用算子协议，使用合成数据与一个通用测试算子完成端到端验证。具体电池业务 UI 与业务算法随后在独立需求中定义。

## 7. 阶段 C 外部数据源兼容说明

当通过台架 Excel/CSV 导入外部信号（规范 key 形如 `ext/<source_id>/<col_slug>`）时，Toolbox `mapping.json` 可直接将标准角色绑定到对应外部信号 key（无需 DBC），继续遵循 `standard_value = sign * (decoded_physical_value * factor + offset)`、`charge_positive` 方向约定与人工复核门禁；其时间轴由共享会话按 `origin_unix_s` 与 `time_offset_s` 统一对齐后进入纯计算算子。
