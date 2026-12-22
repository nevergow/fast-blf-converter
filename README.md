<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark-en.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2-en.png">
    <img alt="Fast BLF Converter" src="docs/assets/banner-v2-en.png">
  </picture>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md"><strong>简体中文</strong></a>
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><strong>Download desktop app</strong></a> ·
  <a href="#performance-benchmarks">Performance</a> ·
  <a href="#desktop-quick-start">Quick start</a> ·
  <a href="#build-from-source">Build from source</a> ·
  <a href="#ai-integration">AI integration</a> ·
  <a href="#mcp-setup">MCP setup</a> ·
  <a href="#development-and-testing">Development and testing</a>
</p>

# Fast BLF Converter

Fast BLF Converter is an open-source tool for analyzing vehicle test logs. It is designed for road testing, bench testing, calibration, and CAN bus troubleshooting.

You can open Vector BLF (CAN / CAN FD) and INCA DAT / MDF 3.x recordings, inspect signal waveforms, and export data to CSV, Parquet, or Excel. Through the command-line interface (CLI) and MCP, you can also ask AI assistants to analyze logs, find anomalies, and generate reports.

## Why this project exists

Fast BLF Converter started as a solution to batch conversion of vehicle test logs. A road test can produce dozens of rolling BLF files of around 100 MB each, with hundreds of signals across multiple CAN channels to analyze.

- **Slow conversion.** Decoding and exporting many recordings one at a time takes time. The Rust core processes logs on multiple CPU cores and merges selected files chronologically.
- **Unwieldy exports.** Combining signals recorded at 10 ms, 100 ms, and other intervals leaves gaps in the data and may exceed Excel's row limit. The app supports separate tables per message, resampling, and Parquet for larger datasets.
- **Easy-to-miss faults.** Picking samples at regular intervals can skip a voltage dip or current spike that lasts just one frame. The waveform view retains the actual minimum and maximum values within each displayed time interval.
- **Repetitive analysis.** Finding the same signals, calculating statistics, and searching for anomalies takes time on every new recording. Save reusable presets or automate the analysis with scripts and AI tools.

## Features

- **Waveform analysis** — Combine recordings in chronological order, decode multiple CAN channels with DBC files, zoom into signals, measure with A/B cursors, create calculated signals, and plot X-Y relationships.
- **Large log files** — Stream large multi-file datasets. v1.0.2 was tested with 77 BLF files totaling over 14 GiB. When you zoom out, the plot retains the minimum and maximum values within each displayed interval, so short spikes remain visible.
- **Flexible export** — Export selected signals, messages, or time ranges. Resample signals with different sampling rates onto a common time axis when needed.
- **Offline reports** — Share interactive HTML reports that colleagues can open in a browser to explore waveforms and statistics.
- **AI and automation** — Use the CLI, Agent Skill, or MCP. Even with millions of samples in a log, an AI assistant can query the peak value, when an event occurred, and how long it lasted. Calculations run locally, saving tokens by keeping raw log data out of the model's context.

**v1.0.3** introduces a commercial-grade 8-menu desktop architecture with Signal Statistics and About dialogs, 10 waveform & sidebar UX upgrades (macOS trackpad pinch zoom, inline Y-axis range editor, pop-out/re-dock floating panels, universal computed-signal editing, and unified collapsible signal chips), plus refined bilingual typography. [Full release notes](docs/releases/v1.0.3.md)

## Performance benchmarks

### 1. Can it handle over 14 GiB of logs?

The project has supported streaming previews of large multi-file BLF datasets since v0.9.0. We retested this capability with v1.0.2 using 77 BLF segments with sequential recording times, representing about 42.8 hours of CAN data.

**The input totals 15.10 GB (14.06 GiB) and 314 million frames.**

| Operation | v1.0.2 benchmark |
| --- | --- |
| Scan all 77 BLF files | **3.08 s**, with the total frame count verified |
| Return the first waveform preview data | **84 ms**, with one selected signal |
| Build the disk cache for the selected signal | **4.20 s**, with around 250 MiB of cached data |
| Query a cached full-recording waveform | **6.20 ms**, requesting extrema across 1,000 time intervals |
| Export the selected signal to Parquet | **4.29 s**, with 15.4 million rows |

