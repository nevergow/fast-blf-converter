# Fast BLF Converter — 交接给下一位 Agent（2026-12-20 19:30 CST）

> 完整的阶段划分、第一阶段 4 个 Bug 明细、第二阶段性能任务、第三阶段 9 项 UI、第四阶段 5 个 CLI/SKILL/MCP 的逐条清单与勾选状态，请看同目录 `docs/ROADMAP.md`。本文件重点记录仓库/worktree 状态、未提交文件、验证命令与踩坑。
> `docs/tasks/step*.md` 是历史切片记录，**不是**本轮任务清单。

## 0. 一句话状态
第一阶段 4 个 Bug（含先修的进度与取消）已完成、全套验收通过、本地提交但未推送。
第二阶段刚做到性能基线工具链：压测数据和 Rust 计时已完成并验证，**GUI 压测驱动还没跑通，优化前的性能数字尚未产出，所以第二至四阶段还没实质提交**。

## 1. 仓库、分支、worktree（关键！）
- 主仓：`/Users/wuzeqin/Projects/fast_blf_converter`
  - 分支 `main`，干净，`ahead 8`，**未 push**。
  - 当前 HEAD `0c631d6` 为 docs 提交（`docs/ROADMAP.md` + `docs/HANDOFF.md`）。
  - 最后已验收功能提交（全部代码/测试）：`533202f8a0cbfa35ea05b712b9fc783fc7dd8bb1`（`fix(plot): expose existing formula edit and delete actions`）。
  - 原始基线：`c6fecba`。
- 活动开发 worktree：`/Users/wuzeqin/.hermes/cache/scratch/blf-review.ytQB08/tree`
  - detached HEAD = `0c631d63971401976fbb73c404e85e1d91bd17ff`（= `533202f` + docs）
  - **有 5 个未提交文件（第二阶段基线工具，见第 4 节）**；不要直接丢。
  - 另一个旧 worktree `.../pi-readonly-tree` 停在 04124a5，可忽略/以后清。
- worktree diff 已备份到：`/Users/wuzeqin/Projects/fast_blf_converter/.git/blf-perf-work-checkpoint.fAV8ob/`（tracked.patch + 4 个新文件 patch + 原文件副本，均已 `git apply --reverse --check`）。
  - 若恢复：在 tree 里 `git apply` 该目录下对应 patch，或直接复制目录里的完整文件。
- 完整压测数据已持久备份到：`/Users/wuzeqin/Projects/fast_blf_converter/.git/blf-perf-fixture.rN4xmL/`（`plot_perf.blf` 33,980,686 字节、`plot_perf.dbc`、`manifest.json`），防 scratch 24 小时清理。scratch 原始路径：`/Users/wuzeqin/.hermes/cache/scratch/blf-review.ytQB08/sol-perf-fixture-full.ds7AZa/full/`。
- 验收日志目录：`.../blf-review.ytQB08/sol-bug4-final/run-sigl1b97`、`.../blf-review.ytQB08/sol-perf-baseline-native/run-tl7lzuma`。

## 2. 已完成并提交的 7 个 commit（从原始基线起）
1. `106ed34` 进度：单 BLF GUI 解码有界帧里程碑，保留定时心跳（先前自检进度失败修复）。
2. `aee37ed` 取消：独立 `CancelToken`，转换可独立于进度回调取消。
3. `04124a5` Bug1：DBC 信号筛选三态严格互斥（`gui/dbc_filter.py` 单枚举来源），“有数据”tooltip，全局勾选数同步。
4. `891b700` Bug2核心：DBC `VAL_` 枚举解析（完整 `MessageId` + 信号名 + 同码后定义覆盖），Rust 会话/降级预览/界面悬浮/图例/游标 C-A-B 枚举显示，真实帧样本不误用桶均值；离线 HTML 报告枚举列。
5. `4f53161` Bug2补充：窗口 CSV 写 `{key}_text`（混合桶留空不猜）、HTML 状态定义列并转义、无效 factor（0/NaN/inf）不再反查、测试 `tests/test_dbc_enum_exports.py`。
6. `6b26498` Bug3：导出页“ƒ 编辑公式”接真实 `_open_computed_signal_dialog`；新模块 `gui/export_formula_panel.py` 显示当前工作区公式列表、随工作区同步刷新；真实 CSV 导出开关验证；`tests/test_export_formula.py`。
7. `533202f` Bug4：默认可见工具栏提供图例/已选入口（复用 `btn_legend`），公式行右键“编辑计算公式/删除计算信号”真实走原生会话重算并刷新；`tests/test_plot_formula_actions.py`。

