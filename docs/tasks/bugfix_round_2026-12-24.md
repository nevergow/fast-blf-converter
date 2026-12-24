# FBC 专项修复与信号管理优化（2026-12-24）验收记录

基线：`49f9612 release(v2.0.4)`；分支 `main`；工作树中已有的未跟踪文档
（`docs/UI_REFACTOR_SPEC.md`、`docs/UI_TASK_MODEL_SELECT.html`、`docs/UI_TASK_PROMPT.md`）
与本轮无关，未改动。未发版、未 push。

范围：只做四项指定问题及其直接相关的回归测试，不做全局 UI 重构。

## 提交清单

| commit | 主题 | 主要文件 |
|---|---|---|
| `0459cae` | 问题 1：图例移除/清空后清理当前视图、标签与读数 | `gui/main.py`、`gui/plot_view.py`、`tests/test_signal_state_sync.py` |
| `09d1377` | 问题 2：同步会话真实时间范围，修复适配/缩放/平移越界 | `crates/fast_blf_core/src/plot_session/{mod,v2_external,v2_external_merge}.rs`、`gui/plot_session_range.py`（新）、`gui/plot_view.py`、`gui/main.py`、`packaging/FastBLFConverter.spec`、`tests/test_plot_session_range.py`（新） |
| `7a091a5` | 问题 3：共轴信号按真实共轴组展示为可折叠父子层级 | `gui/plot_selected_list.py`、`gui/plot_selected_panel.py`、`gui/plot_view.py`、`gui/main.py`、`tests/test_legend_axis_groups.py`（新） |
| `0388a49` | 问题 4：按需管理 CAN 通道、外部数据默认不勾选、同名来源消歧 | `gui/main.py`、`gui/plot_view.py`、`gui/external_data_panel.py`、`gui/external_signal_tree.py`、`gui/selftest_core.py`、`tests/test_channel_management.py`（新）、`tests/test_other_data_signal_tree.py`、`tests/test_external_merge_task5.py` |
| `a5b030e` | 问题 2 补测：独立/混合数据源时间范围与画布交互矩阵回归 | `tests/test_time_range_matrix.py`（新） |
| `2666595` | 本轮验收记录与修改前后截图 | `docs/tasks/bugfix_round_2026-12-24.md`、`docs/screenshots/bugfix_round/` |
| 本次文档更新提交 | 修正测试计数与覆盖说明，补记矩阵回归测试结果 | `docs/tasks/bugfix_round_2026-12-24.md` |

## 1. 图例移除信号后信号标签仍残留

**根因（已复现）**：原 `_sync_preview_after_batch_check` 在“未勾选/移除”分支只调用
`ws.set_signals_visible(to_hide, False)` 做隐藏，并没有把 key 从画布当前视图
（`canvas._keys`）摘除；图例按 `_selected_order` 重绘后已为空，但 `_sync_signal_chips`
依据 `canvas.keys()` 生成标签，因此旧信号标签仍在；读数行同样来自未摘除的 key 集合。
`_on_selected_clear_all` 走的也是同一条批次同步链。修复截图
`before_issue1_after_remove_one.png` 中图例仅 S2/S3，而顶部仍有灰掉的 S1 标签。

**修复**：
- `PreviewWorkspace` 新增 `_clear_selected_keys` 与静态回退下的 `_sync_static_selected_keys`，
  未勾选分支改为真正把信号从当前视图已选集合/可见集合/几何/读数状态中摘除，
  但保留已加载会话/缓存与原始快照（`_static_data_raw` / `_cache`），以便重新添加时快速恢复；
- `sync_selected_keys_incremental` 统一处理“增加/移除/重排”，清空后被移除的 key 不会复活、
  也不会重复；`_sync_signal_chips` 在无 key 时显式 `set_items([])` 并隐藏标签条；
- 眼睛隐藏仍只改 `_visible`，不动 `_keys`，图例、标签仍在；读数只反映可见信号。
- 三种状态保持分离：已加载缓存（`_cache` / `_static_data_raw`，移除不影响） /
  当前视图已选（`canvas._keys` / 图例 / 标签 / `_selected_order`） /
  当前可见（`_visible`，眼睛控制）。

**截图**：`../screenshots/bugfix_round/before_issue1_after_remove_one.png` vs
`after_issue1_after_remove_one.png`；全清后见 `after_issue1_after_clear_all.png`
（图例 0/0、无标签条、无读数行、画布空态）。

