# Fast BLF Converter — 当前交接（2026-12-23 11:07 CST）

执行协议见 `docs/EXECUTION_PROTOCOL.md`，任务清单与验收标准见 `docs/ROADMAP.md`，编码规范见 `docs/CODING_AGENT.md`。历史切片 `docs/tasks/step*.md` 不作为本轮 TODO。

## 0. 刚完成：事件检索（Event Search）专项打磨（2026-12-23 验收通过）

- **工作区状态**：分支 `main`，HEAD `4141a2c`。本轮全部改动仍在**未提交工作区**（未 commit / 未 push）。未改 Rust 内核，未推进 D1/R1。
- **实现（8 个独立模块，全部双模式导入并登记 `packaging/FastBLFConverter.spec`）**：
  1. `gui/event_search_logic.py`（383 行）：`SearchQuery`（校验、`to_spec`、`condition_key`、摘要、序列化）、`resolve_scope`、`context_window`、`write_events_csv`（14 列 UTF-8-SIG）、`SearchStore`（20 条历史 + 50 条常用条件）。
  2. `gui/event_search_model.py`（228 行）：`EventSearchRunner`（`QThreadPool` 后台调用 Rust `v2_detect`，token 丢弃过期 / 取消结果）、`EventResultModel` / `EventSortProxy`（虚拟化、无 500 条截断、按模式动态列、数值排序、标注列）。
  3. `gui/event_search_strings.py`（96 行）：中英词条，导入时并入 `i18n.ZH_TO_EN`（含 `1 event` 单数）。
  4. `gui/event_search_form.py`（487 行）：可搜索信号下拉 +「取自波形」、阈值 / 状态变化 / 边沿斜率、最短持续、全量 / 当前视窗 / A/B / 自定义范围（固化、刷新、漂移提醒）、历史 / 常用、检索 / 取消。
  5. `gui/event_search_chrome.py`（156 行，新增拆分）：`EventSearchHeader` / `EventSearchFooter`，只负责显示与发信号，文案刷新参数由面板显式传入。
  6. `gui/event_search_style.py`（56 行，新增拆分）：检索面板 QSS；panel 从 822 行瘦身到 745 行。
  7. `gui/event_search_panel.py`（745 行）：结果表单击高亮 / 双击定位、列宽持久化、顶栏紧凑条、条件折叠、停靠 / 浮动、定位上下文 ±10 s、摘要、添加标注、完整 CSV；条件变更保留上轮结果并提示「条件已修改，结果待更新」；数据源变化失效；深浅主题 / 中英刷新。
  8. `gui/event_search_dock.py`（437 行）：`EventSearchWindow`（复用 `ViewRefFloatingWindow`）、底部停靠容器 / 拖拽调高 / 32 px 紧凑条、`EventSearchController`（`hidden` / `dock` / `float` 形态、关闭保留条件与结果、多屏几何记忆、`ui_prefs["event_search"]` 持久化）。
- **最小化集成**：`gui/plot_view.py`（`session_changed`、`attach_bottom_dock`、`bottom_dock_changed`、`ab_range`）；`gui/main.py`（`_init_event_search` / `open_event_search` / `navigate_event`、`_focus_time_range(context_s)`、分析菜单与 F3 / Shift+F3 / Ctrl+Shift+F、主题 / 语言 / closeEvent）；旧模态 `gui/event_detect_dialog.py` 已删除。`tests/test_event_search_annotations.py` 更新，新增 `tests/test_event_search_panel.py`。
- **本轮交互与细节复核（2026-12-23）**：
  - **底部共享区域形态**：保留底部**垂直停靠**——事件检索标题栏在「实时读数」上方，两者 chrome 一致、都可各自弹出 / 重新停靠 / 关闭且保留状态。**不做 QTabWidget**：切换标签会隐藏实时读数，破坏「检索结果与实时数值并排验证」；标签容器也会和两者各自独立的浮窗状态机互相牵扯。底部共享区域 + 两条独立标题栏是刻意权衡。
  - **中英热切换**：新增 `EventSearchForm.retranslate()`，覆盖模式 / 范围 / 方向组合框条目、条件提示、单位、按钮文案与布局宽度；`EventSearchPanel.retranslate()` 刷新表格 / 表头 / chrome。`EventSearchController.apply_language()` 对已脱离 `MainWindow` 子树的浮窗同样生效（`EventSearchWindow` 独立刷新）。测试 `test_form_retranslates_from_english_start_without_touching_range`、`test_detached_float_window_retranslates_and_menu_refocuses` 覆盖。
  - **菜单行为**：分析菜单「事件检索」为 checkable，随 `mode_changed` 同步；`open_from_menu()` 在浮窗已可见但不是活动窗时只 `present()` 置前，不误收起；已在前台 / 停靠时才是开关；`open_event_search()` 在 QAction.trigger 自动翻转勾选后按 `is_visible()` 重设。
  - **真实截图发现并修复**：① `QDoubleSpinBox` 设 `NoButtons` 在全局 QSS 下不绘制数字 → 范围框改用上下箭头按钮，非自定义范围禁用而非只读（并补 disabled 文字色）；② `range_hint` 原来只占一列导致窄宽下折行重叠 / 挤出底栏 → 改为整行；③ 底栏默认 300 px 会裁掉底部按钮，改为 380 px 并增加可用的最小高度下限（恢复的 222 px 也会被钳到可用下限）；④ 英文「A/B Cursor Range」「Threshold / Compare」与表头被裁 → 组合框按 `fontMetrics` + 80 px 设最小宽，表头按 + 24 px 抬列宽；⑤ `apply_theme()` 重新 polish 会把 QSS `min-width` 写回，主题切换后需再次 `form.refit_widths()`；⑥ 单数 `1 event`。
  - **核心交互**（`tests/test_event_search_panel.py` + `tests/test_event_search_annotations.py` 的 31 项测试覆盖）：非模态不阻塞主界面、单击高亮、双击上下文定位（默认 ±10 s）、条件改动保留旧结果并标「待更新」、后台进度 / 取消 / 防旧结果覆盖、A/B 范围固化、数据源变化失效、历史 / 常用复用、完整 CSV、排序不截断、标注 → `.fbc` 工程 → HTML 报告往返一致。