提交时全套验收：
- `main` 在 533202f：Rust 196/196 + 大文件 ignored 4/4、pytest 98/98、acceptance 56/56、9 项离屏自检全过。
- 未 push 到 origin（`ahead 7`）。

## 3. 第二阶段（进行中）已完成的部分
### 3.1 压测数据（已验证）
- 新文件 `tests/make_plot_perf_fixture.py`、`tests/test_plot_perf_fixture.py`（worktree 未提交）：
  - 24 条独立信号（6 标准 CAN ID × 4 个 16-bit 有符号 LE 信号，电压/电流/Aux电压/Aux电流，factor 0.01/0.001 V/A），400,000 ticks × 6 帧 = **2,400,000 真实 CAN 帧**，时长 ~3999.998s，BLF ~34 MB。
  - 单帧尖峰埋点：Voltage max tick 80k、min 160k；Current max 240k、min 320k（64 tick 小样本为 12/25/38/51）；raw ±30000 → 物理 ±300 V / ±30 A；Aux 和相邻 tick 保持基线；manifest 存每个 spike 的 key/value/raw/相对微秒。
  - 独立验证脚本在 `.../blf-review.ytQB08/verify_full_plot_fixture.py`：完整读取 BLF 得 2.4M 帧、6 个 ID 各 400,000、单调时间、所有 ID raw 极值 `[-30000,-30000,-6000,-6000]..[30000,30000,6000,6000]`；小样本 pytest 还经 `fast_blf_core.series_for_plot` 验证了 24 条及 ±300V/±30A。
  - 注意：python-can BLFWriter/Reader 的 channel 是 0-based，DBC 对外是 1-based；`manifest.input_channel=0`、`channels=[1]`。BLF header 时间毫秒精度，测试用相对微秒独立 oracle `(0,1666,3333,5000,6666,8333)`（不要再用 `index * (10000//6)` 的 3332 错算）。
  - 全量数据 SHA256：BLF `58ed82e20cf927a2e5a4cca01548002ef1e44805995de650375429e6696a0750`，DBC `bb3f7234ba94183fc60047b0f867b4d329ccbda18ed488df35ff4e607b8023a3`，manifest `c980d3e2f389e524a4d79debb40adcd07c48d4367cb5ada72fe9c95507b6cd18`。
### 3.2 Rust 计时探针（已验证，但未提交）
- 修改 `crates/fast_blf_core/src/plot_session/mod.rs`（+34/-1），新增 `crates/fast_blf_core/src/plot_session/perf_timing.rs`（79 行）。
- 仅当进程启动前环境变量 `FBLF_PLOT_PERF=1` 才启用（`OnceLock`）；`PlotSession.view()` 返回字典额外含 `_perf_ns: {"rust_query": int_ns, "pyo3_transfer": int_ns}`；默认不采样、不改变返回结构。
- 语义：`rust_query` 是金字塔准备和 state snapshot 之后的 native query+聚合+组装（含 query 文件 I/O），不含锁外等待与诊断；`pyo3_transfer` 是 native→Python materialize（`t`, series dict/list, `t_axis`）；不含队列/GIL 获取/Python 侧绘制。其它 `compute_view` 调用点未改。
- 验证：
  - `sol-perf-baseline-native`（含 `--build`）全套：Rust 198/198 + ignored 4/4、pytest 99/99、acceptance 56/56、9 项 GUI 自检全过；Git guard 通过。
  - 同一小样本 payload 在 `_perf_ns` 关闭/开启下字节 hash 一致（`../verify_native_plot_perf.py` 已在 `sol-perf-baseline-native-check.1n9QPw` 验证；开启时示例 `rust_query=55375ns, pyo3_transfer=6417ns`——只是 64 tick 小样本冒烟数字，**不是**性能基线）。