Large recordings can be streamed from disk and analyzed by selecting the signals you need. The benchmark simulates rolling logs with repeated synthetic frame payloads and consecutive recording timestamps. APFS file clones were used to prepare the input files on macOS. The benchmark calls the Rust core directly to scan, preview, and export in sequence, selecting one signal for preview and export and verifying its 15.4 million samples and waveform extrema. Peak process memory usage across the test was about 2.92 GiB. Preparation time was excluded from the measured operations.

[v1.0.2 large log benchmark](docs/performance/large-v1.0.2.json) · [v0.9.0 release notes for 14 GB+ streaming previews](docs/releases/v0.9.0.md)

### 2. How much can be exported in one operation?

We tested v1.0.2 on an Apple Silicon Mac (10 logical CPUs) with a synthetic **187 MiB BLF containing 4.082 million frames**. The test selected all 160 signals on CAN channel 1 (20 messages with 8 signals each), preserving the original samples and exporting one table per message.

| Format | Signals | Exported rows | Signal values | Time | Export rate |
| --- | ---: | ---: | ---: | ---: | ---: |
| CSV | 160 | 4 million | 32 million | **1.15 s** | About 3.49 million rows/s |
| Parquet | 160 | 4 million | 32 million | **1.11 s** | About 3.61 million rows/s |

Times are medians of three runs per format. Each run produced all 20 tables, with row counts and signal columns checked against the exported files. This dataset produced 115.2 MB of CSV or 4.34 MB of Parquet files.

The benchmark uses the same background worker as the desktop app. In the offscreen test, a Qt timer scheduled every 20 ms recorded a maximum gap of 23.8 ms while exporting, indicating that the main event loop remained responsive.

[Raw CSV benchmark](docs/performance/export-csv-v1.0.2.json) · [Raw Parquet benchmark](docs/performance/export-parquet-v1.0.2.json)

### 3. How much faster is decoding and exporting?

When the earlier serial BLF reader was upgraded to parallel decompression, decoding, and streaming writes, the v0.10.1 compressed BLF benchmark (8.3:1 compression ratio) measured the following improvements.

| Operation | Before | After | Speedup |
| --- | ---: | ---: | ---: |
| BLF scan | 295 MB/s | 882 MB/s | **3.0×** |
| Build waveform preview cache | 283 MB/s | 770 MB/s | **2.7×** |
| Batch conversion to CSV | 64 MB/s | 539 MB/s | **8.4×** |

These are measurements of the project's own engine before and after optimization. Throughput is measured in input log megabytes processed per second. [v0.10.1 performance release notes](docs/releases/v0.10.1.md)

### 4. How responsive is the waveform view with large logs?

The waveform benchmark uses a synthetic recording of **2.4 million frames and 24 signals** (9.6 million original signal values), representing about 67 minutes of CAN data. With the same data and window settings, median interaction latency improved as follows.

| Interaction | Before | After | Speedup |
| --- | ---: | ---: | ---: |
| Zoom timeline | 1,677 ms | 300 ms | **5.6×** |
| Pan timeline | 1,419 ms | 303 ms | **4.7×** |
| Move mouse to inspect signal values | 1,300 ms | 33 ms | **39.6×** |
| Move cursor A | 1,355 ms | 28 ms | **48.1×** |
| Move cursor B | 1,351 ms | 29 ms | **45.9×** |

A fresh v1.0.2 run with the new readout panel and all 24 signals loaded measured around 0.30 s for zooming and panning, and 18–24 ms for hover and A/B cursor interactions, with a peak process memory usage of about 366 MiB. The cache stability check passed after another 144 interactions.

[Baseline benchmark](docs/performance/baseline.json) · [Optimized benchmark](docs/performance/final.json) · [v1.0.2 benchmark](docs/performance/waveform-v1.0.2.json)

### 5. Does zooming out hide short spikes?

A voltage drop or current overshoot can last for a single sample. The overview preserves the actual minimum and maximum values in each displayed interval, which keeps extrema visible even when zoomed out across the entire recording.

We injected 24 single-sample voltage and current spikes into the 2.4-million-frame recording. Both the full overview and zoomed-in windows passed verification. **24/24 test spikes were preserved (100% peak retention)**, and the check still passed after repeated interactions.

These results were measured using synthetic recordings on macOS arm64, Python 3.12, and Qt offscreen mode. Actual performance depends on the hardware, log compression, DBC definitions, selected signals, and export format. The figures above describe tested workloads.

<details>
<summary>Reproduce the benchmarks</summary>