- **真实 GUI 截图验收（cocoa，从真实 MainWindow 的分析菜单 QAction 打开）**：
  - `tmp/es_visual.py` 使用隔离 HOME / 配置 / 日志 / TMPDIR，真实 `MainWindow` + `QTest`；流程覆盖停靠、紧凑、条件折叠、双击上下文、A/B 范围、浮窗拖动（QMouse）、缩放、置顶、重新停靠、关闭重开、深浅主题、中英切换、阈值 / 边沿模式。
  - 本轮最终截图 22 张在 `tmp/event-search-accept/after-fix5/`（tmp 已忽略）。精选 8 张已复制到 [`docs/assets/event-search-acceptance/`](assets/event-search-acceptance/)：停靠深色中文、紧凑、条件折叠、浮窗、缩放并置顶、浅色中文 A/B、浅色英文、深色英文阈值。全流程 `events=4` 检索、A/B 范围值 0.100–0.500 s、阈值 1 event、边沿 2 events、浮窗关闭重开几何 `(990, 370, 1040, 620)` 一致。
  - **DPI**：125% 真机 cocoa（本机可用屏 768 逻辑高）窗口被系统限制到约 708–746 逻辑高，而主窗口 `minimumSizeHint=921` → 底部 dock 被整个窗口裁切（`container.height()==380`、`minimumHeight()==380` 但主窗高度不够；不是面板内部折行）。同一 125% 下真实浮窗 1040×620（1300×775 像素）与 1500×900 逻辑尺寸的离屏 125% / 150% / 200% 渲染均完整、无裁切。该 DPI 小屏现象属于整窗高度不足，本轮未改全局主窗布局。
- **全量验证（2026-12-23，全部真实执行，日志在 `tmp/event-search-accept/`）**：
  - 针对性：`.venv/bin/python -m pytest tests/test_event_search_panel.py tests/test_event_search_annotations.py -q` → **31 passed in 3.38s**（`targeted-final.log`）。
  - Rust：`DYLD_FALLBACK_LIBRARY_PATH=/opt/anaconda3/lib RUST_TEST_THREADS=1 cargo test` → **212 passed, 4 ignored, 0 failed**（112 + 96 + 4，`cargo-test.log`）。
  - 全量 Pytest：`.venv/bin/python -m pytest tests/ -q` → **239 passed in 83.24s**（`full-pytest.log`）；单独复核 `test_commercial_menu_ui.py` + `test_n11_golden_gate.py` + `test_v100_ui_redesign.py` → **12 passed in 5.22s**（`gates-i18n-commercial-n11.log`，含 i18n 零 CJK 泄漏、商业菜单、N11 黄金门禁）。
  - Acceptance：`.venv/bin/python tests/acceptance.py` → **通过 56/56**；`QT_QPA_PLATFORM=offscreen .venv/bin/python gui/main.py --selftest` → `SELFTEST_OK version=2.0.2 kernel=yes`；`--selftest-plot` → `PLOT_OK series=5 modes=3 time_formats=4 ... tri=96/96 ...`；退出码全 0（`acceptance-selftests.log`）。
  - 双模式导入：`cd gui && python -c "import event_search_*"`（8 模块）与 `from gui import event_search_*` 都通过；`git diff --check` 退出 0；`compileall` 通过。
- **未验证 / 已知问题**：
  - 上述 125% 真机 + 768 逻辑高小屏的整窗底部裁切（工作区文件未删 / 窗口未最小化可复现）；1.5× / 2.0× 只做了离屏 1500×900，未在真机大屏复验。
  - 仅 macOS cocoa + Qt offscreen；Windows / Linux 原生窗口管理器行为、Windows 打包未实机验证（spec 已登记全部 8 模块，双导入通过）。
  - 本轮没有 commit / push，也没有构建发布包。
- **未来演进设计评估（仅文档，未实施）**：[`docs/EVENT_SEARCH_EVOLUTION.md`](EVENT_SEARCH_EVOLUTION.md)。建议保留 `SearchQuery` 作单信号快速入口，新增版本化 `EventRule`：Rust 两阶段求值（叶子区间 → 布尔 / 有界时序）→ 迟滞 → 短暂中断合并 → 最短持续，再讨论自动依赖 / 上下文加载、对比 / 分类 / 筛选 / 批量标注与规则版本复用。本轮不扩大代码范围。后续 **P0–P4 已列入 [`docs/ROADMAP.md`](ROADMAP.md)「事件检索后续演进」小节，当前均未开始**。

## 1. 当前工作状态

- 主仓 `/Users/wuzeqin/Projects/fast_blf_converter`，分支 `main`。**第 0、1、2、3、4 阶段（含 4.1–4.7）已全部验收通过、独立提交并推送到 GitHub**。最近功能提交 `383b063`，HEAD / ahead 数以 `git status` 和 `git log` 为准。
- 2026-12-21 用户明确授权每项验收通过后本地提交并推送到 GitHub。同步更新本地 `docs/EXECUTION_PROTOCOL.md` 第 11 节旧 push 规则，保留其余原始内容及未跟踪状态；Roadmap 持久化新授权。
- 旧 scratch worktree `/Users/wuzeqin/.hermes/cache/scratch/blf-review.ytQB08/tree`（detached `636d02e`）仍保留 5 个原始未提交文件。其备份 `.git/blf-perf-work-checkpoint.fAV8ob/` 已逐文件比较一致，2.0a/b 已从备份移至主仓继续开发。旧 worktree 未修改。
- 完整 2.4M CAN 帧数据备份 `.git/blf-perf-fixture.rN4xmL/`，包括 BLF、DBC 和带 SHA256 的 manifest。可用 `tests/make_plot_perf_fixture.py --out-dir <dir>` 重建。压测数据不入 Git。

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

## 3. Checkpoint — 2.0 GUI 性能基线完成

- `f2e9f65`：24 信号合成数据和独立 python-can/Rust oracle；原生 `FBLF_PLOT_PERF=1` 计时；真实 `MainWindow` 驱动及小样本自动化回归；基线 JSON `docs/performance/baseline.json`。
- 基线以 Release 内核、Qt offscreen、窗口 1440×900、实际视口 1109×826、DPR 1.0、车道模式、统一数据 SHA256、每项 20 次预热操作测定。冷启动与交互分开统计，FPS 仅为绘制时间倒数估算。
- 2,400,000 帧、24 信号、24/24 电压/电流最大/最小黄金尖峰经全域及独立窄窗校验通过。进程 RSS 峰值 338.0 MiB。
- P50（ms，按单次 query / transfer / paintEvent 样本计算）：

| 交互 | Rust Query | PyO3 Transfer | Qt paintEvent（含路径构建） | 交互完成延迟 |
|---|---:|---:|---:|---:|
| Zoom | 38.933 | 0.629 | 518.912 | 1677.236 |
| Pan | 65.429 | 0.768 | 1336.523 | 1418.523 |
| Hover | — | — | 1288.677 | 1300.039 |
| Cursor A | — | — | 142.909 | 1354.930 |
| Cursor B | — | — | 62.514 | 1351.337 |

游标移动没有 native view 调用；基线高清查询仍同步执行，过期异步请求项将在 2.3 验证。完整 P50/P95/P99、均值、逐交互累计、路径缓存与绘制次数、冷启动记录均在 JSON。

## 4. 验证命令及证据

当前主仓使用 `tmp/goal-validation/verify.py`，这是旧验收 runner 的本地副本，只适配授权工作目录、Cargo cache 路径以及 Git stderr 单独保存，原 runner 未修改，测试命令及门禁不变。日志和本地 runner 在忽略目录 `tmp/goal-validation/`。