## 2. 独立数据源适配/缩放/平移异常

**根因（已复现）**：`PlotCanvas._full`、`_raw_min/_raw_max`、`_t_min_str/_t_max_str`
是 `set_session` 时生成的一次性快照，整个仓库只有 `_apply_session_range` 在会话首次
建立时写入一次。外部数据增量导入复用旧预览会话，不会再次 `set_session`：
- 先导入绝对时间 00:00:00–00:00:11 的 CSV A，再导入 00:00:50–00:00:59 的 CSV B，
  会话 `info()` 已变为 0..59，但 `_full` 仍是 `[0,11]`；
- 「适配」按旧 `_full` 得到 `_view=[0,11]`，B 完全在窗口外；平移又按旧 `_full` 夹取，
  无法拖向 50–59s；只能放大后借 `_prune_view` 的 50× 旧范围找回；
- 这与文件格式无关（仅 Excel/CSV、仅 MDF、混合源都会中招），不是 BLF 时间原点依赖；
- 次要同源缺陷：`set_time_format` 不重算 `_full/_raw_min`，而独立外部预览的
  `format_meta={}` 使 `_raw_min=0`，导致相对时间 100s 起的数据切到 `unix_s` 后
  查询范围错位、适配后为空；
- Rust 侧 `expand_session_time_bounds` 只扩不缩：删除数据源/调整偏移后范围不会回收。

**修复（公共根因，非按格式打补丁）**：
- Rust：`recompute_session_time_bounds` 替代只扩不缩，在外部加载、偏移调整、
  删除来源、合并/拆分后按真实来源重算会话时间边界；
- 新增 `gui/plot_session_range.py`：`snapshot_session_range(session, time_format, format_meta)`
  从会话真实状态产出 `t_min/t_max/raw_min/raw_max` 及字符串，已登记到 PyInstaller
  `hiddenimports`；
- `PlotCanvas.refresh_session_range(snapshot, ...)` 与 `PreviewWorkspace.refresh_session_range`
  重算 `_full/_raw_min/_raw_max/_t_*_str`（不重设初始窗口），按真实范围夹取/保留 `_view`，
  刷新 minimap、XY 与读数；`format_changed=True` 时重新查询读数；
- `main.py` 在外部导入/重载、偏移调整、合并/拆分、删除来源、清空、切换时间格式等路径
  调用刷新，并传入 `session.info()` 的当前真实值而非旧快照；
- 混合源保留原始时间戳/偏移/对齐关系；`tests/test_plot_session_range.py` 覆盖相对/
  绝对外部边界、画布范围刷新、格式切换、偏移、删除与 BLF+CSV 的原始时间基准；
  `tests/test_time_range_matrix.py`（11 个用例，真实 `PreviewWorkspace`/`PlotCanvas`）
  覆盖完整回归矩阵：仅 BLF、仅 MDF、仅 Excel、仅 CSV；BLF+MDF、BLF+Excel、MDF+CSV、
  MDF+Excel；2×MF4、2×XLSX、2×CSV。每个组合验证「适配」后 X 轴等于会话真实范围、
  滚轮缩放、框选缩放、左右平移到两端、缩放后可达靠右时间区间、恢复全局视图；
  外部源组合还覆盖非零起始时间（100s 起）、时间偏移（`set_external_offset`）、
  不同数据时长、删除数据源/重新导入后的范围收缩与再次适配。

**截图**：`before_issue2_fit_after_second_source.png`（X 轴 0..11，第二路 50–59s 不可见）
vs `after_issue2_fit_after_second_source.png`（X 轴 0..59，两路波形均在视口内）。

## 3. 共轴信号在图例中按组组织

**根因**：图例面板按信号平铺构建，共轴信息仅作为每个成员行的 `[组名]` 文本前缀，
没有父级分组行；分组关系只存在于 `PlotCanvas._axis_groups`。

**修复**：
- `SelectedSignalsPanel`/`SelectedSignalsList` 用真实共轴组（`canvas.axis_groups()`，
  成员数 ≥2）生成父级分组栏：折叠箭头 + 组色条 + 组名 + 信号数量徽标；成员作为子项
  缩进显示，不再重复 `[组名]` 前缀；未入组信号保持独立平铺；仅 1 个成员的组不算真实
  共轴组，避免空组/伪组；
