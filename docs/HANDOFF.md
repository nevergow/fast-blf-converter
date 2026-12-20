# Fast BLF Converter — 当前交接（2026-12-20 23:52 CST）

执行协议见 `docs/EXECUTION_PROTOCOL.md`，任务清单与验收标准见 `docs/ROADMAP.md`，编码规范见 `docs/CODING_AGENT.md`。历史切片 `docs/tasks/step*.md` 不作为本轮 TODO。

## 1. 当前工作状态

- 主仓 `/Users/wuzeqin/Projects/fast_blf_converter`，分支 `main`。已完成 0、1 阶段及 2.0，下一项为 **2.1 视口裁剪**。最近功能提交 `f2e9f65`，HEAD / ahead 数以 `git status` 和 `git log` 为准。所有本地提交均未 push。
- 接手时已存在的未跟踪文件 `docs/EXECUTION_PROTOCOL.md` 保留原样，不属于本次提交。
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

## 5. 下一步

2.1 先在不改变 active signal 集合的前提下实现按视口 query 的信号子集，覆盖车道/同单位模式、滚动/布局变化、缓存、全图导出与既有读数行为。对新模块同步 spec 登记，并通过对应测试和全部回归后提交。再按 ROADMAP 顺序推进 2.2–2.5、第三、第四阶段。保持单 Agent，连续两次修复仍失败时按执行协议安全回滚并停止。