```sh
HOME=/Users/wuzeqin CFFIXED_USER_HOME=/Users/wuzeqin .venv/bin/python tmp/goal-validation/verify.py sol-<LABEL> [--build]
.venv/bin/python -m pytest -q tests/test_plot_perf_benchmark.py tests/test_plot_perf_fixture.py
.venv/bin/python tests/bench_plot_perf.py --fixture-dir .git/blf-perf-fixture.rN4xmL --output docs/performance/baseline.json --repeat 20
```

- `sol-prechange/run-ghfmop0g`：Release/Debug 构建通过，Rust 198 + ignored 4、Pytest 99、Acceptance 56、9 项 GUI 自检通过。
- `bench/targeted-final.log`：2/2；`bench/full-final.log`：全量压测退出 0，24/24 尖峰通过。
- `sol-perf-baseline/run-teu8d2ya`：Rust 198/198 + ignored 4/4、Pytest 100/100、Acceptance 56/56、9 项 GUI 自检全通过。两个 runner 的 Git guard 原始返回 1，原因是首次 `git status` 合并 stderr 中的两行 Xcode 环境诊断；逐字节比较 Git diff、HEAD diff、排除诊断后的 porcelain 状态均完全一致，独立 Git guard 通过。已在本地副本将 Git stderr 单独写日志，保持 Git stdout 精确比较。
- `git diff --check` 通过。禁止裸 `cargo build` 加载扩展，Rust 改动使用上述 `--build` 或 `scripts/dev_install.sh release`。Rust 测试需 `DYLD_FALLBACK_LIBRARY_PATH=/opt/anaconda3/lib RUST_TEST_THREADS=1`。GUI 测试隔离 HOME、配置、日志、TMPDIR；Qt `offscreen`。
- 测试历史注意：真实预览初始时间窗口只显示前 2 秒或 2%，黄金全域校验先点击 Fit All；不能 monkeypatch 只读原生 `PlotSession.view`；基准通过透明 Python 代理收集 `_perf_ns`，不改原生实例。

## 5. 历史 Checkpoint — 2.1 首轮停止与回滚

尝试为 Rust 会话增加独立 `view_keys` 子集查询，GUI 按实际滚动视口查询和绘制，保留原 active 集合；全图/CSV 导出显式获取完整信号，屏外数值读数通过异步小窗口查询维持。新增原生/Qt 测试，初次针对性测试发现嵌入式 CSV 导出仍使用裁剪缓存，修复后相关 8 项测试全部通过。全量性能结果如下（每项 20 次，数据 SHA、视口、DPR、操作序列与 2.0 一致）：

| 指标（P50 ms） | 2.0 基线 | 2.1 首测 | 2.1 针对性修复后 |
|---|---:|---:|---:|
| Zoom Rust Query | 38.93 | 6.57 | 6.60 |
| Pan Rust Query | 65.43 | 16.44 | 17.78 |
| Zoom 完成延迟 | 1677.24 | 1548.33 | 1554.81 |
| Pan 完成延迟 | 1418.52 | 1298.94 | 1293.58 |
| Hover 完成延迟 | 1300.04 | 2541.31 | 1515.34 |
| Cursor A 完成延迟 | 1354.93 | 2573.22 | 1662.54 |
| Cursor B 完成延迟 | 1351.34 | 2569.88 | 1669.42 |

- 两次 2.4M 帧全量压测均退出 0，24/24 黄金尖峰通过；波形查询从 24 条降到 8 条。峰值 RSS 338.0 → 346.0 → 350.6 MiB。
- 第一次性能失败的证据：屏外读数完成触发额外画布更新，Hover/A/B 交互 P50 完成延迟约翻倍。针对性修复只取消屏外读数回调主动调用画布 `update()`，针对性 8/8 复验通过。
- 第二次性能失败的证据：读数面板/浮层联动仍产生额外 paintEvent（Hover 20→40、A/B 各 40→60），Hover/A/B 完成延迟较基线仍分别上升约 17% / 23% / 24%。Qt paintEvent 的累计耗时与 P95 完成延迟亦保存在 JSON。根据 `EXECUTION_PROTOCOL.md` 第 10 节，禁止第三轮继续修复；2.1 未进入全套门禁或功能提交。
- 完整证据目录 `tmp/goal-validation/sol-viewport-target/`：`targeted.log`、`targeted-retry.log`、`targeted-perf-retry.log`、`viewport.json`、`viewport-retry.json`、`benchmark.log`、`benchmark-retry.log`。`rollback/tracked.patch` 保存被回滚的 5 个跟踪文件修改；`rollback/` 内对应路径保存 3 个新增文件与原 Git 状态，已通过 `git apply --check`。仅回滚本步文件，接手时未跟踪的 `docs/EXECUTION_PROTOCOL.md` 和旧 worktree 原样保留。
- 回滚后主仓源码与 2.0 验收提交一致，Release 内核重新构建并通过加载及 API 检查，2.0 基准 smoke/fixture 2/2 重新通过，日志见 `rollback/build-release.log`、`rollback/targeted.log`。

## 6. Checkpoint — 2.1 恢复后验收通过

- 用户明确授权新方案，恢复原 Roadmap 与两次失败停止规则。提交 `4b9f79e`，恢复有界作用域视口查询与完整导出，浮层仅在显示内容或可见性变化时调整布局，避免重复 `adjustSize()` / `raise_()` 导致画布重绘。
- 恢复前基线：`sol-viewport-resume-baseline/run-ym7gliid`，Rust 198+4、仓库正式 Pytest 100、Acceptance 56、9 项自检均通过。首次 runner 自动发现 `tmp/.../rollback/tests` 中两份历史回滚测试，导致总计 100 passed / 2 archived failed；两项失败均为已回滚 API 不存在。已将本地 runner 的 Pytest 命令改为仓库 README 的 `pytest tests/ -q`，覆盖全部正式测试并保留原始证据。
- `sol-viewport-resume/targeted.log` 21/21 通过；`docs/performance/viewport.json` 为完整同口径 2.4M 帧、24 信号、20 次复测，24/24 黄金尖峰通过，波形查询 24→8 条，屏外数值仅查至多 9 个桶。
- 与 2.0 基线相比的 P50 完成延迟（ms）：Zoom 1677.2→1499.3，Pan 1418.5→1292.9，Hover 1300.0→1272.8，Cursor A 1354.9→1325.8，Cursor B 1351.3→1322.3；各操作 P95/P99 亦下降，绘制次数 40/20/20/40/40 与基线一致。RSS 峰值 338.0→341.2 MiB。离屏性能数据的适用范围见第 3 节。
- `sol-viewport-resume-acceptance/run-jjic98ud`：Release/Debug 构建、Rust 198/198 + ignored 4/4、Pytest 103/103、Acceptance 56/56、9 项离屏自检、Git guard 全部通过，退出 0。

## 7. Checkpoint — 2.2 像素封顶与缩放精化通过