- 折叠状态只影响图例子项显示（`_SEL_GROUP_COLLAPSED_ROLE`），不改变 `visible`/波形；
- 组内信号保留独立颜色、眼睛显隐、单位、实时读数、样式上下文菜单；
- 组级右键菜单：折叠/展开、重命名共轴组、解除共轴（以及成员右键的移出共轴组）；
- 移除信号、解除共轴、移出成员后组层级自动重建，不留空组或重复成员；
- 共轴组仍保存在 `plot_settings["axis_groups"]`，工程保存/重开恢复关系和图例层级；
- 图例顺序与真实 `selected_order` 保持一致。

**截图**：`before_issue3_coaxis_legend.png`（平铺 + `[电压共轴组]` 前缀）vs
`after_issue3_coaxis_legend.png`（`电压共轴组` 分组栏 + 2 个缩进子项，S3 独立）。

## 4. DBC 通道按需管理与多源信号分类

**根因**：
1. `MainWindow.__init__` 调 `_seed_channels()` 预置 Ch1~Ch8 且 `channel_slots = {1..8}`，
   所以空通道始终显示；
2. `external_signal_tree._checked_from_snapshot` 对“未知新信号”默认返回 True，
   导致首次导入 Excel/CSV 时所有数值列被勾选、自动入图；
3. 没有删除通道的入口；通道节点增删靠树行顺序，未持久化手动通道；
4. 外部数据面板与信号树只显示文件名（不含父目录），不同目录同名文件无法区分。

**修复**：
- 去掉预置空通道与 `_seed_channels` 启动调用；树中只显示已绑定 DBC / 扫描观测有帧 /
  用户手动添加 / 工程明确配置的通道。新增 `_manual_channels` 并在预览/工程快照中存
  `manual_channels`，重开时经 `_apply_manual_channel_slots` 恢复；默认不预置任何通道；
- `_add_channel` 仍是明确入口（信号库分组头 `+`/菜单及通道右键），新增
  `remove_channel(channel, confirm=True)`：默认弹出确认框列出将清理的 DBC 绑定、
  已选信号数量、引用该通道的计算信号，清理绑定/解析摘要/通道槽位/树节点/多视图标签页
  中相关选择，并同步图例、标签、读数与画布；不会删除任何 BLF/MDF/DBC/外部数据文件；
  通道号存于 `CH_ROLE`，删除中间通道不会重新编号；`remove_channel_dbc` 等旧入口保留；
- 外部信号默认不勾选：`_checked_from_snapshot` 只恢复快照中已勾选的 key，新列默认
  Unchecked，不再自动入图；`other data` 组头提供双向三态 + 组右键菜单
  （全选全部其他数据信号 / 全不选 / 刷新波形预览）；外部数据组仍以
  `EXTERNAL_GROUP_CHANNEL` 独立分类，不挂到任何 CAN 通道；
- 恢复兼容：`_restore_external_key_checks` 按保存的 `ext/` key 精确补勾，并在纯外部
  工程 `_apply_pending_restore` 后调用 `_sync_external_session_signals` 重新载入空会话，
  不会因此把所有信号都加入图表；时间列由配方 `time_config.col_index` 单独映射，
  不参与全选/全不选；
- `external_source_labels()` 给同名文件追加父目录（仍冲突用完整目录），
  外部数据面板卡片与信号树同时使用；`test_external_merge_task5` 按新默认改为
  合并后先断言“不自动出图”，再主动勾选并验证数据。
- `selftest_core.py` 更新为空通道新预期（`--selftest-deep` 的期望通道数按
  `channel_summary ∪ dbc_map` 的整型通道号计算）。

**截图**：`before_issue4_initial_tree.png`（8 个空 Channel 全显示且被勾选）vs
`after_issue4_initial_tree.png`（无空通道，仅保留 `+ DBC` / 菜单添加入口）；
`before_issue4_after_external_import.png`（导入即全选并自动绘制）vs
`after_issue4_after_external_import.png`（外部数据独立分组、默认未勾选、不自动出图）；
`after_issue4_added_channel.png`（按需添加 Ch5 后出现）。

## 实际测试与构建结果（本机、本提交工作树）