- 继续前需从 worktree 重新构建 Release（确保 `.venv` 加载的扩展含 `_perf_ns`），再运行真实 GUI 驱动。

### 3.3 GUI 压测驱动（未通过，草稿，不要直接信任）
- `tests/bench_plot_perf.py`（142 行，untracked）目前是 **BLOCKED 草稿**：
  - 它试图在实例上 monkeypatch `PlotSession.view` 做透明包装；Rust 方法是只读，报错 `PlotSession.view` 不可设置，smoke 退出 1、无 JSON。
  - 尾部还残留 `if False` 死代码、引用 **不存在的** `session.raw_extrema(key)`，因此即使包装修好也会失败；应重写而不是修补式信任。
  - 它创建的是 `PreviewWorkspace`/`plot_view` 而不是完整 `MainWindow`（原任务要求真实 Qt 界面/交互路径）；未验证以用户路径启动会话、选择 24 信号、真实缩放/平移/游标事件后等待 paint/refetch。也没有初步基线耗时/内存数字。
- 正确方向（供参考）：不要包装只读 Rust 方法；直接依赖 `FBLF_PLOT_PERF=1` 的返回 `_perf_ns`（要收集每次真实 `session.view` 调用的返回值，可在自己能控制的 Python 代理/驱动器层记录，而不是改方法）；或让 `PlotSession` 提供可选的观察回调/调用计数并在同一子进程用真实 view 返回值。用 fixture manifest 的已知 extrema 对真实 view 的 min/max（总和/包络，不依赖 bucket 宽度）校验；`raw_extrema` 不存在。真实驱动需要 `QT_QPA_PLATFORM=offscreen`、隔离 HOME/TMPDIR/FBLF_CONFIG_DIR/FAST_BLF_LOG_DIR/XDG_CONFIG_HOME，测 zoom/pan/hover/A-B cursor 三段耗时（Rust query、PyO3 transfer、Python 路径构建+QPainter 绘制）、RSS 峰值，重复多次取 p50/p95/FPS 估算，保存 JSON。
- 注意：cursor 移动如果只走缓存不调用 `session.view`，应如实报告 view 调用数 0 / 未采样，不能伪造 0ms；需要时另测真实重查询路径。

## 4. 当前 worktree 状态（必须保留）
```
 M crates/fast_blf_core/src/plot_session/mod.rs
?? crates/fast_blf_core/src/plot_session/perf_timing.rs
?? tests/bench_plot_perf.py
?? tests/make_plot_perf_fixture.py
?? tests/test_plot_perf_fixture.py
```
以上均未提交、未暂存；建议下一位先做 `git diff`/看备份，决定把 3.1+3.2 作为第二阶段 baseline commit 或继续完善。不要 `reset --hard`/`clean` 掉这些。

