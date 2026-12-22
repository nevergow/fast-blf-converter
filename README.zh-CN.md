<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2.png">
    <img alt="Fast BLF Converter" src="docs/assets/banner-v2.png">
  </picture>
</p>

<p align="center">
  <a href="README.md"><strong>English</strong></a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><strong>下载桌面版</strong></a> ·
  <a href="#性能实测">性能实测</a> ·
  <a href="#桌面快速上手">快速上手</a> ·
  <a href="#从源码安装">源码安装</a> ·
  <a href="#ai-接入">AI 接入</a> ·
  <a href="#mcp-配置与调用">MCP 配置</a> ·
  <a href="#开发与测试">开发与测试</a>
</p>

# Fast BLF Converter

Fast BLF Converter 是一款开源的车辆测试数据分析工具，适合道路试验、台架测试、标定和 CAN 总线故障排查。

可以直接读取 Vector BLF（CAN / CAN FD）和 INCA DAT / MDF 3.x 文件，查看信号波形，将需要的数据导出为 CSV、Parquet 或 Excel。也可以通过命令行（CLI）和 MCP，让 AI 帮你分析日志、查找异常并生成报告。

## 为什么开发这个项目

项目最初是为了解决路试 BLF 日志的批量转换问题。一轮测试可能产生几十个 100 MB 左右的滚动录制文件，分析时需要同时处理多个 CAN 通道和数百个信号。

- **转换耗时长。** 大量日志需要逐个解码和导出。项目使用 Rust 多核并行处理，一次选择多个文件，自动按时间合并。
- **导出的表格难用。** 10 ms、100 ms 等不同周期的信号放在一起容易出现大量空白单元格，还可能超过 Excel 的行数限制。支持按报文拆表、重采样以及适合大数据处理的 Parquet 格式。
- **短暂故障容易漏掉。** 路试记录很长，普通的等间隔抽点可能跳过只存在一帧的电压跌落或电流尖峰。波形预览按时间段保留真实的最大值和最小值。
- **重复分析太繁琐。** 同类问题需要反复找信号、统计、定位异常。可以保存预设，也可以让脚本或 AI 批量完成分析任务。

## 主要功能

- **波形分析** — 支持多文件按采集时间拼接、多通道 DBC 解码、波形缩放、A/B 双游标测量、计算信号和 X-Y 图。
- **大文件处理** — 支持十 GB 级多文件流式读取。v1.0.2 已实测处理 77 个 BLF 文件，总量超过 14 GiB。将长时间的波形缩小显示时，会保留各时间段的最大值和最小值，便于发现瞬时尖峰。
- **灵活导出** — 可以按信号、报文或时间范围导出，也可以将不同采样周期的信号统一到同一时间轴。
- **离线报告** — 导出的 HTML 报告可以直接用浏览器打开、缩放波形和查看统计数据，方便与同事分享。
- **AI 与自动化** — 支持 CLI、Agent Skill 和 MCP。即使一份日志有几百万个采样点，AI 也可以直接查询最大值、异常发生的时间和持续时长，避免读取整份日志，减少 Token 消耗。

**v1.0.3** 带来商业化 8 大桌面菜单架构、信号统计分析与关于弹窗，以及 10 项波形与侧栏交互升级（macOS 触摸板双指捏合缩放、坐标轴面板内联 Y 轴范围编辑、图例/坐标轴自由弹出与自动回坞、全场景计算信号公式右键编辑、统一可折叠信号标签条等），并全面优化浅色/深色主题与双语排版。[完整更新记录](docs/releases/v1.0.3.md)

## 性能实测

### 1. 14 GiB 以上的日志也能处理吗？

从 v0.9.0 开始，项目就支持超大容量的多 BLF 文件流式预览。使用 v1.0.2 重新进行了大文件测试，将 77 个 BLF 分片按不同的录制时间排列，模拟约 42.8 小时的连续采集数据。

**输入日志总量 15.10 GB（14.06 GiB），共 3.14 亿帧。**

| 操作 | v1.0.2 实测结果 |
| --- | --- |
| 扫描全部 77 个 BLF 文件 | **3.08 秒**，总帧数核对一致 |
| 返回首批波形预览数据 | **84 ms**，选取 1 个信号 |
| 完成所选信号的磁盘缓存 | **4.20 秒**，缓存大小约 250 MiB |
| 缓存就绪后查询整段波形 | **6.20 ms**，按 1,000 个时间段查询峰谷值 |
| 导出所选信号为 Parquet | **4.29 秒**，1,540 万行 |