| 命令 | 结果 |
|---|---|
| `.venv/bin/python -m pytest -q tests -o faulthandler_timeout=150 -x --deselect tests/test_plot_perf_benchmark.py --deselect tests/test_plot_perf_comparison.py`（`QT_QPA_PLATFORM=offscreen PYTHONPATH=.`，包含新增矩阵测试后的最终结果） | **309 passed, 2 deselected, 9 warnings in 150.61s**，exit 0（日志 `/tmp/full_pytest_final.log`；补测前一次为 298 passed） |
| 新增 `tests/test_signal_state_sync.py`（3 tests） | 通过（移除后图例/标签/读数清理、眼睛隐藏仅控制显隐、移除或清空后重加无重复/不复活） |
| 新增 `tests/test_plot_session_range.py`（4 tests） | 通过（相对外部边界在增/偏移/删后重算、绝对外部边界跨格式切换、画布范围跟随外部增/格式切换/删除、BLF+CSV 混合范围与原始时间基准） |
| 新增 `tests/test_legend_axis_groups.py`（6 tests） | 通过（层级/折叠仅影响图例/层级无空组无重复/组头右键菜单/设置往返/MainWindow 端到端保存恢复） |
| 新增 `tests/test_channel_management.py`（2 tests） | 通过（无空通道/按需添加/删除同步/编号不变/原文件保留） |
| 新增 `tests/test_time_range_matrix.py`（11 tests） | 通过（`11 passed in 3.42s`；覆盖仅 BLF / 仅 MDF / 仅 Excel / 仅 CSV、BLF+MDF、BLF+Excel、MDF+CSV、MDF+Excel、2×MF4 / 2×XLSX / 2×CSV；适配/滚轮缩放/框选缩放/左右平移/恢复全局视图；非零起始、时间偏移、删除与重新导入后的范围同步） |
| `gui/main.py --selftest` | `SELFTEST_OK version=2.0.4 kernel=yes`，exit 0 |
| `gui/main.py --selftest-config` | `CONFIG_OK ... channels=2 signals=1 ...`，exit 0 |
| `gui/main.py --selftest-plot` | `PLOT_OK ...`，exit 0 |
| `gui/main.py --selftest-parse` | `PARSE_OK values=[0, 67, 100] channels=2 added_ch9=ok`，exit 0 |
| `gui/main.py --selftest-deep` | `DEEP_OK channels=2 dbc_nodes=2 messages=3`，exit 0 |
| `DYLD_FALLBACK_LIBRARY_PATH=/opt/anaconda3/lib cargo test -p fast_blf_core plot_session` | **19 passed, 0 failed, 1 ignored**（过滤后），exit 0（日志 `/tmp/cargo_plot_session.log`） |
| `maturin build --release` + 安装 wheel 到 `.venv`（2026-12-24 12:18） | 成功产出 `fast_blf_converter-2.0.4-cp310-abi3-macosx_11_0_arm64.whl`，导入并调用 `fast_blf_core` 校验 `version: 2.0.4 OK`（日志 `/tmp/fbc_build_ext2.log`） |

### GUI 实际操作验证

截图不是合成图：由临时脚本 `/tmp/fbc_shot_accept.py` 驱动真实
`gui.main.MainWindow`（offscreen 平台、独立 `HOME`/配置目录、省略恢复工作区），
通过真实控件/主窗口方法完成操作后 `win.grab()` 截图；“before”组使用同一脚本在
基线 `49f9612` 的独立 git worktree（`/tmp/fbc_before_49f9612`）中运行。
截图见 `docs/screenshots/bugfix_round/`（12 张），逐张配对说明见上文各节。

- 问题 1：加载 3 路信号 → 图例移除 S1 → 清空全部；检查图例、标签条、读数、画布。
- 问题 2：导入绝对时间 CSV A（00:00:00–00:00:11）→ 导入 CSV B（00:00:50–00:00:59）
  → 勾选两路 → 点击适配（`fit_x`）→ 断言 X 轴 `[0,59]` 且第二路波形可见。
- 问题 3：3 路信号 → `create_axis_group("电压共轴组", [S1,S2])` → 检查图例父子层级。
- 问题 4：空工程无 DBC 启动看通道树 → 导入 2 列 CSV 看默认勾选/出图状态 → 添加 Ch5。
- 自动化测试中另有真实 `MainWindow` 流程覆盖：外部 CSV 勾选、组级批量全选/全不选、
  纯外部工程 `.fbc` 保存/重开恢复勾选与共轴组、删除数据源后重新适配、视图切换。
  未在真实窗口管理器（非 offscreen）下逐项点击验证；见下方「未解决/限制」。

