# Fast BLF Converter — AI CLI & MCP 接入指南

Fast BLF Converter 提供一套完全无 GUI（无需 PySide6/显示器）的低 Token CAN/BLF/INCA 分析接口，所有解码、统计、公式求值、事件扫描与极值包络抽稀均在原生 Rust 内核（`fast_blf_core`）中完成。

- **外部 Agent 技能说明（推荐挂载）**：[skills/fast-blf-analysis/SKILL.md](../skills/fast-blf-analysis/SKILL.md)
- **接口版本**：同时支持 **v2.0 组合原语与 Toolbox v1.0**（[AI_INTERFACE_SPEC.md](AI_INTERFACE_SPEC.md) / [TOOLBOX_DEV.md](TOOLBOX_DEV.md)）以及已验收的 **v1.0 兼容入口**（`schema_version: "1.0"`）。底层服务、CLI 与 MCP 共用同一实现。

---

## 1. 环境准备与调用入口

### 源码环境（macOS / Linux / Windows）

确保项目虚拟环境（如 `.venv/bin/python`）已安装编译好的 `fast_blf_core` 扩展：

```bash
./scripts/dev_install.sh release
.venv/bin/python -m cli --help
```

### V2.0.0 桌面发行包内置入口（免安装 Python）

V2.0.0 桌面打包配置（`packaging/FastBLFConverter.spec`）在同一 `onedir` 目录中内置了无界面控制台入口 `fast-blf-cli`（与 GUI 共享 `fast_blf_core`，不单独发布 CLI-only 压缩包）：

- Windows（解压 `FastBLFConverter-portable.zip` 后）：`fast-blf-cli.exe --help` / `fast-blf-cli.exe mcp`
- macOS（`FastBLFConverter-macos-arm64.dmg` 内的 `.app`）：`/Applications/FastBLFConverter.app/Contents/MacOS/fast-blf-cli --help` / `... mcp`

---

## 2. 无界面 CLI 快速参考（5 个核心子命令）

所有子命令均向 `stdout` 输出单行紧凑 JSON（`{"ok":true,"schema_version":"1.0","command":"...",...}`），传 `--pretty` 可格式化便于人工阅读。

| 步骤 | 命令 | 作用 |
|---|---|---|
| 1. 探测 | `python -m cli inspect --blf log.blf --dbc 1:bus.dbc --only-active --keyword "volt"` | 查看文件时长、通道、报文帧数与信号/单位/DBC 枚举定义 |
| 2. 统计/公式 | `python -m cli stats ... --signal Pack_V` / `python -m cli eval ... --expr "A*B/1000" --var A=Pack_V --var B=Pack_I` | Rust 原生计算 `min`/`max`/`mean`/`p95`/极值时间/`delta_y`/`integral`/`duration_s` |
| 3. 事件检索 | `python -m cli find-events ... --condition "Temp > 45" --min-duration 10` 或 `--signal State --state-change` | 查找阈值持续事件窗或离散状态跳变 |
| 4. 窄窗包络 | `python -m cli slice ... --signal Pack_V --start 10 --end 20 --max-points 80` | 返回受限（默认 80、硬上限 200 桶）min/max 包络，保留单帧尖峰 |
| 5. 导出报告 | `python -m cli export-report ... --format html --output report.html --title "..." --conclusion "..." --annotation "10:12:Fault:Peak"` | 输出零外链离线交互式 HTML 报告，或 Parquet/CSV + `report_summary.json` |

---

## 3. MCP Server 最小接入配置（stdio）

`cli/mcp_server.py` 仅使用 Python 标准库实现标准 MCP JSON-RPC 2.0（newline-delimited stdio），零额外第三方依赖，直接复用共享 CLI 服务并暴露 **15 个工具**：

- **v1.0 兼容工具（5 个）**：`blf_inspect`、`blf_stats_eval`、`blf_find_events`、`blf_slice`、`blf_export_report`
- **v2.0 组合原语（8 个）**：`inspect`、`filter`、`derive`、`aggregate`、`detect`、`render`（≤2 MiB 时附带 `image/png` 内容块）、`export`、`run`
- **Toolbox v1.0（2 个）**：`toolbox_list`、`toolbox_run`

### 桌面端 MCP 客户端配置示例（Claude Desktop / Cursor / Codex 等）

在客户端的 JSON 配置文件中添加（Codex 可在 `~/.codex/config.toml` 中使用 `[mcp_servers.fast-blf-converter]`）：

```json
{
  "mcpServers": {
    "fast-blf-converter": {
      "command": "/ABSOLUTE/PATH/TO/fast_blf_converter/.venv/bin/python",
      "args": ["-m", "cli.mcp_server"],
      "cwd": "/ABSOLUTE/PATH/TO/fast_blf_converter"
    }
  }
}
```

> 也可使用 `"args": ["-m", "cli", "mcp"]` 启动同一 stdio 服务；使用 V2.0.0 桌面包内置二进制时，可将 `command` 设为 `fast-blf-cli.exe`（Windows）或 `/Applications/FastBLFConverter.app/Contents/MacOS/fast-blf-cli`（macOS），`args` 设为 `["mcp"]`。Windows 源码环境将 `command` 替换为 `.venv\\Scripts\\python.exe`。

---

## 4. 建议的 AI 低 Token 分析流程

1. 先调用 `blf_inspect`（开启 `only_active: true` 并传 `keyword`）定位精确信号 key、单位与枚举表；
2. 优先调用 `blf_stats_eval` 与 `blf_find_events` 在 Rust 内核完成全部标量统计与异常定位；
3. 仅在需要查看局部波形形态或尖峰趋势时，对窄时间窗调用 `blf_slice`（建议 `max_points` 为 `60–100`）；
4. 最后调用 `blf_export_report` 写入标题、分析结论与事件标注，交付离线 HTML 报告或 Parquet/CSV 数据集。