## 5. 还未做的工作（原始任务书在 `/Users/wuzeqin/.hermes/attachments/pasted_content_2026-12-19_16-21-15-886_13eb00.txt`，须完整阅读）
### 第二阶段剩余
- 2.0：完成真实 GUI 基线压测脚本，跑出优化前 zoom/pan/cursor 三段耗时 (ms/FPS) + RSS 峰值 + 尖峰黄金校验，记录基线 JSON。
- 2.1 视口裁剪：滚动视口外不可见泳道跳过查询与绘制。
- 2.2 像素封顶+缩放精化：概览按画布像素宽度分桶只取 min/max 包络（通常 ≤2×width 点），放大拉更精细数据。
- 2.3 动静分离与防抖：十字/A-B 游标移动复用底层离屏 QPixmap，仅重绘游标/读数；拖动/缩放先快速预览，停手 60–100ms 后异步高清拉取并丢弃过期请求。
- 2.4 传输减负：减少 Rust→Python 大批量 list/dict 分配与 Python 逐点循环。
- 2.5 优化后同口径复跑压测，对比耗时/内存峰值，确认无 OOM 泄漏且 min/max 极值毛刺不丢；每项独立 commit + 全套测试。
### 第三阶段 9 项（每项独立模块与 commit）
1. 全视图统一数值/双游标/ΔY 实时读数面板（车道/同单位/叠加/单轴/X-Y；当前值、A、B、ΔY=B-A、Δt、枚举文字；可停靠/折叠轻量区）。
2. 全视图改色入口：图例色块、已选列表色块、曲线/图例右键均可取色，所有视图实时同步。
3. 合并“视图”和“参考线”窗口为紧凑面板（Tab/分区），支持拖动和置顶 `WindowStaysOnTopHint`；修复折叠坐标轴/视图缩中间上下空白。
4. 任意 Y 轴区域右键“设置 Y 轴范围…”/“恢复自动范围”，输入 min/max 校验 min<max，锁定直到重置/双击复位。
5. 信号搜索：大小写不敏感子序列模糊匹配 + `*`/`?` 通配符。
6. 导出配置“保存为默认配置”：持久化格式/时间口径/重采样/输出目录规则，下次自动恢复。
7. 一键复制高清波形截图到剪贴板 + 快捷键（如 Ctrl+Shift+C），高 DPI（2x 或当前 DPR）渲染主波形区（含轴/图例/单位/参考线/游标/读数，去按钮/留白），成功 1.5s toast。
8. 泳道高度拖拽调节（分隔线悬停上下拉伸光标、最小 40–50px）+ “恢复等高”，记住相对比例，窗口缩放/游标移动/异步重绘不跳回默认。
9. 双击泳道空白/标题栏弹出独立可缩放/可全屏大图窗口（Esc 关闭），复用主画布底层会话和金字塔缓存不重新解码/复制大数组，同步时间范围/缩放/A-B 游标并提供“解除联动/同步主视图”开关。
### 第四阶段 面向 AI Agent 低 Token 接口（重计算留 Rust/Polars/内置公式引擎，禁倾倒入百万行原始数组）
1. 无界面 CLI（紧凑 JSON、`--help`、清晰错误码）：
   - `inspect`：文件元信息（起止时间/时长/帧数/通道/DBC 信号名/单位/枚举定义，支持关键词过滤）。
   - `stats` / `eval`：内置公式表达式+时间范围，只回标量统计（min/max/mean/p95/极值发生时间戳/ΔY/积分或持续时长等）。
   - `find-events`：阈值+持续时间（如 signal>45 持续≥10s 或状态变化）返回紧凑事件清单 `[{start,end,duration,peak}]`，默认条数受限。
   - `slice`：指定窄时间窗降采样极值包络（默认封顶 60–100 点）。
   - `export-report`：复用离线 HTML/Parquet/CSV 导出，支持 AI 传入标题/文字结论/事件标注。
2. 通用 AI 配套：仓库 `docs/` 或 `skills/` 新增 `SKILL.md` 教外部 Agent（DeepSeek/Claude Code/Codex）按 `inspect → stats/find-events → slice → export-report`；新增极薄 MCP Server 封装 5 工具 + 最小接入文档。
3. 为 CLI 5 子命令及 MCP 工具定义写合成数据自动化测试（JSON 体积精简、格式稳定）。
### 最终
- 全套复验、性能前后对比、干净工作区、逐项 commit、中文交付四项总结。原始要求“每修 1 Bug/每优化项每功能补自动化测试、全套通过后单独 commit；连续 2 次修复仍失败就回滚停”。