After [building from source](#build-from-source), run these commands with Python 3.12 on macOS / Linux. Skip fixture generation if you already have the corresponding large test files. The independent Parquet verification uses PyArrow.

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
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark-en.png">
  <img src="docs/assets/screenshot-plot-light-en.png" alt="Waveform analysis workspace" width="100%">
</picture>

## Desktop quick start

Download the package for your operating system from [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest). The desktop app supports English and Simplified Chinese, works offline, and requires no Python installation.

| Platform | Download | How to start |
| --- | --- | --- |
| Windows x64 | `FastBLFConverter-portable.zip` | Extract the entire archive and run `FastBLFConverter.exe`. |
| macOS (Apple Silicon) | `FastBLFConverter-macos-arm64.dmg` | Open the disk image and drag the app to Applications. |

1. **Open a log.** Drop BLF, DAT, or MDF files (or a folder of recordings) into the window. For BLF files, add the corresponding DBC file to each CAN channel in **Sources**. For INCA DAT / MDF files, select the signals already defined in the recording.
2. **Inspect waveforms.** Search for the signals you need, select them, and click **Load Plot**. Zoom in, move along the timeline, and use the A/B cursors to measure how long a fault lasts or how much a signal changes.
3. **Export data.** Switch to **Batch Export**, choose a file format and time range, and click **Start Export**. If you have already found an anomaly in the plot, click **From Plot View** or **From A/B Cursors** to use that range directly.
4. **Share your findings.** Export an HTML report from the waveform workspace, or press `Ctrl+Shift+C` to copy a high-resolution screenshot to the clipboard.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-convert-dark-en.png">
  <img src="docs/assets/screenshot-convert-light-en.png" alt="Batch export workspace" width="100%">
</picture>

<details>
<summary>How do I export signals with different sampling rates?</summary>

Suppose vehicle speed updates every 10 ms and temperature every 100 ms. Combining the original samples into one table leaves many empty cells in the temperature column.

- To keep the original samples, split the export by message. Each message gets its own table.
- To align signals for use in Excel or Python, choose a fixed resampling rate, such as 100 Hz (one row every 10 ms). Use zero-order hold for gear and switch states, or linear interpolation for continuously varying signals such as temperature.
- Set a maximum hold time to stop carrying forward old values when a signal goes missing for an extended period.

If you regularly analyze similar logs, save your DBC mappings, signals, formulas, and plot layout as a reusable preset.

</details>

## Build from source

If you plan to use AI, the CLI, MCP, or modify the code, start by setting up the development environment.

### 1. Get the source code

Install Git, Python 3.10 or later (3.12 is recommended), and the stable Rust toolchain. On Windows, you also need the MSVC C++ build tools.

```bash
git clone https://github.com/nevergow/fast-blf-converter.git
cd fast-blf-converter
```

Run the remaining commands from the project directory.

### 2. Create a Python virtual environment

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

`PYO3_PYTHON` tells Rust which Python interpreter to use when building the extension. Activate the virtual environment again when opening a new terminal, and set this variable before building.

### 3. Install and run

**For CLI or MCP use**

```bash
python -m pip install --no-deps .
python -m cli --help
```

This builds and installs the Rust extension without PySide6. You can now run the CLI or set up the MCP server from the project directory.

**For desktop development or the full test suite**

```bash
python -m pip install "maturin>=1.15,<2" "PySide6>=6.6" pytest python-can
python -m maturin develop --release
python -c "import fast_blf_core as c; print(c.version(), c.__file__)"
python -m cli --help
```

Check the core version and make sure the installed module is inside the current `.venv`. Then start the desktop app.

```bash
python gui/main.py
```

## AI integration

You can ask an AI assistant to find when motor temperature exceeds 80°C, calculate battery power, or prepare a report of the seconds around a fault.

There are two ways to connect your assistant.

- **CLI + Skill** — For assistants that can run local terminal commands. The included [fast-blf-analysis Skill](skills/fast-blf-analysis/SKILL.md) explains how to read logs, find signals, analyze anomalies, and export reports.
- **MCP** — For AI clients with MCP support. Once connected, the assistant can call the five analysis tools directly. See [MCP setup](#mcp-setup) below.

For Codex, copy the `skills/fast-blf-analysis/` directory into the project's `.agents/skills/` directory. Other assistants that can read local files may use the project's `SKILL.md` directly. [Codex skills guide](https://developers.openai.com/codex/skills/)

Once you have set up the environment, try asking your assistant the following.

> Analyze `fixtures/multi_channel.blf` using `fixtures/demo.dbc` for CAN channel 1. Use this project's analysis tools to find intervals where vehicle speed (Spd) stays at or above 3 km/h for at least one second. Tell me the start time, end time, duration, and maximum speed, then save an annotated HTML report to `out/speed.html`.

Log decoding and calculations run locally. If you use a cloud-based model, the tool results sent to the model may include log paths, signal names, and measured values.

### CLI examples

The repository already includes [sample logs and DBC files](fixtures/README.md), so you can try the commands right away.

**Step 1. Find the vehicle speed signal**

```bash
python -m cli inspect --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --only-active --keyword Spd
```

**Step 2. Calculate statistics, including minimum, maximum, and mean speed**

```bash
python -m cli stats --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal ch1/VehSpd/Spd
```

**Step 3. Search for intervals where speed stays at or above 3 km/h for at least one second**

```bash
python -m cli find-events --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --condition "Spd >= 3" --min-duration 1
```

The sample recording contains 500 speed samples with a mean of 2.495 km/h. The search finds one matching interval, from 3.00 s to 4.99 s. It lasts 1.99 s and reaches a maximum speed of 4.99 km/h.

<details>
<summary>More CLI examples</summary>

Convert speed from km/h to m/s.

```bash
python -m cli eval --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --expr "V / 3.6" --var V=Spd --unit m/s
```

Inspect the waveform between 2.9 and 3.1 seconds, with at most eight groups of values.

```bash
python -m cli slice --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal Spd --start 2.9 --end 3.1 --max-points 8
```

Generate an HTML report with an event annotation.

```bash
python -m cli export-report --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --signal Spd --format html --output out/speed.html --annotation "3:4.99:Spd >= 3 km/h"
```

Open the resulting `out/speed.html` in a browser. You can also save the event search results as a UTF-8 JSON file and add the annotations with `--annotations-json events.json`.

For CSV or Parquet exports, set `--format` to `csv` or `parquet` and set `--output` to an output directory. Providing a title, conclusion, or annotations also produces `report_summary.json`.

</details>

To use your own logs, replace the file paths in the commands above. Repeat `--blf` for multiple log files and `--dbc CHANNEL:PATH` to assign a DBC file to each CAN channel. In the current version, analysis commands other than `inspect` require a DBC file. If several signals have the same name, use the full signal `key` returned by `inspect`.

Time arguments default to seconds from the start of the recording. The CLI returns JSON (`schema_version: "1.0"`) for scripts and AI assistants to read. Add `--pretty` for more readable output. Run `python -m cli <command> --help` to see available options.

## MCP setup

MCP lets your AI client use Fast BLF Converter's log analysis functions as tools. The included MCP server runs locally and communicates over standard input and output (stdio). No additional MCP SDK is required.

### 1. Configure the server

Complete the [source installation](#build-from-source) first, then use the configuration appropriate for your AI client.

**Codex**

Add the following to `~/.codex/config.toml`.

```toml
[mcp_servers.fast-blf-converter]
command = "/path/to/fast-blf-converter/.venv/bin/python"
args = ["-m", "cli.mcp_server"]
cwd = "/path/to/fast-blf-converter"
```

**Clients with a JSON configuration file** (supporting `mcpServers` and `cwd`)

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

Replace both paths in the example with the actual absolute paths on your computer.

- `command` is the Python executable inside your virtual environment. On Windows, for example, use `C:/work/fast-blf-converter/.venv/Scripts/python.exe`.
- `cwd` is the project directory, such as `C:/work/fast-blf-converter` on Windows.
- `args` starts the built-in MCP server. Keep the value shown in the example.

### 2. Check available tools

Reload your client after saving the configuration. In the Codex terminal UI, use `/mcp` to check the connection. Once connected, the assistant can use these five tools.

| Tool | What it does |
| --- | --- |
| `blf_inspect` | List log duration, channels, messages, and available signals. |
| `blf_stats_eval` | Calculate signal statistics such as min, max, and mean, or evaluate formulas. |
| `blf_find_events` | Find matching intervals, such as sustained temperature violations or changes of state. |
| `blf_slice` | Inspect a selected time range, returning the min, max, and mean for up to 200 intervals per signal. |
| `blf_export_report` | Create annotated HTML reports, or export CSV / Parquet files. |

### 3. Ask your AI assistant to analyze a log

Try the example prompt in [AI integration](#ai-integration). The assistant will choose the relevant tools.

If you are developing an MCP client, you can test the `blf_find_events` tool directly with these arguments.

```json
{
  "blf_paths": ["fixtures/multi_channel.blf"],
  "dbc": ["1:fixtures/demo.dbc"],
  "condition": "Spd >= 3",
  "min_duration": 1
}
```

The response should contain one matching event (`total_matched = 1`). Relative file paths in this example are resolved from the configured `cwd`.

<details>
<summary>What if the MCP server fails to connect?</summary>

Activate the virtual environment in the project directory and try running `python -m cli.mcp_server`. The running server waits for messages from a client.

- If you see `No module named cli`, check whether `cwd` points to the Fast BLF Converter source directory.
- If you see an error importing `fast_blf_core`, check that the Python executable in `command` has the compiled Rust extension installed.

</details>

See the [AI and MCP guide](docs/AI_MCP_GUIDE.md) for more tool parameters and usage examples, and the [Codex MCP guide](https://developers.openai.com/codex/mcp/) for client configuration details.

## Development and testing

Rust handles decoding, calculations, and data export, with Python bindings provided by PyO3. The desktop interface is built with PySide6. The CLI and MCP server use the same Rust core.

| Directory | Contents |
| --- | --- |
| [crates/fast_blf_core/](crates/fast_blf_core/) | Rust core for log parsing, DBC decoding, signal calculations, waveform caching, and export. |
| [gui/](gui/) | Desktop interface. The main window is in `main.py` and the waveform view is in `plot_view.py`. |
| [cli/](cli/) | CLI and MCP server. Their entry points are `main.py` and `mcp_server.py`. |
| [tests/](tests/) | Automated tests and acceptance checks. |
| [fixtures/](fixtures/) | Sample BLF and DBC files used in tests. |

After changing Python code, restart the application to see your changes. After changing Rust code, run `python -m maturin develop --release` again inside the virtual environment to rebuild the extension.

### Run tests

Activate the virtual environment and set `QT_QPA_PLATFORM=offscreen` to allow GUI tests to run in the background. Use `export QT_QPA_PLATFORM=offscreen` on macOS / Linux or `$env:QT_QPA_PLATFORM = "offscreen"` in Windows PowerShell.

```bash
cargo test -p fast_blf_core -- --test-threads=1
python -m pytest -q tests/
python tests/acceptance.py
python gui/main.py --selftest-plot
```

The Rust suite includes performance tests. Running tests serially helps prevent other tests from affecting timing measurements. If GUI tests become slow when run together, run the test files separately. For MCP changes, `python -m pytest -q tests/test_ai_mcp_server.py` verifies the tool calls.

<details>
<summary>macOS build and test troubleshooting</summary>

The repository's [.cargo/config.toml](.cargo/config.toml) contains Anaconda paths from the development machine. Setting `PYO3_PYTHON` during setup overrides the default interpreter path.

If Rust tests cannot find the Python dynamic library (`Library not loaded: @rpath/libpython…dylib`), add the active Python interpreter's library directory to the search path and try again.

```bash
python_lib="$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
export DYLD_FALLBACK_LIBRARY_PATH="$python_lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
cargo test -p fast_blf_core -- --test-threads=1
```

</details>

### Packaging

- Build the Windows portable package with [build_windows_portable.bat](build_windows_portable.bat).
- See the [release workflow](.github/workflows/build-windows.yml) to build the macOS app and DMG.
- See the [CI workflow](.github/workflows/ci.yml) for Linux Qt dependencies and the automated test sequence.

## Third-Party Components & Licenses

Fast BLF Converter is released under the [MIT License](LICENSE). The desktop distribution and source build rely on third-party open-source components, including PySide6 / shiboken6 / Qt 6.12 (`LGPL-3.0-only`, dynamically linked so users can replace the bundled Qt libraries), Apache ECharts 5.5.1 (`Apache-2.0`), CPython 3.12 (`PSF-2.0`), bundled system libraries (`OpenSSL 3`, `zlib`, `bzip2`, `xz`), and permissive Rust crates.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the [`LICENSES/`](LICENSES/) directory for complete attribution, source links, and license texts.

[Rust / Python API reference](docs/INTERFACE.md) · [MIT License](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.md)