- 提交 `e46ac51`。`gui/plot_resolution.py` 统一原生查询和缓存渲染的物理像素预算，概览/缩放精化均按实际绘图区宽度，密集缓存/静态数据每像素保留 min/max，散点绘制至多 2 个极值点。保留左右锚点、源缓存及读数/导出语义；静态合并的可选 mean 描线采用源桶均值等权计算。
- `sol-pixel-resolution/targeted.log` 17/17 通过；`docs/performance/resolution.json` 记载同口径 24/24 黄金尖峰通过，高清查询 1109→1025 桶。相比 2.1，P50 完成延迟（ms）Zoom 1499.3→1422.5，Pan 1292.9→1256.5，Hover 1272.8→1238.1，A 1325.8→1286.4，B 1322.3→1288.2；所有 P95 均下降，Zoom/B P99 各有约 0.7% 波动，RSS 341.2→332.2 MiB。
- `sol-pixel-resolution-acceptance/run-l6leynb5`：Rust 198+4、Pytest 106/106、Acceptance 56/56、9 项离屏 GUI 自检、Git guard 全通过，退出 0。

## 8. Checkpoint — 2.3 动静分离及异步精化通过

- 提交 `1f9016c`。`plot_render_buffer.py` 静态波形层仅覆盖实际滚动视口；动态泳道顶条、十字及游标复用底图。`plot_refinement.py` 以不可变请求、80ms 防抖、后台单飞 latest-only 队列精化，按版本、会话、时间范围、口径和信号范围校验结果；完整导出仍使用当前有效窗口缓存。
- `sol-async-refinement/targeted.log` 初测 24 通过/1 失败，单桶枚举 CSV 被误改为高清桶，修复后 25/25。第一轮全量性能测量 `refinement.json` 的 Pan 完成延迟 P50 增加 32.8%，原因是新增粗预览的 joined QPainterPath 栅格化成本。独立 `raster-profile.log` 1025 桶 joined 107.1ms、同线段批量 3.5ms。定向修复只加速不透明实线，保留透明/虚线的原描线语义，实测像素端点与间断校验通过。`targeted-perf-retry.log` 26/26。
- 最终同口径证据 `docs/performance/refinement.json`、本地 `refinement-retry.json`，24/24 黄金尖峰、正常 40/40 高清请求应用、特意阻塞的旧请求丢弃 1/1；Hover/A/B 共计 100 次 paintEvent 均命中 backing 缓存，0 次重建。P50 完成延迟较 2.2（ms）：Zoom 1422.5→305.0，Pan 1256.5→303.3，Hover 1238.1→31.5，A 1286.4→30.5，B 1288.2→31.4。Zoom Rust 每交互累计 12.1→16.3ms，屏外点查尾部有 <2.5ms 波动，整体交互延迟各 P50/P95/P99 显著下降；RSS 332.2→339.7 MiB。
- `sol-async-refinement-acceptance/run-6geggl97`：Release/Debug 核心加载、Rust 198+4、Pytest 109/109、Acceptance 56/56、9 项离屏自检与 Git guard 全通过，退出 0。

## 9. 历史 Checkpoint — 2.4 首轮失败回滚

- 尝试保留原生 `view`/`view_keys`，新增 `view_packed`/`view_keys_packed` 原生端 native-endian f64 字节列，`gui/plot_transport.py` 转成只读 memoryview，数值/时间列共享缓存；单独的位级对比、Unix 坐标/读数及原生压测 smoke 通过。
- 首次 `sol-packed-transport/targeted.log` 23 passed / 5 failed，缺少统计时 `_series_range` 的 `cache.mins + cache.maxs` 对 memoryview 不支持，Qt paintEvent 异常最终产生进程退出 134。针对性修复为直接遍历两列求极值，复验 `targeted-retry.log` 27 passed / 1 failed，退出 1。剩余 `tests/test_dbc_enum_gui.py::test_real_hover_uses_frames_not_view_mean` 第 117 行既有断言直接比较 `(bucket.mins, bucket.maxs, bucket.means)` 与 Python `list` 元组，memoryview 与 list 的等值比较失败。该断言用于保证真实枚举读数与桶均值语义，未修改。依据两次失败停止规则回滚，不进入性能全量或功能提交。
- `tmp/goal-validation/sol-packed-transport/rollback/tracked.patch` 保存 12 个跟踪文件改动，`rollback/gui/plot_transport.py`、`rollback/tests/test_plot_transport.py` 保存新增文件，`status-before.txt` 保存原 Git 状态；`git apply --check` 通过。接手前文件均保留，源码回到 `df913db`。
- 回滚 Release wheel 重建通过，真实会话检查 `view_packed` 不存在、`view_keys` 保留。`rollback/targeted.log` 19/19（异步精化、像素封顶、视口裁剪、基准 smoke、枚举 GUI 与导出），退出 0。
- 回滚记录提交 `1a08f2e`，已推送至 GitHub `origin/main`。

## 10. Checkpoint — 2.4 恢复后验收通过

- 用户明确继续 2.4。提交 `778cc17`，原生接口新增 packed f64 字节列并保持列表接口。GUI `PackedColumn` 持有只读 memoryview，支持索引、迭代、共享切片及与现有 list 的数值等值比较；Unix 时轴偏移只生成一次共享只读列。既有枚举第 117 行断言未修改。
- `sol-packed-resume/targeted.log` 29/29 通过，原生 4 种时间格式、空 scope、零宽、NaN/锚点位级等值、只读列共享及旧测试通过；同口径 `docs/performance/transport.json` 24/24 尖峰、40/40 高清精化应用、过期丢弃 1/1，所有实测查询采用 packed 编码。
- 相比 2.3，每交互 PyO3 Transfer P50（ms）Zoom 0.632→0.069，Pan 0.648→0.072，Hover 0.048→0.031，A 0.042→0.031，B 0.044→0.031。整体交互完成延迟 P50（ms）Zoom 305.0→299.5，Pan 303.3→299.6，Hover 31.5→30.6，A 30.5→30.9，B 31.4→31.4；B P99 33.8→41.4ms，其他尾部波动完整记录在 JSON。RSS 339.7→346.1 MiB。
- `sol-packed-resume-acceptance/run-ewq0mali` Release/Debug 构建、Rust 198+4、Pytest 112/112、Acceptance 56/56、9 项离屏自检、Git guard 全通过，退出 0。

## 11. Checkpoint — 第二阶段性能优化与最终复测全部通过

- `44fc3a0` 持久化 `docs/performance/final.json`、`comparison.json` 及可复现基准/比较器。命令：`.venv/bin/python tests/bench_plot_perf.py --fixture-dir .git/blf-perf-fixture.rN4xmL --output docs/performance/final.json --repeat 20 --stability-cycles 4`，然后 `.venv/bin/python tests/compare_plot_perf.py docs/performance/baseline.json docs/performance/final.json --output docs/performance/comparison.json`。数据 SHA、窗口/DPR、环境、交互数、高精度查询时间范围逐项相同。
- 主压测 P50（ms，Rust/PyO3/Qt 为单次样本，完成延迟为单次交互）对比：