## 6. 运行/验收命令与坑
- worktree 验收：
  ```sh
  cd /Users/wuzeqin/.hermes/cache/scratch/blf-review.ytQB08/tree
  HOME=/Users/wuzeqin CFFIXED_USER_HOME=/Users/wuzeqin .venv/bin/python ../verify.py sol-<LABEL> [--build]
  ```
  只接受 `sol-*` 标签；`verify.py` 隔离 HOME/config/TMPDIR、固定 Rust 串行、Release/ignored/Debug、pytest、acceptance、9 个 selftest、Git guard；不要改 runner。
- Rust 单测需 `DYLD_FALLBACK_LIBRARY_PATH=/opt/anaconda3/lib RUST_TEST_THREADS=1`；GUI 需 `QT_QPA_PLATFORM=offscreen`；macOS 没有 `timeout` 命令。
- 具体 release 构建：不要裸 `cargo build`（缺 extension-module 会 SIGSEGV），用 `verify.py --build` 或 `scripts/dev_install.sh`；`maturin build` 默认 debug，release 才可测性能。
- 所有 GUI 测试隔离 `HOME/CFFIXED_USER_HOME/TMPDIR/FBLF_CONFIG_DIR/FAST_BLF_LOG_DIR/XDG_CONFIG_HOME`；不碰剪贴板/真实配置；真实控件/菜单/弹窗事件，不只 mock。
- 模块规范（`docs/CODING_AGENT.md`）：新逻辑放独立 `gui/<feature>.py` 或 Rust 子模块，禁止继续堆 `main.py`/`plot_view.py`/`plot_session/mod.rs`；GUI 双模式导入 `try: import foo except ImportError: from gui import foo`；新 GUI 模块同步 `packaging/FastBLFConverter.spec` hiddenimports；中英/亮暗主题；不读其他对象私有状态。
- 旧测试不能改/删/弱化；提交前过 `git diff --check`、`git status --porcelain -uall`，执行者不自己 commit，由主控独立复验提交。
- 测试里遇到过的真实坑：Qt modal 要 QTimer 驱动；`_window()` 只解析 DBC 不启动预览，真实波形须点击 `ws.btn_start_preview` 并等 `plot_worker is None`；右键菜单用真实 `QContextMenuEvent` 到 viewport + `tests.test_dbc_filter._click_menu_action`；`ComputedSignalSpec` 属性 `.expr/.vars`，编辑框 `dlg.edit_expr`；原生统计 `ws._session.stats([key])[0]`（字段 count/vmin/vmax/mean/...）。
- 无当前运行中的 worker；主仓没有未提交改动。

## 7. 当前额度/编排规则（2026-12-20 收尾）
- 5 小时额度 100% used，`22:40 CST` 重置；周额度 47% used。`codex_quota_gate.py` 现在返回 `hold`（退出码 2）。规则已更新：`hold`/`unknown` 只停派新订阅任务，不自动切付费；付费 DeepSeek（pi/DSH）必须先取得 Neil 对本次任务的明确授权；本地脚本/编译/测试照常跑。详见 skill `dev-orchestrator-hybrid`、`~/.hermes/SOUL.md`、`dsh-coding-delegation`。
- 主控角色只做拆分、契约、Diff 审查、独立复验、提交；编码派给可用的 Codex/worker，别把长日志/全量源码拉进主上下文。
- 备用/历史备份：`.git/blf-perf-work-checkpoint.fAV8ob`（当前脏工作树）、`.git/blf-perf-fixture.rN4xmL`（全量压测数据）、`.git/blf-perf-fixture-rejected.HhPyvt`（旧失败 fixture 草稿）、旧 snaphot `blf-*` 目录可按需忽略。
