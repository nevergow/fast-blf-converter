# Fast BLF Converter 对外分析接口规范（AI / CLI / MCP）

**契约版本 2.0 · 下一版本开发基线 · 待实施。** 本规范定义后续公开分析接口、交接文件和验收口径。现有 CLI 已发布或已验收的 1.0 接口继续适用，实施进度以 [ROADMAP](ROADMAP.md) 为准。

关联 [内核接口契约](INTERFACE.md)、[Toolbox 二次开发规范](TOOLBOX_DEV.md)、[架构规范](CODING_AGENT.md) 及 [公式编辑器改版需求](tasks/formula_editor_redesign.md)。机器可读契约为 [AI JSON Schema v2](schemas/ai_interface_v2.schema.json)，采用 JSON Schema Draft 2020-12。文中 8 组输入与输出示例为合成示意数据，供契约测试使用。

## 1. 架构与安全铁律

1. **重计算在 Rust / Polars 内核完成。** 原始 BLF/INCA 解码、时间对齐、向量化公式、事件检测、聚合、降采样、子集导出均复用内核、帧缓存及现有金字塔。在上层只交换受限 JSON、上下文引用、图片与文件元信息。dQ/dV 等外部深度建模的交接方式为指定信号和时间窗的 Parquet 子集。
2. **公式与条件采用严格白名单 AST。** 禁止 `eval`、`exec`、任意 Python/Rust/Shell 脚本、动态导入、任意属性访问和任意函数调用。人类可读公式经限制语法解析并转换为 AST，内核再独立校验节点、类型、参数、依赖关系及资源上限。
3. **安全依赖基线。** Rust 使用 `serde_json` 时，直接依赖约束和实际 `Cargo.lock` 中所有解析出的版本均须 ≥ `1.0.157`，对应 RawValue 验证和深层输入栈溢出相关修复。审计依据为 [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649.html) 与 [RUSTSEC-2026-0650](https://rustsec.org/advisories/RUSTSEC-2026-0650.html)。目前 `crates/fast_blf_core/Cargo.toml` 为 `serde_json = "1"`，锁文件为 `1.0.154`，下一版本先升级依赖并复核 `cargo tree` / `cargo audit`，本次仅确立规范。
4. **统一语义出口。** CLI、MCP Server、GUI Toolbox 共用同一套原语服务与计算实现。CLI 负责参数/JSON 转换，MCP 负责协议适配，GUI 负责交互与呈现。所有入口使用同一契约验证、数据上下文、错误映射和输出限额。核心计算采用接收数据上下文与声明式参数的纯函数或可测试算子。文件读写、缓存生命周期和渲染由明确的服务负责。
5. 遵循 `CODING_AGENT.md` 的模块边界。Rust 原语在 `plot_session/`、`computed`、`exporter/` 相应独立职责模块内扩展，`mod.rs`、`lib.rs` 仅保留装配和 PyO3 路由。GUI 新功能拆成独立模块，通过公开数据结构、信号/槽与主窗口通信，新增模块同步登记 PyInstaller。CLI 核心可无 Qt import、无窗口运行，同级导入沿用项目约定。

## 2. v2 公共契约

### 2.1 入口、版本与 Schema

| 原语 | 请求 Schema `$defs` | 响应 Schema `$defs` | 当前实现基础 |
| --- | --- | --- | --- |
| `inspect` | `InspectRequest` | `InspectResponse` | `cli/cmd_inspect.py`、`core.scan`、`SignalQuery` |
| `filter` | `FilterRequest` | `FilterResponse` | `PlotSession` 时间窗读取与条件 AST，待组合 |
| `derive` | `DeriveRequest` | `DeriveResponse` | `ComputedSignalSpec`、`computed.rs`、`cli/cmd_stats.py` 的 `eval` |
| `aggregate` | `AggregateRequest` | `AggregateResponse` | `PlotSession.window_stats`，`cli/cmd_stats.py` |
| `detect` | `DetectRequest` | `DetectResponse` | `PlotSession.find_events`，`cli/cmd_events.py` |
| `render` | `RenderRequest` | `RenderResponse` | `PlotSession.view_keys`、现有 min/max 金字塔、报告/画布绘制约定 |
| `export` | `ExportRequest` | `ExportResponse` | `cli/cmd_slice.py`、`export-report`、Rust 导出和离线 HTML |
| `run` (`pipeline` 是别名) | `RunRequest` | `RunResponse` | 新增同一会话中的管线编排 |

Schema 文件中的 `$defs/Request` 与 `$defs/Response` 分别校验全部请求和响应。每个原语的 Request/Response 均为完整 JSON Schema，引用共享类型。响应包含成功和结构化错误两类。JSON Schema 校验后还须按本文执行跨字段、函数签名、信号目录、数据权限及预算的语义校验。

现有 `python -m cli inspect|stats|eval|find-events|slice|export-report` 的无版本参数调用沿用 v1.0。新契约使用明确的 `--schema-version 2.0` 选择，新增原语默认使用 v2.0。迁移期间保留 v1 默认行为及兼容测试，禁止自动改变旧公式与数据字段含义。后续移除或更改默认版本须在 Roadmap 中独立确认。

v2 计划支持 `python -m cli <command> --schema-version 2.0 --request request.json`（`--request -` 从 stdin 读）。也可通过同语义参数构造 JSON，标志与原语参数逐一映射。两种输入方式互斥，CLI 子命令必须支持 `--help`。参数解析所得对象、MCP 输入及 GUI 请求均由同一服务验证。`run` 可接受完整 JSON DSL，`pipeline` 归一为 `run`。目标入口尚需按第 12 节实施。

### 2.2 上下文、信号与时间

每条请求包含 `schema_version`, `command`, `context`, `params`，可选 `workspace`。`context` 二选一：

- `source` 包含 `blf_paths` 与 `dbc_by_channel`，沿用现有内核配置命名。BLF / MDF / DAT 均按内核能力识别。通道绑定使用字符串通道号作为 JSON key，MDF 虚拟通道及内嵌目录由内核提供，MDF 无需强制传入 DBC；BLF 信号求值需要可用 DBC。
- `ref` 为前序 `filter` 或 `derive` 返回的 `{id,path}` 上下文引用。其指向本地版本化 manifest，内容包含源文件与 DBC 身份、选择范围、对齐和派生定义及必要的分片路径。manifest 保存在 `workspace`，缺省位置为当前工作目录的 `.fblf-ai/`，仅产生交接文件的操作创建目录。单次 CLI 退出后的引用仍可使用，MCP/GUI 会话可以同时缓存内存状态。源文件、DBC 或引用版本变化使旧结果失效并返回 `STALE_CONTEXT`，避免读到旧缓存。

manifest 的磁盘格式见 `$defs/ContextManifest`，包含源配置、`source_identity`、时间原点、有效窗口、完整片段文件及派生定义与 key 映射。`source_identity` 复用原生 `frame_cache::compute_cache_key`（源绝对路径、大小、修改时间、DBC 内容及缓存版本），加载前重新验证。`segments` 为 `null` 时使用上下文窗口；非空时引用本地 `application/x-ndjson` 文件，每行一个 `$defs/SelectionWindow`，空文件表示零命中。片段文件原子写入、不进入普通 JSON 包络。manifest 记录可重建计算的定义；帧缓存或派生缓存被清理时，源身份一致即可重算。

`context.window` 可选，进一步限制当前上下文的范围。`derived` 计算出的信号也是当前目录中的独立信号，可在后续请求中使用其稳定 `calc/…` key。原始信号使用 `ch<channel>/<message>/<signal>` 规范 key，报文重名时遵守 `plot_session/signal_keys.rs` 的 `@<完整帧ID>` 区分规则。只有名称唯一且能解析时允许短名，重名返回候选 key 与错误。通配符只用于明确允许的选择器与跨列聚合，按稳定 key 排序并去重。派生变量的引用、跨 DBC 复用与保存遵循公式编辑器需求第 9 节，模板仅序列化公式定义，不引入另一套计算引擎。

输入窗口 `time_format` 支持 `relative_s`（默认）、`relative_ms`、`unix_s` 和 `absolute`。前三者 `start/end` 为数字；`absolute` 接受日志墙钟时间 `YYYY-MM-DD HH:MM:SS[.ffffff]`，明确时区的 RFC3339 先转为 epoch。既有 BLF 墙钟按 `INTERFACE.md` 口径解释。若测量没有绝对时间基准，绝对时间输入返回 `BAD_ARGS`。未给起止时使用当前上下文边界。反向、非法或非有限窗口返回 `BAD_ARGS`。输出时间统一为本次源集合最早有效时间起算的相对秒，`origin.unix_s` 在具有墙钟基准时给出 epoch，未知时为 `null` 且 `has_wall_clock=false`。`duration` 一律为真实秒，时间与数值计算在内核完成。v1 现有 `time_format` 输出保持原语义。

原始输入窗口使用包含两端的查询口径，`filter` 的命中片段采用 `[start,end)`，最终端点确有命中时设置 `end_inclusive=true`。相邻片段合并，只有单点真值时可产生零时长片段。这样边界样本只计一次，`duration=end-start`，不会为最后一个样本臆造持续时间。任何后续窗口与既有上下文求交，重采样、滚动窗口和积分不得跨越两个互不相连的片段。

### 2.3 响应和资源上限

成功包络保留现有 `ok`、`schema_version`、`command`，v2 的结果放在 `data` 内，并附 `origin`、`total_matched`、`returned`、`truncated`、`warnings`。`total_matched`/`returned` 对应原语的逻辑主列表，见各节。所有外发浮点数必须为有限 JSON 数字或 `null`，禁止 `NaN` / `Infinity`。默认 compact JSON 单行 UTF-8，`--pretty` 为本地阅读选项。stdout 仅输出该 JSON，进度及诊断通过 stderr。`--help` 输出人类可读帮助并正常退出。

| 限额 | v2 规格 |
| --- | --- |
| 单次请求 / 响应 | 请求 128 KiB，压缩前 UTF-8 compact JSON 响应 64 KiB。`--pretty` 不改变逻辑条目限制。 |
| AST | 最大深度 32、总节点 1024，每个文本字段及函数参数长度受 Schema/资源校验控制。 |
| 输入 | 每次 ≤32 文件、≤64 DBC 绑定。全目录元数据在内核处理，外发仅受限目录。 |
| 分析 | 单次显式信号选择 ≤32，AST 展开后实际依赖 ≤256，生成信号 ≤32。 |
| 列表 | `inspect` 默认 30 项、`filter/aggregate/detect` 默认 50 项，硬上限 200 项，支持分页。 |
| 绘图和导出 | 见各原语硬上限。聚合内存和分片遵循现有预算配置，先估算再分块，预算不足返回错误。 |
| 管线 | 最大 16 步，总响应仍受单包上限约束。 |

超出可分页结果的条数或字节预算时先保留完整条目并返回准确的 `total_matched`、实际 `returned`、`truncated:true`。计数按内核完整结果计算，下一页 `offset` 增加已返回的该主列表条目数。各条目内部超过枚举等独立上限时单独标记，并使总体 `truncated=true`。分页或文件交接由调用方选择。非分页原语若无法安全满足请求及硬限额，返回 `LIMIT_EXCEEDED`，给出实际限制及缩小范围的建议，避免无声裁切任何参与求值的数据。上下文引用指向完整结果，截断的展示列表不能用来推断未返回区域。warnings 最多 10 条短文本。

### 2.4 稳定错误模型

公共错误包保持 `{ "ok": false, "schema_version": "2.0", "command": "filter", "error": {"code": "BAD_ARGS", "message": "…", "details": {…} } }`。未知命令的 `command` 可为 `null`。所有原语均适用公共错误，后文列出各自重点错误。CLI 退出码延续 `cli/schema.py` 的现值并增加以下目标映射，MCP 与 Toolbox 使用相同业务错误码。各 `CoreError` 到外部码集中翻译，`details.core_code` 可保留实际原生错误。

| 错误码 | 退出码 | 含义 |
| --- | --- | --- |
| `BAD_ARGS` | 2 | 请求、参数、Schema 或窗口非法 |
| `FILE_NOT_FOUND` | 3 | 输入文件/引用文件找不到或不可打开 |
| `DBC_ERROR` | 4 | DBC 无法解析、无所需通道绑定 |
| `SIGNAL_NOT_FOUND` | 5 | 信号不存在、重名或上游信号未绑定 |
| `EXPR_ERROR` | 6 | AST 不合法、类型/函数参数错误、循环表达式 |
| `EXPORT_ERROR` | 7 | 渲染或导出失败、磁盘不足、输出不可写 |
| `LIMIT_EXCEEDED` | 8 | 数据量、包体、缓存或执行预算超限 |
| `STALE_CONTEXT` | 9 | 上下文引用版本/输入身份不再匹配 |
| `CANCELLED` | 10 | 内核协作取消 |
| `UNSUPPORTED` | 11 | 已知版本/能力尚未支持 |
| `DEPENDENCY_ERROR` | 12 | 管线依赖类型错误或前序失败 |
| `INTERNAL_ERROR` | 1 | 未预期的内核/适配层故障 |

`BLF_OPEN/BLF_PARSE`、`DBC_PARSE/NO_DBC_FOR_CHANNEL`、`CACHE_BUDGET_EXCEEDED`、`DISK_FULL/EXPORT_FAILED/EXPORT_INTERNAL` 分别映射为对应的文件、DBC、预算、导出错误，`BAD_CONFIG` 按发生阶段映射为 `BAD_ARGS`、`SIGNAL_NOT_FOUND` 或 `EXPR_ERROR`。合法查询的零命中返回成功空结果；原语不得把计算失败或缺失信号伪装成零命中。MCP 和 GUI 仅展示同一错误对象。

## 3. 原语一 · inspect（看结构）

**Schema** `InspectRequest → InspectResponse`。默认 30 项，硬上限 200，支持 `offset` 页。常见错误 `FILE_NOT_FOUND`、`DBC_ERROR`、`BAD_ARGS`、`LIMIT_EXCEEDED`。

无筛选时返回文件、起止时间、时长、帧数、通道、总信号数、有帧信号数与折叠目录。每个 signal identity 只计一次。有帧信号口径为所属报文已观测到帧，沿用当前 `frames>0` 代理；多路复用/缺失物理值并不据此承诺有效数值。要获得完整目录，须补齐 DBC 定义中零观测报文，MDF 以实际通道目录为准。

目录折叠规则：对原信号名中的连续 ASCII 数字（`\d+` 的数字骨架）逐段替换为 `{N}`。相同骨架与精确一致单位（仅去两端空白、区分大小写）的不同完整 key 可跨报文/通道合并。只有含数字且组数 ≥3 才折叠，组内按规范 key 唯一化。组返回 `template,count,unit,message_count,number_ranges,example,example_key`，其中 `message_count` 以通道+完整报文 ID 去重，`number_ranges` 逐个数字段返回 min/max（十进制字符串，避免大编号精度问题），示例为排序后的一个真实信号。其余每项为单信号。可选 Drain 类日志模板聚类作为后续增强，必须保持相同单位、可复查真实样例及明确组内成员。

筛选模式支持以下 CLI 参数，等价于 `params` 同名下划线参数。所有给定条件取 AND。

- `--has-data`（仅所属报文有观测帧），`--regex`（安全、无回溯爆炸的 Rust regex 子集，非法返回 `BAD_ARGS`），`--glob`（`*`、`?`），`--query`（沿用关键词模糊查询），`--message`（报文名精确匹配）。regex/glob 匹配信号名或规范 key，query 匹配名称、报文、帧 ID 与单位。
- `--fields` 支持逗号分隔或重复传入，默认业务字段 `name,unit,message`，始终附 `key` 作为稳定身份。`channel,frame_id,has_data,comment,enum_values` 仅按需返回，未知 metadata 以 `null`/缺省表达，`comment` 上限 512 字，枚举上限 64 个并有 `enum_truncated`。不带筛选条件的请求保留目录模式，若需要所有信号明细，使用 `--glob '*'` 分页。筛选后返回实际信号行，便于拿确定 key 调用下游工具。
- `--limit`、`--offset` 对稳定排序后的目录项或明细行分页。`total_matched` 为筛选范围的原信号数，目录页另有 `directory_total_entries`，`returned` 为实际显示行数；折叠本身不触发 `truncated`，超页或字节上限才触发。

最小调用示例（一个真实名作为目录示例，其余成员按需查询）。

```json
{
  "request": {"schema_version":"2.0","command":"inspect","context":{"source":{"blf_paths":["/data/run.blf"],"dbc_by_channel":{"1":"/data/bms.dbc"}}},"params":{}},
  "response": {"ok":true,"schema_version":"2.0","command":"inspect","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"overview":{"file_count":1,"start":0,"end":60,"duration_s":60,"total_frames":6000,"channels":[1],"total_signals":96,"active_signals":96},"files":[{"path":"/data/run.blf","start":0,"end":60,"duration_s":60,"size_bytes":1200000}],"mode":"directory","directory_total_entries":1,"directory":[{"kind":"group","template":"Cell_V_{N}","count":96,"unit":"V","message_count":12,"number_ranges":[{"position":1,"min":"1","max":"96"}],"example":"Cell_V_1","example_key":"ch1/Cells01/Cell_V_1"}]},"total_matched":96,"returned":1,"truncated":false,"warnings":[]}
}
```

## 4. 原语二 · filter（选片段）

**Schema** `FilterRequest → FilterResponse`。默认 50 片段，硬上限 200，完整选择通过 `context_ref` 交接。常见错误 `BAD_ARGS`、`EXPR_ERROR`、`SIGNAL_NOT_FOUND`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

时间窗在 `context.window` 中提供。`params.condition` 接收白名单 AST；CLI 可提供受限条件文本，如 `current > 10` 或 `BMS_Mode == "Drive"`，解析为相同 AST。条件为真时保留样本及连续时间片段，`false` 或未知值均不命中。没有条件时按窗口直接选择。判断网格由条件引用与显式 `signals` 的并集和 `alignment` 决定，条件为空且未指定信号时采用上下文已选信号，源初始上下文采用有数据的信号时间戳并集。`matched_rows` 是命中的对齐网格行数而非原始帧数，计算仅在内核进行。

将真实命中区间合并成稳定、无重叠的 `{start,end,duration,end_inclusive}` 列表；`total_matched` 为完整片段数，`returned` 为当前页片段数。`context_ref` 始终保存完整选择（包括零命中）。选择作用于后续原语的所有原始、派生及映射信号，禁止因展示截断影响后续计算。

```json
{
  "request": {"schema_version":"2.0","command":"filter","context":{"source":{"blf_paths":["/data/run.blf"],"dbc_by_channel":{"1":"/data/bms.dbc"}},"window":{"time_format":"relative_s","start":0,"end":60}},"params":{"condition":{"op":"call","fn":"gt","args":[{"op":"var","key":"ch1/BMS/Current"},{"op":"const","value":10}]}}},
  "response": {"ok":true,"schema_version":"2.0","command":"filter","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"segments":[{"start":10,"end":20,"duration":10,"end_inclusive":false}],"matched_rows":100,"context_ref":{"id":"ctx-filter-1","path":"/work/ctx-filter-1.json"}},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 5. 原语三 · derive（造信号）

**Schema** `DeriveRequest → DeriveResponse`，使用 `$defs/Ast`、`$defs/Definition`、`$defs/Alignment`。单次最多 32 个定义，总 AST 资源受第 2 节限制，结果只返回信号元数据与可复用上下文。常见错误 `EXPR_ERROR`、`SIGNAL_NOT_FOUND`、`BAD_ARGS`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

### 5.1 AST、对齐和缺失

规范节点仅四类 `const(value)`、`var(key)`、`glob(pattern)`、`call(fn,args)`，通过 JSON 对象的 `op` 区分。`var` 指向确定信号或当前命名变量，`glob` 仅作为跨列聚合的参数使用。`fn` 只能取 Schema 白名单中的名称；内核按签名验证参数数目、字面量范围、布尔/数值/枚举类型。支持算术、比较和逻辑操作，`and/or/not` 三值逻辑，文本只允许作为 DBC 枚举标签或受限窗口字面量，不允许字符串调用/属性/索引。现有 GUI 公式解析器可作为语法入口及 v1 转换器，不能放宽内核白名单。

对齐复用 `ComputedSpec.align` 三种策略：默认 `union`（输入时间戳并集）、`trigger`（指定输入信号时刻）、`fixed`（固定 Hz，从当前连续片段起点建网格），均采用 ZOH。原始同信号同时间戳重复值按稳定文件/记录顺序取最后一个。在同一连续源片段内保持最近真实值，遇到已知缺失区间恢复为空值，首个有效样本之前无值；`max_gap_s` 为空时不额外设持有时长，明确设置后超过该间隔置空。状态枚举保持离散，不用线性插值。每个连续选择片段的时序状态从本片段开始初始化。

缺失数据、非有限结果、数学定义域错误及除零均为 `null`。比较含 `null` 返回未知，`filter/detect` 仅真值命中，`if/ifs` 返回选中分支，未知条件传播为空值（`ifs` 跳过 false，未知条件阻断后续匹配），不受未选中分支数值错误影响。`fillna`、`is_nan` 显式处理归一化后的缺失，统计同时记录样本数和有效数。枚举标签比较先由该信号 DBC 的 VAL_、系数/偏移解析唯一原始码，歧义或非法映射报 `EXPR_ERROR`，未知实际码为未知值。

### 5.2 五类纯函数及签名

| 类别 | 签名与计算语义 |
| --- | --- |
| 数学与限幅 | `abs(x)` 绝对值；`sqrt(x)` 非负平方根；`pow(x,p)` 幂；`log(x[,base])` 默认自然对数、正实数域、底数正且不为 1；`exp(x)` 指数；`round(x[,digits])` 默认 0 位、半值远离零，`digits` 为 -15..15 整数；`clip(x,lo,hi)` 限幅并要求 `lo<=hi`；`sign(x)` 输出 -1/0/1。兼容 `sin/cos/tan/asin/acos/atan/atan2/log10/floor/ceil` 等已有数学函数，角度单位为弧度。 |
| 条件与空值 | `if(cond,a,b)` 条件选择；`ifs(c1,v1,c2,v2,...)` 至少一对条件值，首个真值生效，无命中返回 `null`，可用 `true,default` 兜底；`fillna(x,fallback)` 替换空值；`is_nan(x)` 判定归一化后的空值。 |
| 时序与微积分 | `shift(x,n)` 行偏移，n 为整数且绝对值 ≤1000000，正值读取过去样本，负值读取之后样本，越界为 `null`；`diff(x)` 当前减前一值；`dt()` 当前与前一真实对齐网格时间差（秒）；`rate(x)` 差分除真实 `dt`（非正/缺失 dt 为 `null`）；`cumsum(x)` 累计有效值；`cumtrapz(x)` 梯形累计积分（值×秒）。首个有效点的累计梯形积分为 0，首行 `diff/dt/rate` 为 `null`，缺失处输出 `null`，累计值保持，禁止跨缺失段积分。兼容 `lowpass(x,tau_s)`、`delay(x,s)`（时间延迟）与 `spread(...)` 等已有函数。 |
| 滑动窗口 | `rolling_mean/rolling_median/rolling_min/rolling_max/rolling_std(x,window)`。正整数窗口为包含当前行的最近 N 点，时长字符串（如 `"5s"`，支持 ms/s/m/h）为 `(t-window,t]`。冷启动允许部分窗口，跳过空值，零有效样本返回 `null`；标准差使用总体公式（ddof=0）。窗口最多 1000000 点或 86400 秒，并受内核内存预算约束。 |
| 跨列聚合 | `row_min/row_max/row_mean/row_std/row_sum(x1,x2,...)`，支持 `glob` 展开，如 Cell_V_*，稳定 key 去重并在对齐网格逐行聚合。跳过空值，零有效输入返回 `null`，标准差用 ddof=0。glob 无匹配为 `SIGNAL_NOT_FOUND`，超依赖上限为 `LIMIT_EXCEEDED`。 |

运算符 `add/sub/mul/div/mod/neg/pow`、比较 `eq/ne/lt/le/gt/ge` 与逻辑 `and/or/not` 使用声明式 `call`，比较数值使用精确的 f64 关系，旧比较容差保留在 v1 兼容转换中。函数参数 `window`、步长、位数、时间常数等要求可验证常量类型，避免运行期间的任意资源分配。出现个别非法样本按空值语义处理，整体非法参数返回 `EXPR_ERROR`。

**兼容重点。** 现有 `diff(x)` 是时间导数，v2 的 `diff(x)` 是一阶数值差分，v2 的 `rate(x)` 对应现有导数。已有 GUI/CLI 公式及旧预设保持其原版本语义与 key。旧 AST 的 `Diff`、`Integral`、`Movavg`、`Delay`、`Lowpass` 通过版本化适配进入统一内核，相应旧函数映射为 `rate`、`cumtrapz`、`rolling_mean`、`delay`、`lowpass` 并保留旧边界口径；`where` 兼容映射为 `if`，旧的 `min/max/mean/avg/sum/spread` 保留兼容别名。任何会改变数值结果的迁移均需显式版本与黄金测试。

### 5.3 保存与复用

`definitions` 每个含唯一 `id`、可选显示名、明确输出单位、AST 与可选 `alignment`，解析依赖并按拓扑顺序计算。定义中的 `var` 可引用先前定义的 id 或上下文稳定 key，出现重名、循环、缺失输入均报错。返回每个派生信号的稳定 `calc/…` key、单位、样本数和有效数。`context_ref` 含源身份和计算定义（或可校验的原生缓存/Parquet 引用），跨 CLI 进程可重新物化；`total_matched/returned` 为定义个数，成功结果不省略定义且 `truncated=false`。命名变量持久化依赖及 DBC 绑定按公式编辑器扩展需求实施。

```json
{
  "request": {"schema_version":"2.0","command":"derive","context":{"ref":{"id":"ctx-filter-1","path":"/work/ctx-filter-1.json"}},"params":{"definitions":[{"id":"CellSpread","unit":"V","ast":{"op":"call","fn":"sub","args":[{"op":"call","fn":"row_max","args":[{"op":"glob","pattern":"Cell_V_*"}]},{"op":"call","fn":"row_min","args":[{"op":"glob","pattern":"Cell_V_*"}]}]}}]}},
  "response": {"ok":true,"schema_version":"2.0","command":"derive","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"signals":[{"key":"calc/spread_01","name":"CellSpread","unit":"V","count":100,"valid_count":100}],"context_ref":{"id":"ctx-derive-1","path":"/work/ctx-derive-1.json"}},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 6. 原语四 · aggregate（精确统计）

**Schema** `AggregateRequest → AggregateResponse`。`signals` ≤32、`metrics` ≤12、默认 50 个「信号×分组」结果行，硬上限 200。常见错误 `BAD_ARGS`、`EXPR_ERROR`、`SIGNAL_NOT_FOUND`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

`metrics` 每项为唯一 `id`、`op` 及必要参数。`min/max/mean/std` 在真实有效样本上执行，mean 为样本算术均值、std 为总体标准差；`quantile(q)` 接受 `[0,1]`，按排序后 `(n-1)*q` 线性插值；`trapz` 对连续有效样本间真实时间差进行梯形积分，禁止跨缺失或分离片段；`duration_where(condition)` 累加条件持续为真的真实有效时长，未知或观察范围外不累计；`argmin/argmax` 返回极值发生的相对秒时间戳，同值时最早时间优先。空输入 `count=0`、有效值为空时数值统计及极值时间为 `null`；已知有效区间无条件命中时长为 0，无可判定区间时为 `null`。

`group_by` 可为 `{mode:"time_bucket",width:"60s"}`，锚点为源相对时间零点；或 `{mode:"enum",signal:"..."}`，按 DBC 状态原始码分组，标签只作显示，未知/空值独立分组并标记 `null`。按连续片段、时间桶或枚举状态切换边界分割积分/持续时间，避免跨组连线。默认所有时间片段合并为一个逻辑组，但度量仍遵循各连续片段边界。标量口径使用原生样本，不使用包络均值代替真实均值。

在默认逐信号统计中，`count` 与 min/max/mean/std/quantile/argmin/argmax 使用各自实际样本时间戳，枚举分组在该时刻查询对应的保持状态，避免因其他信号更新而重复加权。`duration_where` 的条件由声明式 AST 与对齐策略计算；跨时间桶或已知状态切换边界的连续积分区间按真实边界分段（有效数值梯形采用线性插值），缺失和选区断点处不构造相邻样本。

输出行含 `signal,unit,group,count,valid_count,values`，`values` 以 metric id 映射数值。`trapz` 单位原单位×s，`duration_where` 和 `argmin/argmax` 的结果为秒，其他统计保留原信号单位。枚举分组使用稳定原始码顺序，时间分组按时间顺序，信号按输入顺序，`total_matched` 为完整分组统计行数，`returned` 为当前页。

```json
{
  "request": {"schema_version":"2.0","command":"aggregate","context":{"ref":{"id":"ctx-derive-1","path":"/work/ctx-derive-1.json"}},"params":{"signals":["calc/spread_01"],"metrics":[{"id":"peak","op":"max"},{"id":"at","op":"argmax"},{"id":"p95","op":"quantile","q":0.95}]}},
  "response": {"ok":true,"schema_version":"2.0","command":"aggregate","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"rows":[{"signal":"calc/spread_01","unit":"V","group":{"mode":"all"},"count":100,"valid_count":100,"values":{"peak":0.083,"at":15.2,"p95":0.061}}]},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 7. 原语五 · detect（抓事件）

**Schema** `DetectRequest → DetectResponse`。默认 50 条，硬上限 200，支持分页。常见错误 `BAD_ARGS`、`SIGNAL_NOT_FOUND`、`EXPR_ERROR`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

- `threshold` 对信号的比较（`gt/ge/lt/le/eq/ne`）持续满足 `min_duration` 秒生成一个事件，`peak` 为最能体现阈值超限程度的极值（低于阈值取最小值，高于取最大值，等于/不等于取与阈值偏离最大值），`peak_time` 为其首次发生时间。缺失样本或片段边界结束事件。
- `state_change` 对相邻真实枚举或离散状态跳变生成事件，记录 `from_raw,to_raw,from_label,to_label`，事件起点和终点为新状态开始时刻，`duration=0`。若指定 `min_duration`，过滤掉未持续指定时长的新状态。未知枚举码提供原始码及 `null` 标签，不猜测。`peak` 为新状态物理值（未知为空）。
- `edge` 使用相邻真实样本的斜率 `Δx/Δt`，按 `direction: rise/fall/either` 与 `slope_threshold`（原信号单位每秒）识别连续突变，可要求最短持续时间。斜率事件的区间从第一个命中相邻样本对的前一时间戳起，到最后一个命中样本对的后一时间戳止。`peak` 为事件内绝对值最大的带符号斜率，`detail.peak_unit` 显式标记单位每秒。首点、非正 dt、空值及片段边界无法产生斜率事件。

输出统一 `[{start,end,duration,peak,detail}]`，`detail` 含模式、来源信号、样本数、极值发生时间及枚举变化等必要字段。`total_matched` 为全部事件数，`returned` 是当前页，超限为 `truncated:true`。结果按起始时间稳定排序，时间片段可交给 filter 细算或作为 render/export 的事件标注。

```json
{
  "request": {"schema_version":"2.0","command":"detect","context":{"ref":{"id":"ctx-derive-1","path":"/work/ctx-derive-1.json"}},"params":{"signal":"calc/spread_01","mode":"threshold","op":"gt","threshold":0.05,"min_duration":1}},
  "response": {"ok":true,"schema_version":"2.0","command":"detect","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"events":[{"start":14,"end":16,"duration":2,"peak":0.083,"detail":{"mode":"threshold","signal":"calc/spread_01","samples":20,"peak_time":15.2,"peak_unit":"V"}}]},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 8. 原语六 · render（离屏出图）

**Schema** `RenderRequest → RenderResponse`。最多 16 个信号，默认 1200×600 px，硬尺寸范围 320..2400 × 240..1600，像素总数 ≤3,840,000，参考线最多 16 条、事件高亮最多 100 条。常见错误 `BAD_ARGS`、`SIGNAL_NOT_FOUND`、`EXPORT_ERROR`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

无 Qt 桌面窗口依赖，通过原生帧缓存和 `PlotSession.view_keys`/金字塔取得与像素宽度相匹配的 min/max 极值包络，复用同一核心数据口径离屏生成 PNG。包络保留单帧尖峰，缺失桶断开，状态信号保留离散语义。绘图必须包含可读的时间轴刻度、单位、信号图例及浅色网格线，参考线按目标信号轴解释，多单位可分车道或独立轴。输出 metadata 含信号、范围、单位、图片尺寸和实际桶数。`start/end` 通过 `context.window` 指定，并与既有选择范围求交。可选事件高亮含起止、标签及简述。绘图是视觉初筛，具体峰值、阈值和时间再调用 filter / aggregate / detect 精算。

CLI 返回本地 PNG 路径及元信息，`total_matched/returned` 代表图片数 1；MCP 在客户端支持时可直接返回图片内容块，同时保留相同 JSON metadata。实际 PNG 体积目标 ≤2 MiB，超出优先采用 PNG 无损压缩，仍超出时使用本地文件引用交接，避免 base64 进入普通 JSON。

```json
{
  "request": {"schema_version":"2.0","command":"render","context":{"ref":{"id":"ctx-derive-1","path":"/work/ctx-derive-1.json"}},"params":{"signals":["calc/spread_01"],"annotations":[{"start":14,"end":16,"label":"Spread > 50 mV"}]}},
  "response": {"ok":true,"schema_version":"2.0","command":"render","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"artifact":{"path":"/work/spread.png","media_type":"image/png","bytes":18720},"width":1200,"height":600,"signals":["calc/spread_01"],"start":10,"end":20,"unit_by_signal":{"calc/spread_01":"V"},"buckets":100},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 9. 原语七 · export（多出口交付）

**Schema** `ExportRequest → ExportResponse`。显式选择 ≤32 个信号。包络每信号默认 80 桶、硬上限 200 且受总 JSON 上限；文件数据默认 100 万表行、可显式提高至 2000 万表行，分片最多 64 个文件并受内核磁盘和内存预算约束。常见错误 `BAD_ARGS`、`FILE_NOT_FOUND`、`SIGNAL_NOT_FOUND`、`EXPORT_ERROR`、`LIMIT_EXCEEDED`、`STALE_CONTEXT`。

| format | 行为 |
| --- | --- |
| `summary` | 内联紧凑摘要，默认按聚合原语的全选区 count/min/max/mean 口径，绑定单位。管线中允许引用 aggregate 结果作为摘要。 |
| `envelope` | 内联窄窗口 min/max/mean 极值包络，复用 `slice` 和原生降采样，`max_points` 表示每信号最大桶数，原始 `count` 与桶数分开。空桶跳过，稀疏信号保留时间坐标。 |
| `parquet` / `csv` | 按当前上下文、显式信号集合及时间窗导出真实子集，默认不对数据另行降采样。可明确选择 `resample_hz`、按报文分表或宽表。Parquet 作为 dQ/dV 等外部建模首选，包含可追溯字段及时间/单位信息。 |
| `html` | 复用离线交互报告，支持 `title`、`conclusion` 和事件 `annotations`。标题与结论按纯文本安全转义，事件坐标使用统一时间原点，JSON/API 不返回整份 HTML 内容。 |

文件形态必须提供显式输出路径，共享工作目录下允许的路径由宿主上下文控制，覆盖已有文件需显式在宿主端确认或选择新路径。返回绝对路径、MIME、字节数、表行数等元信息，不输出数据文件的全文。超过行数预算则明确 `LIMIT_EXCEEDED`，用户可选择更小范围，禁止生成悄然缺失数据的交付文件。`total_matched/returned` 对应摘要行、包络信号或产物文件数。包络降采样是明确请求的表示方式，`truncated` 只用于额外的响应条目截断。文件模式要求完整清单及 `truncated=false`，超预算失败。依赖的中间变量在内核求值，只有显式选中的输出才写入导出表。

```json
{
  "request": {"schema_version":"2.0","command":"export","context":{"ref":{"id":"ctx-derive-1","path":"/work/ctx-derive-1.json"},"window":{"time_format":"relative_s","start":14,"end":16}},"params":{"format":"parquet","signals":["calc/spread_01"],"output":"/work/spread_subset"}},
  "response": {"ok":true,"schema_version":"2.0","command":"export","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"format":"parquet","artifacts":[{"path":"/work/spread_subset/Computed.parquet","media_type":"application/vnd.apache.parquet","bytes":4480,"rows":21}],"total_rows":21,"total_bytes":4480},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

## 10. 组合管线 · pipeline / run

**Schema** `RunRequest → RunResponse`，`$defs/Step` 对每种 op 复用原语的 params Schema。默认返回最后一步，最多 16 步，返回的全部摘要仍受 64 KiB 总预算。常见错误 `DEPENDENCY_ERROR`、`BAD_ARGS`、`EXPR_ERROR`、`SIGNAL_NOT_FOUND`、`LIMIT_EXCEEDED`、`STALE_CONTEXT` 与被调用原语错误。

根请求持有 source/ref 上下文。`steps` 是带唯一 `id` 的有序 JSON DSL；每步 `op` 为七个原语之一，`params` 复用各原语定义。省略 `input_from` 时使用前一数据上下文（首步使用根）；显式 `input_from` 只能依赖之前步骤的 id。filter/derive 改变数据上下文，其他步骤透传其输入上下文；同一会话中的完成结果及完整选择可直接复用。`annotations_from` 允许 render/export 引用先前 detect 的完整事件，经渲染限制分页/筛选；`summary_from` 允许 export 引用先前 aggregate 的摘要。所有引用均类型检查，禁止插值任意代码或任意 JSONPath。`return_steps` 控制输出哪些步骤的摘要，缺省只返回最后一步。

执行前校验依赖、AST、资源上限，单一 Rust/Polars 会话共享解码与缓存，按步骤顺序执行，减少 CLI/MCP 往返。任何一步失败时停止依赖后续操作，返回统一错误与 `details.failed_step`、`details.completed_steps`、可用已完成产物引用；单个输出原子提交，清理失败的临时文件。所有步骤成功后返回 `completed_steps` 和选定 `results`。`total_matched` 为请求返回的步骤数，`returned` 为实际交付数，如总预算超限要求缩窄返回列表或选择更小页，禁止默默丢失已请求的步骤。

```json
{
  "request": {"schema_version":"2.0","command":"run","context":{"source":{"blf_paths":["/data/run.blf"],"dbc_by_channel":{"1":"/data/bms.dbc"}},"window":{"start":10,"end":20}},"params":{"steps":[{"id":"f","op":"filter","params":{"signals":["ch1/BMS/Current"],"condition":{"op":"call","fn":"gt","args":[{"op":"var","key":"ch1/BMS/Current"},{"op":"const","value":10}]}}},{"id":"d","op":"derive","params":{"definitions":[{"id":"Power","unit":"kW","ast":{"op":"call","fn":"div","args":[{"op":"call","fn":"mul","args":[{"op":"var","key":"ch1/BMS/Current"},{"op":"var","key":"ch1/BMS/Voltage"}]},{"op":"const","value":1000}]}}]}},{"id":"a","op":"aggregate","input_from":"d","params":{"signals":["Power"],"metrics":[{"id":"peak","op":"max"}]}}]}},
  "response": {"ok":true,"schema_version":"2.0","command":"run","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"completed_steps":["f","d","a"],"results":[{"id":"a","result":{"ok":true,"schema_version":"2.0","command":"aggregate","origin":{"unix_s":1760000000,"has_wall_clock":true},"data":{"rows":[{"signal":"calc/power_01","unit":"kW","group":{"mode":"all"},"count":100,"valid_count":100,"values":{"peak":12.5}}]},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}}]},"total_matched":1,"returned":1,"truncated":false,"warnings":[]}
}
```

需要出图或交付时，在相同 steps 数组追加 `render` 或 `export`，其 `input_from` 使用 `d`，`summary_from` 使用 `a`。产物、原始样本与精确统计留在工作目录或内核，外发仍受统一预算。

## 11. AI Agent 与 MCP 契约

### 11.1 SKILL.md 应固化的标准工作流

已验收的 v1 `skills/fast-blf-analysis/SKILL.md` 在下一版本扩展 v2 工作流时使用明确的名称、描述、CLI 入口、支持版本、原语示例及错误恢复说明，引用本规范和 Schema 作为唯一语义来源。工作步骤固定为：

1. `inspect` 无筛选先获取文件概览及折叠目录，再通过 query/glob/regex 定位所需信号，必要时请求 comment/enum 并分页。
2. 只有需要理解波形形状、尖峰或事件的大致位置时才 `render`；从时间轴确定候选区间。
3. `filter` 精确缩小片段，`derive` 构建计算信号，`aggregate/detect` 精算数值、时间和事件。优先利用 `run` 组合已明确的分析步骤，少传重复信息。
4. `export` 交接报告、窄窗口极值包络或精确 Parquet 子集。要求深度建模时先交付相应数据范围供外部分析，输出结论标明信号、单位、时间原点及片段。

遇到 `truncated` 仅在必要时分页，优先细化筛选或缩小窗口。枚举根据精确标签查表，缺失信号要求重新绑定。以 `aggregate/detect` 的原生精算结果作为定量证据。Agent 不读取全量文件或波形数组到上下文，也不将任意代码作为公式输入。

### 11.2 MCP Server

MCP 只为七个原语和 `run` 声明同版本工具 schema，名称采用 `inspect/filter/derive/aggregate/detect/render/export/run`。请求经 Schema 验证后进入共享服务，禁止在 MCP 实现另一个统计器、公式解释器、事件算法或导出器。可以调用统一 CLI JSON 入口实现过渡版本，稳定版可直接复用同一底层调用服务。现有 v1 stdio MCP Server（`cli/mcp_server.py`，提交 `383b063`）及其五个工具继续保留版本化兼容适配。

成功时返回同结构 JSON（客户端支持 `structuredContent` 时使用结构化内容，否则单个紧凑 text 内容块），错误返回同错误对象并设置工具错误状态。结果截断/分页字段全部保留。`render` 在支持图片的客户端追加 PNG image content block（`mimeType: image/png`，协议所需的 base64 仅出现于图片内容块），JSON 中保留路径、尺寸、时间窗等元信息；不支持图片或超协议大小时只返回文件元信息，支持资源读取的宿主可提供授权文件访问。

本地 MCP 通过明确授权的根路径访问输入、输出及 manifest，校验路径与符号链接的最终位置，进程内部可复用源身份相同的会话。使用已登记的公开能力，拒绝用户传入代码路径、脚本、任意函数名、含表达式的路径及 Shell 注入。取消与异常按公共契约返回，避免一个失败请求中断其他会话。

## 12. 仓库现状、迁移和验收

| 现状 | v2 待对齐 |
| --- | --- |
| `cli/schema.py` 1.0 成功字段平铺、inspect 默认 200/最大 1000，参数解析失败由 argparse 输出文字 | 版本化 v2 `data` 包络、30/200 目录分页、统一 CLI parse error JSON、64 KiB 字节预算。v1 行为继续回归。 |
| `cmd_inspect` 当前仅 `--keyword`、`--only-active`、`--limit`，信号行默认含枚举，且 scan 有观测时主要列观测报文 | 新增折叠目录、regex/glob/query/message/fields/offset、完整 DBC 目录/有帧计数；保留旧 flag 映射。 |
| `cmd_stats` / `PlotSession.window_stats` 返回 min/max/mean/p95/峰值时刻等；`eval` 使用 `gui/computed_expr.py` 编译为 Rust AST | 增加 filter、命名 derive 上下文、5 类函数、group_by / 任意分位数 / 标准差 / 条件时长，处理 v1 `diff` 数学语义及缺失差异。 |
| `find-events` 支持阈值持续和离散状态跳变，现有上限 50/200 | 增加斜率/边沿，统一 events/分页、枚举转换与精确边界。 |
| `slice` 默认 80/上限 200 桶，已有 min/max 包络 | 复用为 `export(format=envelope)`，增加全包限额与 metadata；render 复用包络并实现无桌面窗口 PNG。 |
| `export-report` 已实现 HTML/CSV/Parquet 与标题、结论、事件标注（`b589c8c`） | 复用 4.5 已实现能力与验收测试，接入 v2 的子集、summary、原生派生列、标注、安全交接。 |
| `cli/session_core.py` 使用临时会话，对信号操作强制 DBC，部分旧路径可能全量解码 | 引入明确的 source/context manifest、按依赖选择解码、管线会话共享，支持 MDF 内嵌目录及独立身份。 |
| Rust `serde_json` 当前锁定 1.0.154 | 在对外 v2 服务前提升直接依赖及锁文件至 ≥1.0.157 并审计。 |

按依赖先完成安全基线、共享 v2 服务/schema 校验及桥接，再实现 inspect、filter/derive/aggregate/detect、render/export、run，最后接 MCP、SKILL 与 Toolbox。自 `65ec141` 起，Roadmap 中 4.1–4.7 已全部验收，v1 CLI、SKILL 和 stdio MCP 均已交付。阶段 A 实施 N1–N7 的 v2 共享底座，阶段 B 优先完成公式编辑器改版，随后接入 Toolbox、v2 SKILL/MCP 并完成独立发布。阶段 C 将进一步加入 Excel/CSV 外部数据源与 `.fbc` 工程会话，实施前需更新源身份、时间对齐与上下文交接的版本化 Schema。阶段 D 完成专业 Toolbox 插件。

开发验收须基于同一合成日志与 DBC 黄金数据（含尖峰、同名信号、多个报文、枚举、零观测/缺失、非均匀采样及分离时间片段）。同一个 v2 请求经 CLI、MCP 与 Toolbox 的共享业务接口返回相同数据和错误，不同渲染/传输入口只差展示/内容块。逐原语验证入出参 Schema、函数和时间语义、截断/分页、源身份及过期引用、边界/失败/循环、管线依赖、跨入口一致性与无 GUI 运行。render 图内时间、图例、单位和尖峰必须可读；Parquet/CSV 的实际样本数、字段和时间窗进行原生验证，不依赖人工目测。保留 v1 CLI 与现有 GUI/内核的全量回归、离屏自检及目标平台打包门禁，依 [ROADMAP](ROADMAP.md) 按可验收切片提交。

## 13. 阶段 C 扩展契约 · 外部台架数据与 `.fbc` 工程（v1.0）

- **外部数据源规范键**：通过 Excel（`.xlsx`）或 CSV 导入的台架通道在共享会话中注册为 `ext/<source_id>/<col_slug>`，与 DBC 信号共享同一时间原点、公式引擎、统计/事件原语及极值金字塔，不依赖 DBC。
- **时间偏移语义**：每个外部源持有独立标量偏移 `time_offset_s`（单位秒，正值表示外部时间戳向后平移：`t_aligned = t_raw + time_offset_s`），修改偏移仅重算该源时间映射及下游公式缓存，不修改原始数据文件，也不重解未变更的 BLF/外部文件。
- **版本化 Schema**：声明式设备导入配方遵循 [`docs/schemas/external_recipe_v1.schema.json`](schemas/external_recipe_v1.schema.json)；`.fbc` 轻量化工程会话遵循 [`docs/schemas/fbc_project_v1.schema.json`](schemas/fbc_project_v1.schema.json)（不内嵌原始波形大数组）。