| 交互 | Rust Query 原→终 | PyO3 Transfer 原→终 | Qt paintEvent 原→终 | 交互完成原→终 |
|---|---:|---:|---:|---:|
| Zoom | 38.933→7.644 | 0.629→0.038 | 518.912→48.266 | 1677.236→300.031 |
| Pan | 65.429→7.923 | 0.768→0.044 | 1336.523→51.732 | 1418.523→302.551 |
| Hover | —→0.541 | —→0.034 | 1288.677→7.302 | 1300.039→32.870 |
| Cursor A | —→0.491 | —→0.029 | 142.909→5.695 | 1354.930→28.165 |
| Cursor B | —→0.434 | —→0.025 | 62.514→5.619 | 1351.337→29.419 |

- 全部交互的完成延迟 P50/P95/P99 显著下降，100 次 Hover/A/B 绘制静态层全命中。主压测 RSS 峰值 338.0→353.8 MiB，当前数据只代表统一 Qt offscreen 环境；FPS 为绘制时间倒数估算，完整结果见 JSON。
- 额外 3 轮 × 4 个循环，每循环 12 次交互（144 次），另有 1 个预热循环。48/48 高清精化成功，24/24 黄金尖峰再校验通过。金字塔 20.343 MiB、波形/标签/几何缓存 8/15/8、backing 3.494 MiB 完全稳定。RSS 当前值预热 354.06、三轮 358.03/358.06/358.45 MiB；Python live heap 0.590→0.666 MiB。正常 `clear_session()` 后金字塔、活动信号、波形/标签/几何/backing 全部归零，Python live heap 0.187 MiB；RSS 仍约 358.45 MiB（进程分配器/Qt 驻留内存），未观察到持续明显增长或 OOM；本次测试范围为上述固定循环。
- `sol-final-perf/targeted.log` smoke 1/1，比较器测试 1/1；`sol-final-perf-acceptance/run-t99doxgg` Rust 198+4、Pytest 113/113、Acceptance 56/56、9 项离屏自检、Git guard 全通过。

## 12. 第三阶段进度

- **3.1 全视图统一实时读数面板**（commit `850fba7`）：`gui/plot_live_readouts.py`（底部可折叠表格与摘要条、设为 A/B）、`gui/plot_xy_readout.py`（X-Y 零重解码最近样本时间检索）、同步 `gui/plot_view.py`、`gui/plot_xy.py`、`gui/i18n.py`、`packaging/FastBLFConverter.spec`。`tests/test_plot_live_readouts.py` 2/2；全量门禁 `sol-31-live-readouts/run-d7eiflvb` 通过。
- **3.2 全视图通用曲线颜色修改入口**（commit `2f1250d`）：新增 `gui/plot_color_actions.py`，全视图改色与实时同步；`sol-32-color-sync/run-0p_x63eu` 通过。
- **3.3 合并“视图”和“参考线”窗口并支持拖动与置顶**（commit `9b21443`）：新增 `gui/plot_view_panel_window.py`，双 Tab 合并、自由拖动、置顶开关与折叠排版修复；`sol-33-view-ref-window/run-tyqmm_jv` 通过。
- **3.4 自定义 Y 轴范围**（commit `b9ee9e4`）：新增 `gui/plot_y_range.py`，全视图 Y 轴右键设范围/自动恢复、锁定与双击复位；`sol-34-y-range/run-m98knv6u` 通过。
- **3.5 信号列表搜索增强**（commit `2d34d2d`）：新增 `gui/signal_search.py`，模糊匹配与 `*`/`?` 通配符；`sol-35-signal-search/run-5przkr29` 通过。
- **3.6 导出配置保存为默认**（commit `96a0348`）：新增 `gui/export_defaults.py`，默认导出配置与输出目录规则持久化与自动恢复；`sol-36-export-defaults-retry/run-dfdftjmx` 通过。
- **3.7 一键复制波形高清图到剪贴板**（commit `4b892e1`）：新增 `gui/plot_clipboard.py`，高 DPI 无按钮截图写入剪贴板与 1.5s 提示；`sol-37-clipboard/run-v_umxtbu` 通过。
- **3.8 泳道高度按需拖拽调节 + 一键恢复等高**（commit `7cc19b2`）：新增 `gui/plot_lane_heights.py`，分隔线拖拽、48px 最小高度、相对比例记忆与一键等高；`sol-38-lane-heights/run-agtz23fr` 通过。
- **3.9 双击泳道弹出独立大图窗口**（commit `9861269`）：新增 `gui/plot_lane_popup.py`，直接复用主画布 `PlotSession` 与金字塔缓存（零重解码/零数组复制），默认双向同步时间窗与 A/B 游标，支持“同步主视图/解除联动”开关、全屏与 `Esc` 关闭。`tests/test_plot_lane_popup.py` 1/1；全量门禁 `sol-39-lane-popup/run-9bltaxuu` Rust 198+4、Pytest 130/130、Acceptance 56/56、9 项离屏自检全部通过（Git guard 仅因外部新增未跟踪设计附件，工作区 diff 一致）。
- **Checkpoint — 第三阶段全部 9 项 UI 功能完成**，进入第四阶段 4.1–4.7（面向 AI Agent 的低 Token CLI / SKILL / MCP）。

## 13. 第四阶段进度

- **4.1 无界面 CLI：`inspect`**（commit `36980b0`）：新增 `cli/` 包与统一 JSON Schema v1.0；`sol-41-cli-inspect/run-ig7rcowg` 通过。
- **4.2 无界面 CLI：`stats` / `eval`**（commit `ce34ed1`）：Rust `window_stats` 与 `cli/cmd_stats.py`；`sol-42-cli-stats/run-peorpmn3` 通过。
- **4.3 无界面 CLI：`find-events`**（commit `4470f22`）：Rust `PlotSession.find_events` + `cli/cmd_events.py`；`sol-43-cli-events/run-6dr24zb1` 通过。
- **4.4 无界面 CLI：`slice`**（commit `7bc00a6`）：`cli/cmd_slice.py`；`sol-44-cli-slice/run-9ynbmb21` 通过。
- **4.5 无界面 CLI：`export-report`**（commit `b589c8c`）：`gui/report_html.py`、`cli/cmd_export.py`；`sol-45-cli-export/run-68o0z2z7` 通过。
- **4.6 通用 AI 配套 `SKILL.md`**（commit `fd940a3`）：`skills/fast-blf-analysis/SKILL.md`、`tests/test_ai_skill_doc.py`；`sol-46-ai-skill/run-p891sflr` 通过。
- **4.7 极薄 MCP Server + 文档 + 端到端测试**（commit `383b063`）：新增纯标准库 stdio MCP Server `cli/mcp_server.py`（及 `python -m cli mcp`）、接入指南 `docs/AI_MCP_GUIDE.md`、综合测试 `tests/test_ai_mcp_server.py`（3/3，覆盖 5 工具 Schema、真实子进程 JSON-RPC 2.0 握手与全工具调用/错误处理、CLI 与 MCP 输出一致性及紧凑字节预算）。最终全量门禁 `sol-47-ai-mcp-final/run-p3wx7zvs`：Rust 201+4、Pytest 144/144、Acceptance 56/56、9 项离屏自检、Git guard 全部通过（rc=0）。
- **Final Checkpoint — 本轮 Roadmap 第 0–4 阶段全部完成并推送 `origin/main`**。后续如需实施下一版本（N1–N11），参见 `docs/ROADMAP.md#下一版本规划`。