## 关键设计决策清单（含未显式要求但实际引入的改动）

1. **移除信号保留缓存/原始快照**：摘除的是当前视图选择（`_keys/_visible`），不清
   `_static_data_raw`、会话缓存也不销毁已加载会话（除非无数据），以便重加快且符合
   “不影响原始数据与其他视图”。清空全部才回到空态并清掉标签条内部状态。
2. **`external_only` 引导标志**：仅外部数据建立的预览会话默认不自动勾选；
   BLF 等已有勾选路径维持原行为（`PreviewWorkspace.set_session` 中 `allowed_keys`
   显式区分 `None` 与 `[]`），避免把旧默认整体改坏。
3. **新增 `gui/plot_session_range.py`**：把范围快照计算从 `plot_view.py` 拆成独立纯逻辑
   模块（符合 CODING_AGENT 的模块化约定），并加入 PyInstaller hiddenimports。
4. **Rust 边界重算而非继续 union**：`recompute_session_time_bounds` 在修改来源后重算
   最小/最大时间，修正“只扩不缩”造成删除/偏移后陈旧边界；不改变数据对齐/原始时间戳。
5. **同名文件消歧 `external_source_labels`**：未显式要求但为避免同名信号选错而引入；
   只在重名时追加父目录（升级为完整目录），普通文件名显示不变。
6. **外部数据组批量勾选菜单**：用户要求的“全选/全不选/批量选择入口”，放在非 DBC
   的 `Other data` 组头右键菜单；组级三态复用了现有级联，不新增独立状态。
7. **通道删除确认与计算信号提示**：删除前通过 `QMessageBox.question` 列出影响范围，
   `quiet_dialogs` 下跳过；只清理选择/绑定/摘要，不删除原始文件；不删除计算信号定义，
   但提示可能变为缺失。
8. **手动通道持久化 `manual_channels`**：只保存用户显式添加的通道，不预置；旧工程
   没有该字段时不受影响，也不会凭空生成通道。
9. **共轴组只有 ≥2 成员时才生成图例父栏**：避免只有一个成员的“孤组”出现空组/伪组；
   单成员保留在 `axis_groups` 数据中（现状）但不做视觉分组，符合“反映真实共轴关系”。
10. **图例折叠状态仅 UI 状态**：不写入信号 `visible`，不触发波形重算；
   不新增独立的数据层分组状态，父栏完全由 `canvas.axis_groups()` 派生。
11. **`selftest_core.py` 预期同步**：空通道策略改变后旧 selftest 的 `Ch1~Ch8` 预期
    不再成立，更新为真实通道集合；不删减自检覆盖。
12. **`test_external_merge_task5.py` 适配新默认**：合并后不再自动勾选/出图是需求 4 的
    直接结果，测试改为先验证“不自动出图”，再主动勾选并验证原时间/断档几何断言。

## 未解决项 / 限制（未完成项不描述为已完成）

- **真实窗口系统下的人工点击**：本轮截图与 GUI 验证均在 Qt `offscreen` 平台用真实
  `MainWindow`/控件/事件循环完成，未在可见桌面中用系统鼠标逐项点击并录屏；
  真实窗口管理器下的视觉细节（字体、DPI、焦点）未做人工确认。
- **未做完整发布构建与签名**：只重建了 Rust 扩展 wheel 并装入 `.venv`；未运行完整
  PyInstaller 打包/签名/发版流程（本轮明确不擅自发版）。
- **未做人工性能基准回归**：全量 pytest 排除了 `test_plot_perf_benchmark.py` 与
  `test_plot_perf_comparison.py`（这两个基准测试未运行）；`--selftest-plot` 的性能
  摘要为 `render_ms=3.59 render96_viewport_ms=1.87 fmt_switch_p95_ms=0.221`。
- 已知限制：同名文件消歧标签是显示层追加父目录，不改变底层 `source_id`/key；
  真正同名同目录的多个文件本身无法同时存在，不在处理范围。
- 删除通道不会删除引用它的计算信号定义，只在确认框/通知提示“可能缺失”，
  由用户自行删除/修改计算信号；这一点未做额外自动化修改。
- 未在真实桌面中验证“删除通道”确认框的按钮交互（自动化路径 `quiet_dialogs=True`）；
  `remove_channel` 的确认文本逻辑仅经代码审阅与单元测试覆盖。