大型日志无需整份装入内存，可先选择关心的信号查看波形，再导出需要的时间段。这次测试采用相同的合成帧内容和不同的文件头录制时间来模拟滚动日志，macOS 上通过 APFS 文件克隆准备测试文件。测试直接调用 Rust 内核，依次完成扫描、预览和导出。预览与导出均选择 1 个信号，核对了其 1,540 万个原始采样点及波形极值，整个测试的进程峰值内存约为 2.92 GiB。输入文件准备时间未计入耗时。

[v1.0.2 大文件实测数据](docs/performance/large-v1.0.2.json) · [v0.9.0 14 GB+ 流式预览发布记录](docs/releases/v0.9.0.md)

### 2. 一次可以导出多少数据？

使用 v1.0.2 在 Apple Silicon Mac（10 个逻辑 CPU）上测试了一份 **187 MiB、408.2 万帧**的合成 BLF 日志。一次选中 CAN 通道 1 的全部 160 个信号（20 条报文，每条 8 个信号），保留原始采样数据，按报文拆表导出。

| 导出格式 | 信号数 | 输出数据行数 | 信号值总数 | 耗时 | 导出速度 |
| --- | ---: | ---: | ---: | ---: | ---: |
| CSV | 160 | 400 万 | 3,200 万 | **1.15 秒** | 约 349 万行/秒 |
| Parquet | 160 | 400 万 | 3,200 万 | **1.11 秒** | 约 361 万行/秒 |

两种格式各运行 3 次，表中为耗时中位数。每次都重新生成全部 20 张表，并检查实际文件中的行数及信号列。这组数据导出为 CSV 时占用 115.2 MB，导出为 Parquet 时占用 4.34 MB。

后台导出使用桌面软件的同一个工作线程。在离屏测试中，设定每 20 ms 执行一次的 Qt 定时器，最慢的一次间隔为 23.8 ms，说明导出过程中主事件循环仍能及时处理消息。

[CSV 实测数据](docs/performance/export-csv-v1.0.2.json) · [Parquet 实测数据](docs/performance/export-parquet-v1.0.2.json)

### 3. 解码和导出快了多少？

从早期的串行 BLF 读取方式升级为多核并行解压、解码和流式写盘后，v0.10.1 的压缩 BLF（压缩比 8.3:1）测试取得了以下提速。

| 操作 | 优化前 | 优化后 | 吞吐提升 |
| --- | ---: | ---: | ---: |
| 扫描 BLF 文件 | 295 MB/s | 882 MB/s | **3.0 倍** |
| 建立波形预览缓存 | 283 MB/s | 770 MB/s | **2.7 倍** |
| 批量转换为 CSV | 64 MB/s | 539 MB/s | **8.4 倍** |

以上是本项目引擎优化前后的实测对比，速度以每秒处理的输入日志大小计算。[v0.10.1 性能更新记录](docs/releases/v0.10.1.md)

### 4. 大量波形还能流畅查看吗？

波形性能测试选用了 **240 万帧、24 个信号**（960 万个原始信号值）的合成记录，模拟约 67 分钟的 CAN 采集数据。相同数据和窗口条件下，优化前后的交互耗时中位数如下。

| 操作 | 优化前 | 优化后 | 响应速度提升 |
| --- | ---: | ---: | ---: |
| 缩放时间轴 | 1,677 ms | 300 ms | **5.6 倍** |
| 拖动时间轴 | 1,419 ms | 303 ms | **4.7 倍** |
| 移动鼠标查看读数 | 1,300 ms | 33 ms | **39.6 倍** |
| 移动 A 游标 | 1,355 ms | 28 ms | **48.1 倍** |
| 移动 B 游标 | 1,351 ms | 29 ms | **45.9 倍** |

v1.0.2 增加新读数面板后再次实测，同样加载全部 24 个信号，缩放和拖动时间轴约 0.30 秒，鼠标读数和 A/B 游标响应约 18–24 ms，测试期间进程峰值内存约 366 MiB。连续重复 144 次交互后仍通过缓存稳定性测试。