## 14. 下一版本（阶段 A–D + U1–U5）进度

- **A0 全量基线**（HEAD `74f5eca`，`sol-a0-baseline`）：Release/Debug 构建、Rust 201+4、Pytest 152/152、Acceptance 56/56、9 项离屏自检、Git guard 全部通过（rc=0）。
- **N1 安全升级与兼容基线**：
  - `crates/fast_blf_core/Cargo.toml` 升级 `serde_json = "1.0.157"`，`Cargo.lock` 唯一解析 `serde_json v1.0.157`（覆盖 RUSTSEC-2026-0649 / RUSTSEC-2026-0650），同步填充 `tmp/goal-validation/cargo` 离线缓存并重新生成 `THIRD_PARTY_NOTICES.md`（`--check` 通过）。
  - `crates/fast_blf_core/src/computed.rs` 新增 `parse_computed_spec`（128 KiB 体积上限、迭代式 JSON 嵌套深度 ≤64、`#[serde(deny_unknown_fields)]`、AST 深度 ≤32 / 节点数 ≤1024 / 窗口 ≤100,000），接入 `lib.rs` 与 `plot_session/mod.rs`。
  - `gui/computed_expr.py` 增补公式长度（16 KiB）与编译后 AST 深度/节点数校验；`cli/schema.py` 新增 v2 错误码与 `loads_bounded` 并接入 `cli/mcp_server.py`、`cli/cmd_export.py`。
  - 新增 `tests/test_n1_security_baseline.py`（6/6）及 Rust `computed` 2 项安全单测；全量门禁 `sol-n1-security/run-yt_seaxb`：Release/Debug 构建、Rust 203+4、Pytest 158/158、Acceptance 56/56、9 项离屏自检、Git guard 全部通过（rc=0）。
  - 同步在 `docs/ROADMAP.md` 登记用户新增专项 UI 体验修复 U1–U5 及延后项 R1（`plot_view.py`/`main.py` 瘦身至 2000–3000 行，下阶段单独处理）。
- **U1 Windows 界面显示效果优化**（接续 commit `52767f2`）：
  - 新增 `gui/platform_polish.py`（并在 `packaging/FastBLFConverter.spec` 注册），涵盖 Windows 分数 DPI `PassThrough`、DirectWrite `PreferVerticalHinting` 与 9.75pt 字号对齐、Windows 优先 `Segoe UI Variable / Segoe UI`（中文回落 `Microsoft YaHei UI`）与 `Cascadia Mono / Consolas` 等宽字体栈、深浅双主题全量 Fusion `QPalette` 同步、DWM 深/浅色标题栏与 Win11 标题栏/边框底色融合（带全局事件过滤器自动覆盖全部顶层窗口与弹窗）、Windows 精修 QSS overlay；替换 `plot_selected_list.py` 与 `plot_view.py` 硬编码等宽字体为 `theme_loader.mono_font_family()`，同时修复 `_cached_font_families()` 在无 `QApplication` 时的安全降级。
  - 新增 `tests/test_u1_windows_polish.py`（7/7）；验证门禁 `sol-u1-windows-polish/run-cvsssvp5`（Pytest 165/165、Acceptance 56/56、selftest / selftest-config / selftest-plot、Git guard 全通过）。
- **U2 图例「信号名 / Y 值」列宽可调**（接续 commit `a987b05`）：
  - `gui/plot_selected_panel.py` 新增 `_LegendColResizeHandle` 拖曳句柄，表头「信号名 / Y 值」支持实时拖动调宽、安全边界夹紧、双击恢复默认及 `ui_prefs.v1`（`legend_val_col_width`）持久化；`gui/plot_selected_list.py` 委托与列表同步支持 `set_val_col_width()` 并按列宽对齐绘制。
  - 新增 `tests/test_u2_legend_columns.py`；验证门禁 `sol-u2-legend-cols/run-mkvg85ep`（Pytest 166/166、Acceptance 56/56、selftest-plot、Git guard 全通过）。
- **U3 弹出的框全部支持调整大小**（接续 commit `671ded0`）：
  - `gui/platform_polish.py` 新增 `FramelessResizeController` 与 `_CornerResizeGrip`（八方向边缘缩放 + 右下角拖拽手柄）；接入 `ViewRefFloatingWindow`、`CurveStylePopover`、`ViewStylePopover` 并记住用户缩放尺寸；解除 `AboutDialog`、`ExportProgressDialog` 固定宽度/最大宽度限制并为关键对话框开启 `setSizeGripEnabled(True)`。
  - 新增 `tests/test_u3_resizable_popups.py`；验证门禁 `sol-u3-resizable-popups/run-776kzzqf`（Pytest 168/168、Acceptance 56/56、selftest-plot、Git guard 全通过）。
- **U4 信号标签折叠按钮图标修复**（接续 commit `ddf2a8a`）：
  - `gui/icons.py` 补齐 `"chevron-up"`、`"more-v"`、`"check-all"`、`"clear"` 矢量图标绘制分支；`gui/plot_minimap.py` 完善 `SignalChipStrip.btn_collapse` 展开/折叠双态提示。
  - 新增 `tests/test_u4_signal_chip_collapse_icon.py`；验证门禁 `sol-u4-chip-icon/run-411649l9`（Pytest 170/170、Acceptance 56/56、selftest-plot、Git guard 全通过）。
- **U5 实时读数弹出独立悬浮窗 + 全列可调列宽**（接续 commit `4a1a869`）：
  - `gui/plot_live_readouts.py` 取消末列强制拉伸（`setStretchLastSection(False)`）、为表头增加列分隔线、支持双击表头自适应宽度及 `ui_prefs.v1`（`live_readout_col_widths`）持久化；新增 `btn_popout` 与浮动模式（解除 126px 固定高）。
  - `gui/plot_view.py` 与 `gui/plot_lane_popup.py` 接入 `readout_popover`（`ViewRefFloatingWindow`，默认 760×280，支持八方向缩放、置顶、关闭自动回到底部）。
  - 新增 `tests/test_u5_live_readouts.py`；验证门禁 `sol-u5-live-readouts/run-frtl8eoe`（Pytest 172/172、Acceptance 56/56、selftest / selftest-plot、Git guard 全通过）。
  - **专项 UI 体验修复 U1–U5 全部验收完成**。