[优化前基准](docs/performance/baseline.json) · [优化后基准](docs/performance/final.json) · [v1.0.2 实测数据](docs/performance/waveform-v1.0.2.json)

### 5. 缩小波形会不会丢掉尖峰？

电压瞬间跌落、电流过冲等故障可能只出现一帧。在缩小查看整段波形时，软件保留每个显示区间内真实的最大值和最小值，避免等间隔抽点漏掉这些极值。

在上述 240 万帧的数据中人工植入了 24 个只持续一个采样点的电压、电流尖峰。整段波形和逐个放大的局部波形均通过校验，**全部 24/24 个测试尖峰保留，峰值保留率 100%**。重复交互后再次校验，结果仍然一致。

这些数字来自合成日志的本机实测（macOS arm64、Python 3.12、Qt 离屏模式）。实际性能与机器配置、日志压缩率、DBC、选择的信号和导出格式有关。上面展示的是已经验证的数据规模。

<details>
<summary>如何复现性能测试？</summary>

完成下方的[源码安装](#从源码安装)后，使用 Python 3.12 在 macOS / Linux 终端运行。若已有对应的大文件测试夹具，可以跳过生成步骤。Parquet 文件的独立校验需要 PyArrow。

```bash
python -m pip install pyarrow
FBLF_BENCH_OUT=bench_huge.blf FBLF_BENCH_DURATION=2000 FBLF_BENCH_COMPRESSION=0 python tests/make_bench_blf.py
python tests/bench_large_logs.py --output tmp/large-logs.json
python tests/bench_export_capacity.py --format csv --output tmp/export-csv.json
python tests/bench_export_capacity.py --format parquet --output tmp/export-parquet.json
python tests/make_plot_perf_fixture.py --out-dir tmp/waveform-fixture
python tests/bench_plot_perf.py --fixture-dir tmp/waveform-fixture --output tmp/waveform.json --repeat 20 --stability-cycles 4
```

</details>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark.png">
  <img src="docs/assets/screenshot-plot-light.png" alt="波形分析界面" width="100%">
</picture>

## 桌面快速上手

在 [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest) 下载对应系统的版本。软件支持中文和英文界面，可以离线使用，无需安装 Python。

| 系统 | 下载文件 | 使用方法 |
| --- | --- | --- |
| Windows x64 | `FastBLFConverter-portable.zip` | 完整解压后双击 `FastBLFConverter.exe`。 |
| macOS（M 系列芯片） | `FastBLFConverter-macos-arm64.dmg` | 打开镜像，将应用拖到「应用程序」。 |

1. **打开日志。** 将 BLF、DAT、MDF 文件或整个日志文件夹拖入窗口。对于 BLF 文件，在「数据源」中为 CAN 通道添加对应的 DBC 文件。对于 INCA DAT / MDF 文件，可以直接选择记录文件中已有的信号。
2. **查看波形。** 搜索并勾选需要查看的信号，点击「开始预览」。可以缩放、拖动时间轴，也可以用 A/B 游标测量故障持续时间或信号变化量。
3. **导出数据。** 切换到「批量导出」，选择文件格式和时间范围，点击「开始转换」。如果已经在波形图上找到了异常，点击「取波形视窗」或「取 A/B 游标」，即可直接使用对应的时间范围。
4. **分享分析结果。** 在波形页面选择导出 HTML 报告，或者按 `Ctrl+Shift+C` 将高清波形截图复制到剪贴板。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-main-dark.png">
  <img src="docs/assets/screenshot-main-light.png" alt="批量导出界面" width="100%">
</picture>

<details>
<summary>不同采样周期的数据如何导出？</summary>

例如，车速每 10 ms 更新一次，温度每 100 ms 更新一次。直接合并为一张表时，温度列会有很多空白。

- 如果想保留原始采样数据，选择「按报文周期拆分」，每个报文单独导出一张表。
- 如果需要在 Excel 或 Python 中对齐多个信号，设置固定的重采样频率，例如 100 Hz（每 10 ms 一个数据点）。档位、开关状态适合阶梯保持，温度等连续变化的信号可以使用线性插值。
- 如果信号长时间没有更新，可设置最大保持时长，避免将旧值一直填充下去。

经常分析同一类日志时，可以将 DBC 配置、常用信号、计算公式和波形布局保存为预设，下次直接加载。

</details>

## 从源码安装

如果需要使用 AI、命令行、MCP 或修改项目代码，请先按以下步骤搭建环境。

### 1. 下载源码

需要提前安装 Git、Python 3.10 或更高版本（推荐 3.12），以及稳定版 Rust 工具链。Windows 还需要 MSVC C++ 构建工具。

```bash
git clone https://github.com/nevergow/fast-blf-converter.git
cd fast-blf-converter
```

以下命令均在项目根目录执行。

### 2. 创建 Python 虚拟环境

macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
export PYO3_PYTHON="$(python -c 'import sys; print(sys.executable)')"
```

Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PYO3_PYTHON = (Get-Command python).Source
```

`PYO3_PYTHON` 用来指定编译 Rust 扩展时使用的 Python，避免误用其他环境中的 Python。打开新终端时，需要重新激活虚拟环境，编译前再次设置该变量。

### 3. 安装与运行

**只使用命令行或 MCP 服务**

```bash
python -m pip install --no-deps .
python -m cli --help
```

这会编译并安装 Rust 内核，无需安装 PySide6。之后就可以在项目目录下运行 CLI 或配置 MCP 服务。

**需要开发桌面软件或运行完整测试**

```bash
python -m pip install "maturin>=1.15,<2" "PySide6>=6.6" pytest python-can
python -m maturin develop --release
python -c "import fast_blf_core as c; print(c.version(), c.__file__)"
python -m cli --help
```

确认输出的内核版本正确，并且模块路径位于当前的 `.venv` 环境中。然后启动桌面软件。

```bash
python gui/main.py
```

## AI 接入

例如，你可以让 AI 找出电机温度超过 80 ℃ 的时间段、计算电池的最大放电功率，或者将故障前后几秒的波形整理成报告。

项目提供两种接入方式。

- **CLI + Skill** — 适合能够运行本地终端命令的 AI 助手。使用项目自带的 [fast-blf-analysis Skill](skills/fast-blf-analysis/SKILL.md)，让 AI 知道如何读取日志、查询信号、分析异常和导出报告。
- **MCP** — 适合支持 MCP 的 AI 客户端。配置后，AI 可以直接调用项目提供的 5 个分析工具。具体步骤见 [MCP 配置](#mcp-配置与调用)。

如果使用 Codex，可以将 `skills/fast-blf-analysis/` 整个目录复制到项目的 `.agents/skills/` 目录下。其他能够读取本地文件的 AI 助手也可以直接使用项目中的 `SKILL.md`。[Codex Skill 配置说明](https://developers.openai.com/codex/skills/)

完成环境搭建后，可以试着发送以下问题。

> 帮我分析 `fixtures/multi_channel.blf`，CAN 通道 1 的 DBC 使用 `fixtures/demo.dbc`。使用本项目的分析工具，找出车速 Spd 大于等于 3 km/h 且持续至少 1 秒的时间段，告诉我开始时间、结束时间、持续时间和最高车速，最后生成一份带事件标注的报告，保存到 `out/speed.html`。

日志解码和计算都在本机运行。使用云端 AI 时，发送给 AI 的工具结果中可能包含日志路径、信号名称和分析数值。

### 命令行使用示例

源码中已经提供了 [测试日志和 DBC](fixtures/README.md)，可以直接用来练习。

**第一步，查找车速信号**

```bash
python -m cli inspect --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --only-active --keyword Spd
```

**第二步，查看车速的最大值、最小值、平均值等统计数据**

```bash
python -m cli stats --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal ch1/VehSpd/Spd
```

**第三步，找出车速达到 3 km/h 并持续至少 1 秒的时段**

```bash
python -m cli find-events --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --condition "Spd >= 3" --min-duration 1
```

这份测试日志包含 500 个车速样本，平均车速为 2.495 km/h。上面的命令会找到一段符合条件的记录，开始于 3.00 s，结束于 4.99 s，持续 1.99 s，最高车速为 4.99 km/h。

<details>
<summary>更多命令示例</summary>

将车速从 km/h 换算成 m/s。

```bash
python -m cli eval --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --expr "V / 3.6" --var V=Spd --unit m/s
```

查看 2.9 至 3.1 秒之间的波形，最多返回 8 组数据。

```bash
python -m cli slice --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal Spd --start 2.9 --end 3.1 --max-points 8
```

生成带事件标注的 HTML 报告。

```bash
python -m cli export-report --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal Spd --format html --output out/speed.html --annotation "3:4.99:Spd >= 3 km/h"
```

在浏览器中打开生成的 `out/speed.html` 即可查看报告。也可以把事件查询结果保存为 UTF-8 编码的 JSON 文件，再使用 `--annotations-json events.json` 批量添加标注。

如果要导出 CSV 或 Parquet 文件，将 `--format` 改为 `csv` 或 `parquet`，并将 `--output` 改为输出目录。提供标题、结论或标注时，还会生成 `report_summary.json`。

</details>

使用自己的日志时，将上面命令中的文件路径换成实际路径即可。可以重复使用 `--blf` 添加多个日志文件，使用 `--dbc 通道号:文件路径` 为不同 CAN 通道指定 DBC。当前版本除 `inspect` 外，其他分析命令都要求提供 DBC。存在同名信号时，可以使用 `inspect` 返回的完整信号 `key`。

时间参数默认使用相对于日志起点的秒数。CLI 返回 JSON（`schema_version: "1.0"`），方便脚本和 AI 读取。添加 `--pretty` 可以让输出更容易阅读。运行 `python -m cli <命令> --help` 查看具体参数。

## MCP 配置与调用

MCP 可以让 AI 客户端像使用其他工具一样，直接使用 Fast BLF Converter 的分析功能。项目自带 MCP 服务，通过本地进程的标准输入/输出（stdio）与 AI 客户端通信，无需另装 MCP SDK。

### 1. 配置 MCP 服务

先完成[从源码安装](#从源码安装)中的步骤，然后按照所用客户端选择一种配置方式。

**Codex**

将以下内容添加到 `~/.codex/config.toml` 中。

```toml
[mcp_servers.fast-blf-converter]
command = "/path/to/fast-blf-converter/.venv/bin/python"
args = ["-m", "cli.mcp_server"]
cwd = "/path/to/fast-blf-converter"
```

**使用 JSON 配置文件的客户端**（支持 `mcpServers` 和 `cwd`）

```json
{
  "mcpServers": {
    "fast-blf-converter": {
      "command": "/path/to/fast-blf-converter/.venv/bin/python",
      "args": ["-m", "cli.mcp_server"],
      "cwd": "/path/to/fast-blf-converter"
    }
  }
}
```

将示例中的两处路径改为你实际存放项目的绝对路径。

- `command` 是虚拟环境中的 Python 可执行文件。Windows 示例为 `C:/work/fast-blf-converter/.venv/Scripts/python.exe`。
- `cwd` 是项目根目录。Windows 示例为 `C:/work/fast-blf-converter`。
- `args` 用来启动项目中的 MCP 服务，保持示例写法即可。

### 2. 查看工具列表

保存配置后重新加载客户端。Codex 可以通过终端界面的 `/mcp` 查看连接状态。配置成功后，AI 就可以使用这 5 个工具。

| 工具名称 | 功能 |
| --- | --- |
| `blf_inspect` | 查看日志时长、通道、报文和信号列表。 |
| `blf_stats_eval` | 查询最大值、最小值、平均值等统计量，也可以进行公式计算。 |
| `blf_find_events` | 查找符合条件的时间段，例如温度持续超限、状态变化。 |
| `blf_slice` | 查看指定时间段的波形，将每个信号分成最多 200 个时间段，返回各段的最小值、最大值和平均值。 |
| `blf_export_report` | 生成带事件标注的 HTML 报告，或导出 CSV / Parquet 文件。 |

### 3. 试着让 AI 分析一份日志

直接在 AI 对话框中发送上面 [AI 接入](#ai-接入) 的示例问题即可。AI 会根据问题选择合适的工具。

如果正在开发 MCP 客户端，也可以用以下参数直接测试 `blf_find_events` 工具。

```json
{
  "blf_paths": ["fixtures/multi_channel.blf"],
  "dbc": ["1:fixtures/demo.dbc"],
  "condition": "Spd >= 3",
  "min_duration": 1
}
```

正常情况下会返回一段符合条件的记录（`total_matched = 1`）。示例中的相对路径都是以 MCP 配置中的 `cwd` 为起点。

<details>
<summary>MCP 无法连接怎么办？</summary>

可以先在项目根目录激活虚拟环境，再运行 `python -m cli.mcp_server`。服务启动后会等待客户端发送消息。

- 如果提示 `No module named cli`，检查 MCP 配置中的 `cwd` 是否为 Fast BLF Converter 的源码目录。
- 如果提示找不到 `fast_blf_core`，检查 `command` 使用的 Python 是否已经安装项目的 Rust 扩展。

</details>

完整的参数和调用方法见 [AI 与 MCP 使用指南](docs/AI_MCP_GUIDE.md)。Codex 的配置还可以参考 [官方 MCP 文档](https://developers.openai.com/codex/mcp/)。

## 开发与测试

项目使用 Rust 实现解码、计算和数据导出，通过 PyO3 提供 Python 接口。桌面界面基于 PySide6，CLI 和 MCP 也调用这套 Rust 内核。

| 目录 | 主要内容 |
| --- | --- |
| [crates/fast_blf_core/](crates/fast_blf_core/) | Rust 内核，负责日志解析、DBC 解码、信号计算、波形缓存和导出。 |
| [gui/](gui/) | 桌面界面，主窗口在 `main.py`，波形界面在 `plot_view.py`。 |
| [cli/](cli/) | 命令行和 MCP 服务，入口分别为 `main.py` 和 `mcp_server.py`。 |
| [tests/](tests/) | 自动化测试和验收脚本。 |
| [fixtures/](fixtures/) | 用于测试的 BLF、DBC 等示例文件。 |

修改 Python 代码后，重新启动程序即可查看效果。修改 Rust 内核后，需要在虚拟环境中再次执行 `python -m maturin develop --release`，让 Python 加载新编译的内核。

### 运行测试

先激活虚拟环境，并设置 `QT_QPA_PLATFORM=offscreen`，让界面测试可以在后台运行。macOS / Linux 使用 `export QT_QPA_PLATFORM=offscreen`，Windows PowerShell 使用 `$env:QT_QPA_PLATFORM = "offscreen"`。

```bash
cargo test -p fast_blf_core -- --test-threads=1
python -m pytest -q tests/
python tests/acceptance.py
python gui/main.py --selftest-plot
```

Rust 测试中包含性能测试，串行运行可以减少多个用例同时执行对耗时的影响。GUI 测试集中运行较慢时，也可以按测试文件分别执行。只修改 AI 或 MCP 功能时，可以用 `python -m pytest -q tests/test_ai_mcp_server.py` 验证 MCP 调用。

<details>
<summary>macOS 编译与测试常见问题</summary>

项目的 [.cargo/config.toml](.cargo/config.toml) 中包含开发机的 Anaconda 路径，按前面的步骤设置 `PYO3_PYTHON` 可以覆盖默认的 Python 路径。

如果运行 Rust 测试时找不到 Python 动态库（`Library not loaded: @rpath/libpython…dylib`），将当前 Python 的动态库目录加入搜索路径后再试一次。

```bash
python_lib="$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
export DYLD_FALLBACK_LIBRARY_PATH="$python_lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
cargo test -p fast_blf_core -- --test-threads=1
```

</details>

### 打包发布

- Windows 绿色版使用 [build_windows_portable.bat](build_windows_portable.bat) 打包。
- macOS 应用及 DMG 的构建方式见 [发布工作流](.github/workflows/build-windows.yml)。
- Linux 的 Qt 系统依赖和自动测试流程见 [CI 工作流](.github/workflows/ci.yml)。

## 第三方组件与许可

Fast BLF Converter 本身采用 [MIT 许可证](LICENSE)。桌面发行包与源码构建依赖多个第三方开源组件，包括 PySide6 / shiboken6 / Qt 6.12（`LGPL-3.0-only`，动态链接，支持用户自行替换发行目录中的 Qt 动态库）、Apache ECharts 5.5.1（`Apache-2.0`）、CPython 3.12（`PSF-2.0`）、随包分发的系统库（`OpenSSL 3`、`zlib`、`bzip2`、`xz`）以及宽松许可的 Rust crates。

完整的第三方组件清单、源码获取说明与许可全文请参阅 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [`LICENSES/`](LICENSES/) 目录。

[Rust / Python 接口文档](docs/INTERFACE.md) · [MIT 许可证](LICENSE) · [第三方许可声明](THIRD_PARTY_NOTICES.md)