- **N2 共享 v2 请求/响应服务与 inspect 低 Token 升级**（接续 commit `5af9a21`）：
  - Rust 内核：`crates/fast_blf_core/Cargo.toml` 声明 `regex = "1"`；`decoder.rs` 与 `lib.rs` 为 `SignalPlan` 提取 DBC `CM_ SG_` 注释并在 `scan()` / `parse_dbc()` 按需导出，同时暴露 `compute_source_identity`（复用 `frame_cache::compute_cache_key`）与线性时间 `regex_match_indices`（256 字节模式上限 + 1 MiB DFA 预算）。
  - Python v2 服务：`cli/v2_schema.py`（包络、错误码映射、64 KiB 紧凑预算、窗口时间换算）、`cli/v2_context.py`（`ContextManifest` 与 NDJSON 片段原子持久化及 `STALE_CONTEXT` 校验）、`cli/v2_inspect.py`（全量 DBC+观测目录合并、`\d+ → {N}` 同单位跨报文 `count >= 3` 折叠、5 维度 AND 筛选、按需字段与 512/64 截断传播）、`cli/v2_service.py`（统一服务入口）及 `cli/main.py`（`--schema-version 2.0`、`--request`、结构化解析错误、保留 v1.0 兼容）。
  - 新增 `tests/test_n2_v2_inspect.py`（5/5，通过 `ai_interface_v2.schema.json` Draft 2020-12 校验）；全量回归 Rust 203/203、Pytest 177/177、Acceptance 56/56、`--selftest` / `--selftest-plot` 全通过。
- **N3 filter 精确片段**（接续 commit `067be7a`）：
  - Rust 内核：新增 `crates/fast_blf_core/src/v2_expr.rs`（v2 声明式 AST 白名单、三值逻辑、DBC 枚举标签精确反查、分段 ZOH 对齐与 `max_gap_s`、`extract_filter_segments` 精确 `[start, end)` / 末点 `end_inclusive=true` 区间提取，并预置全量 5 类 v2 函数算子）与 `crates/fast_blf_core/src/plot_session/v2_ops.rs`（`PlotSession.v2_origin` / `v2_filter`）。
  - Python 服务：新增 `cli/v2_session.py`（支持 BLF+DBC 与 MDF 的 v2 会话及 AST 信号/glob 展开）、`cli/v2_expr_parse.py`（受限文本→v2 AST 解析器，支持 `if(...)` 与枚举文本比较，零 `eval`）、`cli/v2_filter.py` 并接入 `cli/v2_service.py`、`cli/main.py`（`filter` 子命令）。
  - 测试：Rust `v2_expr` 3/3 + `tests/test_n3_v2_filter.py` 3/3（黄金多片段、未知枚举码、绝对时间窗、跨进程截断页复用完整 NDJSON 选区、空命中及错误码，全部通过 Schema 2020-12 校验）；回归 Rust 206/206、Acceptance 56/56、`--selftest` / `--selftest-plot` 全通过。
- **N4 类 Excel 声明式公式库与命名计算变量底座**（接续 commit `8000fd3`）：
  - Rust 内核：`plot_session/v2_ops.rs` 新增 `PlotSession.v2_derive`（按片段重置状态机求值、自动构建金字塔与统计并注册到 `state.computed`，支持同批次与跨进程链式引用）；`v2_expr.rs` 补齐 5 类函数与空值/缺口/循环单测。
  - Python 服务：新增 `cli/v2_derive.py`（拓扑排序、循环检测、通配符展开、manifest 持久化与 `replay_derived_into_session`）、`cli/v2_variables.py`（`VariableStore` 稳定 key、重命名保引用、依赖拓扑、上游失效 `downstream_dependents`、DBC SHA-256 指纹绑定自动恢复与异构 DBC 候选匹配）；接入 `cli/v2_filter.py`、`cli/v2_service.py` 与 `cli/main.py`（`derive` 子命令）。
  - 测试：Rust `v2_expr` 4/4 + `tests/test_n4_v2_derive.py` 3/3（通过 Schema 2020-12 校验且保留 v1 `diff` 导数兼容）；回归 Rust 107 lib、Pytest 23/23、Acceptance 56/56、`--selftest` / `--selftest-plot` 全通过。
- **N5 aggregate / detect 精确分析**（接续 commit `018b09b`）：
  - Rust 内核：新增 `crates/fast_blf_core/src/plot_session/v2_analysis.rs`（`PlotSession.v2_aggregate` / `v2_detect`），落地全 9 种聚合指标与 `time_bucket` / `enum` 跨边界线性插值分段积分，以及 `threshold` / `state_change` / `edge` 三模式精确事件检测。
  - Python 服务：新增 `cli/v2_aggregate.py`、`cli/v2_detect.py` 并接入 `cli/v2_service.py` 与 `cli/main.py`（`aggregate` / `detect` 子命令）。
  - 测试：Rust `v2_analysis` 1/1 + `tests/test_n5_v2_aggregate_detect.py` 2/2（通过 Schema 2020-12 校验，且时间桶/枚举分组梯形积分总和与全域严格守恒）；回归 Rust 108 lib、Pytest 33/33、Acceptance 56/56、`--selftest` / `--selftest-plot` 全通过。
- **N6 render / export 与视觉初筛**（接续 commit `f4e6628`）：
  - Rust 内核：新增 `crates/fast_blf_core/src/plot_session/v2_export.rs`（`PlotSession.v2_export_table`，支持按选区精确片段导出原始+派生信号为 Zstd Parquet/CSV、`split_by_message`/`resample_hz` 及写前 `max_rows` / 64 文件预算拦截）。
  - Python 服务：新增零 Qt 纯标准库离屏渲染器 `cli/v2_render.py`（复用 `PlotSession.view_keys` min/max 金字塔、多单位泳道、时间轴、浅色网格、图例、虚线参考线、事件高亮，无桌面窗口依赖）与 `cli/v2_export.py`（完整覆盖 `summary`/`envelope`/`parquet`/`csv`/`html` 五种格式，并复用 `gui/report_html.py`）；接入 `cli/v2_service.py` 与 `cli/main.py`（`render` / `export` 子命令）。
  - 测试：`tests/test_n6_v2_render_export.py`（2/2，零 PySide6 独立子进程验证 PNG + 全部 5 种导出格式 + Schema 2020-12 校验）；全量回归 Rust 108 lib、Pytest 35/35、Acceptance 56/56、`--selftest` / `--selftest-plot` 全通过。
- **N7 pipeline/run 一键串联与阶段 A 门禁**（接续 commit `dcbf425`）：
  - 新增 `cli/v2_pipeline.py`（及 `cli/v2_filter.py` / `cli/v2_derive.py` 内部结果传递钩子），接入 `cli/v2_service.py` 与 `cli/main.py`（`run` / `pipeline` 子命令）。支持单一 `PlotSession` 内串联 1..16 步、执行前严格类型化依赖校验（`DEPENDENCY_ERROR` 退出码 12）、失败步骤精确报告与 64 KiB 零静默丢步预算。
  - 测试：`tests/test_n7_v2_pipeline.py`（2/2）；阶段 A 全量门槛：Rust workspace 全过（208/208）、Pytest 189/189、Acceptance 56/56、`--selftest` & `--selftest-plot` 全通过。**阶段 A（N1–N7）全部完成**。
- **N8 公式编辑器界面改版**（接续 commit `c52a739`）：
  - 新增 `gui/formula_formatter.py`、`gui/formula_catalog.py`、`gui/formula_templates.py`、`gui/formula_editor_widget.py`、`gui/formula_resource_panel.py`、`gui/formula_dialog_v2.py` 并全部登记至 `packaging/FastBLFConverter.spec`，`gui/computed_expr.py` 中的 `ComputedSignalDialog` 瘦身并继承 `ComputedSignalDialogV2` 保持 100% 向后兼容。
  - 完整审阅 `docs/assets/formula-editor-redesign/01..10*.png` 并进行真实离屏 GUI 截图对照（浅色函数/信号/模板/变量 + 深色函数），修复胶囊文字截断、模板页滚动裁切及 `python gui/main.py` 脚本模式 `cli` 导入后二次截图验收通过。
  - 测试：`tests/test_n8_formula_editor.py` + `test_export_formula.py` + `test_plot_formula_actions.py` + `test_v011_features.py`（18/18）、`--selftest` & `--selftest-plot` 全通过。
- **N9 极简 Toolbox 插件骨架**（接续 commit `67b8fd7`）：
  - 新增 `cli/toolbox_mapping.py`（`mapping.json` v1.0 完整校验、DBC SHA-256 指纹比对、单位/方向与 `review_required` 门禁、独立目录原子持久化与草稿生成）与 `cli/toolbox_service.py`（静态可信注册表、只读 `ToolboxDataContext`、通用算子 `analysis.role_range` 与 `analysis.current_summary`），接入 `cli/main.py`（`toolbox list` / `toolbox run`）。
  - 测试：`tests/test_n9_toolbox.py`（2/2，全部通过 `toolbox_v1.schema.json` Draft 2020-12 校验及 CLI 一致性）。
- **N10 v2 SKILL、MCP 及 Toolbox 统一适配**（接续 commit `4cd05f8`）：
  - 扩展 `cli/mcp_server.py` 保留 5 个 v1 兼容工具并新增 8 个 v2 工具 + `toolbox_list`/`toolbox_run`，直接调用共享服务并返回 `structuredContent`；`render` 在 ≤2 MiB 时附带 MCP `image/png` 块；更新 `skills/fast-blf-analysis/SKILL.md` 与 `docs/AI_MCP_GUIDE.md`。
  - 测试：`tests/test_n10_v2_mcp_skill.py` + `test_ai_mcp_server.py` + `test_ai_skill_doc.py` + `test_n9_toolbox.py`（9/9）。
- **B1 打包完善与 N11 阶段 B 交付门槛**（接续 commit `0d2af30`）：
  - 新增 `cli/entrypoint.py`，更新 `packaging/FastBLFConverter.spec` 在同一绿色 `onedir` `COLLECT` 中提供 `FastBLFConverter`（GUI）与 `fast-blf-cli`（console CLI / stdio MCP，排除 `PySide6`），随包携带 `skills/`、`docs/schemas/` 与 `docs/AI_MCP_GUIDE.md`，登记 macOS `.fbc` 文档类型；修复 `gui/computed_expr.py` 无 `PySide6` 环境下的导入守卫。
  - 新增统一黄金门禁 `tests/test_n11_golden_gate.py`（2/2）；阶段 B 全量回归通过：Rust 208/208、Pytest 198/198、Acceptance 56/56、`--selftest` & `--selftest-plot`、`THIRD_PARTY_NOTICES.md --check` 全通过。**阶段 B 全部验收完成**。
- **阶段 C（C1–C5 多源台架数据导入与 `.fbc` 工程会话）与阶段 C N11 交付门槛**（接续 commit `f6c8957`）：
  - **版本化契约与 Schema**：新增 `docs/schemas/external_recipe_v1.schema.json` 与 `docs/schemas/fbc_project_v1.schema.json`，扩展 `docs/AI_INTERFACE_SPEC.md` §13 与 `docs/TOOLBOX_DEV.md` §7。
  - **纯 Rust 零新增 Crate 内核**（`THIRD_PARTY_NOTICES.md` 维持 360 项不变）：新增 `crates/fast_blf_core/src/external_table.rs`（ZIP32/ZIP64 OOXML 多 Sheet `.xlsx` 与 UTF-8/GB18030/BOM/注释/反引号 `.csv`/`.tsv`、10 类时间戳与 `Date+Time` 识别、≤50 行预览与表头指纹）与 `crates/fast_blf_core/src/plot_session/v2_external.rs`（`open_empty_plot_session`、`load_external_source`、O(N) 内存级 `set_external_offset`、`remove_external_source`、斜率突变沿 `suggest_external_offset`），已完成 Release wheel 构建安装。
  - **GUI 与工程会话模块**（全部登记至 `packaging/FastBLFConverter.spec`）：新增 `gui/external_recipes.py`（C4 声明式配方校验/原子持久化/指纹匹配/≤20 行 AI 样例导出）、`gui/external_data_panel.py`（C1 可折叠中英双语侧栏分组与统一信号目录）、`gui/external_import_dialog.py`（C2 单屏 ≤50 行所见即所得预览与清洗弹窗）、`gui/external_align_dialog.py`（C3 手动 Δt 与突变沿自动建议弹窗）及 `gui/project_session.py`（C5 轻量 `.fbc` 工程清单、相对路径迁移、缺失重定位与损坏恢复），并接入 `gui/main.py` 统一拖入/添加分流与 `apply_language()`。
  - **离屏视觉核验与全量 N11 回归**：完成 C2/C3 弹窗真实离屏截图检查并修复 `Date` 拼合列着色与空单位括号，修复 `ExternalDataPanel` 英文模式零中文残留（`test_v100_i18n_auto_locale_and_zero_cjk_leak`）。新增 `tests/test_c1_c3_external_bench.py`（2/2）与 `tests/test_c4_c5_recipes_fbc.py`（3/3）。**阶段 C N11 全量门槛通过**：Rust workspace 210/210（110 lib + 96 e2e + 4 wide_resample_guard）、Pytest 203/203、Acceptance 56/56、`--selftest` & `--selftest-plot`、`THIRD_PARTY_NOTICES.md --check` 全通过。
- **Final Checkpoint — 阶段 A（N1–N7）、阶段 B（N8–N11、B1）、专项 U1–U5、阶段 C（C1–C5）及全量 N11 门槛全部验收完成**。延后项 R1 与按需扩展阶段 D（D1）留待后续专项按需启动。
