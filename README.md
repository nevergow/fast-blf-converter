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
  <img src="https://img.shields.io/badge/Version-1.0.0-1C1B19.svg" alt="Version 1.0.0">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-245B7A.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%20Portable%20%7C%20macOS-2E6F56.svg" alt="Platform">
  <img src="https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-C24D2C.svg" alt="Bilingual">
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><strong>Download Latest Release</strong></a>
  ·
  <a href="#use-cases">Use Cases</a>
  ·
  <a href="#key-advantages">Why Fast BLF Converter</a>
  ·
  <a href="#quick-start">Quick Start</a>
  ·
  <a href="#faq">FAQ</a>
  ·
  <a href="#technical-architecture--building-from-source">Technical Architecture</a>
</p>

---

**Fast BLF Converter** is a desktop waveform analyzer and batch log exporter built for automotive test, calibration, and bus-diagnostics engineers working with **Vector `.blf` (CAN / CAN FD)** and **INCA `.dat` (MDF 3.x)** recordings.

Open multi-gigabyte road-test logs in seconds, inspect waveforms across clean full-width lanes with precision cursors, slice the exact time window you care about, and export clean **CSV, Parquet, Excel, or interactive offline HTML reports** — all from a single zero-install application that automatically matches your system language (**English / 简体中文**).

## Interface Preview

> Live screenshots of v1.0.0 — automatically adapts to your GitHub light / dark theme.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark-en.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-plot-light-en.png">
    <img src="docs/assets/screenshot-plot-light-en.png" alt="Fast BLF Converter — Waveform Analysis Workspace" width="100%">
  </picture>
  <br>
  <sub><b>Waveform Analysis Workspace</b>: full-width inline-header lanes with live min/max & A/B cursor readouts, multi-tab synchronized views, floating cursor strip, and compact bottom instrument bar.</sub>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-convert-dark-en.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshot-convert-light-en.png">
    <img src="docs/assets/screenshot-convert-light-en.png" alt="Fast BLF Converter — Batch Export Workspace" width="100%">
  </picture>
  <br>
  <sub><b>Batch Export Workspace</b>: multi-file stitching queue, multi-channel DBC signal selector, docked export configuration with CANalyzer-style time-range slicing (one-click fill from plot viewport or A/B cursors), and CSV / Parquet / Excel output.</sub>
</p>

---

## Use Cases

Fast BLF Converter is designed for day-to-day automotive and industrial bus workflows where heavy commercial suites are overkill or unavailable, and ad-hoc scripts break down on large files:

### 1. Vehicle Road Testing & Endurance Validation
- Drop an entire folder of segmented `.blf` or INCA `.dat` test files and automatically stitch them into one continuous chronological timeline.
- Scroll smoothly through hours of driving data without waiting minutes for full decoding, then extract only the 10-second fault window you actually need.

### 2. Powertrain, EV BMS & Thermal Calibration
- Organize complex analyses into **multi-tab views** (e.g., *Powertrain*, *BMS Thermal*, *Efficiency Map*) sharing the same loaded logs with optional time-axis synchronization.
- Create **derived math channels** on the fly (mechanical/electrical power, deltas, derivatives, integrals, moving averages, low-pass filters) and inspect **X-Y relationship plots** (e.g., torque vs. speed or SOC vs. voltage).

### 3. Anomaly & Glitch Root-Cause Investigation
- Never miss a single-frame spike or brief sensor dropout — every zoom level preserves true peak-to-peak envelopes.
- Place **A/B dual cursors** to measure exact `Δt`, frequency (`1/Δt`), and per-signal `Δy` directly inside each lane header, add pass/fail horizontal **reference lines**, and isolate key channels with one-click **Solo (`S`)** mode or **outlier filtering**.

### 4. Data Analysis & Post-Processing (Python / MATLAB / Excel)
- Avoid sparse spreadsheets full of empty cells: export **one table per message cycle** by default, or generate a **unified resampled wide table** with zero-order hold, linear interpolation, and max-hold timeout protection (so sensor dropouts are never masked by stale values).
- Slice by **exact time range** (just like CANalyzer) — either type start/end seconds or pull directly from your current Waveform viewport or A/B cursors — keeping exports compact, fast, and within Excel's row limits.

### 5. Cross-Team Issue Reporting & Supplier Collaboration
- Export a **self-contained offline HTML report** with interactive synchronized charts and searchable signal statistics — colleagues and suppliers can inspect your findings in any web browser with no software installation and no internet access.
- Save and share **JSON workspace presets** (channel DBC mappings, signal lists, view tabs, math formulas, reference lines, and export settings) so your entire team opens logs with identical setup in one click.

---

## Key Advantages

| Everyday Engineering Pain Point | How Fast BLF Converter Solves It |
|---|---|
| **Slow loading on large road-test logs** | Opens multi-hundred-MB to multi-GB segmented logs rapidly and reopens cached sessions almost instantaneously. |
| **Missed spikes when zooming out** | Preserves true min/max peak envelopes at every zoom level so brief faults never disappear. |
| **Exporting an entire 2-hour log just to check 30 seconds** | Built-in **time-range slicing** lets you extract any `[Start, End]` interval — or grab it in one click from your plot view or A/B cursors. |
| **Messy tables from mixed message periods** | Splits cleanly by message cycle by default, or resamples to a uniform grid with zero-order hold, linear interpolation, and dropout-gap protection. |
| **Switching back and forth between viewer & exporter** | Unified **Waveform / Batch Export** workspace sharing the same files, DBC bindings, and signal selections. |
| **Broken or quirky real-world DBC files** | Automatically handles UTF-8, GB18030, and Windows-1252 encodings, CAN FD (up to 64 bytes), IEEE 754 floats, and multiplexed signals; a faulty DBC on one channel never blocks other channels. |
| **Timestamps not matching CANalyzer** | Switch seamlessly between **Relative (s / ms)**, **Absolute Wall Clock** (aligned with CANalyzer), and **Unix Epoch**. |
| **Locked-down corporate / test-bench PCs** | **Portable, zero-install, 100% offline** — no admin rights, no registry writes, unzip and run anywhere. |
| **Global engineering teams** | Native **English & Simplified Chinese** UI that automatically follows your OS language, with instant live switching in Settings. |

---

## Quick Start

1. **Download & Run**
   - Download `FastBLFConverter-portable.zip` from [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest), extract it to any folder, and launch `FastBLFConverter.exe` (no installation required).
2. **Add Logs & Attach DBC Files**
   - Drag and drop one or more `.blf` / `.dat` files (or an entire folder) into the window.
   - Open **Sources** (top left) and attach `.dbc` files to the matching CAN channels (or drop `.dbc` files directly onto a channel row).
3. **Inspect Waveforms or Batch Export**
   - **Waveform Mode**: Check signals in the Sources drawer and click **Load Plot**. Switch layouts (**Lanes / By Unit / Overlay / Single Y / X-Y**), drop **A/B cursors**, add **Ref Lines** or **ƒ Formulas**, and export **PNG / Window CSV / Offline HTML Report**.
   - **Batch Export Mode**: Switch to **Batch Export** at the top right, choose **CSV / Parquet / Excel**, optionally enable **Slice by time range** (or click **From Plot View / From A/B Cursors**), pick your timeline strategy, and click **Start Export**.

### Useful Keyboard Shortcuts

| Scope | Shortcut | Action |
|---|---|---|
| Global | `Ctrl+O` | Add log files (also supports dragging `.blf`, `.dat`, `.dbc`, or `.json` presets) |
| Global | `Ctrl+K` / `Ctrl+F` | Focus signal search |
| Global | `F5` | Rescan files & channels |
| Global | `Alt+1` / `Alt+2` | Switch between **Waveform** and **Batch Export** |
| Global | `F1` / `Ctrl+/` | Open shortcut reference |
| Waveform | `Ctrl+T` / `Ctrl+W` | Create / close view tab (double-click tab to rename, drag to reorder) |
| Waveform | `Ctrl+B` | Toggle Sources drawer |
| Waveform | `M` | Maximize / restore plot canvas |
| Waveform | `R` / `F` | Fit all axes |
| Waveform | `←` / `→` / `+` / `-` | Pan / zoom time axis |
| Waveform | `Ctrl+Z` / `Ctrl+Y` | Undo / redo viewport zoom & pan |
| Waveform | `Esc` | Clear cursors or cancel box-zoom |
| Export | `Ctrl+Enter` | Start batch export |

---

## FAQ

<details>
<summary><b>Why does a merged wide table have empty cells?</b></summary>

Different CAN messages transmit at different rates (e.g., 10 ms vs. 100 ms). Keep **Split by message cycle** enabled to preserve every message's native rate cleanly. If you need a single merged wide table, select a **Resample Rate** and choose **Zero-order hold** (recommended for discrete states/gears) or **Linear interpolation** (for smooth physical quantities), optionally setting a **Max Hold Gap** so missing frames appear blank rather than stale.
</details>

<details>
<summary><b>How do I make exported timestamps match CANalyzer?</b></summary>

Set **Timestamp Format** to **Absolute Wall Clock** in Export Configuration (or in Waveform **View** settings). Timestamps are then formatted directly from the recording header's wall clock, matching CANalyzer.
</details>

<details>
<summary><b>How do I export only a specific time range from a long log?</b></summary>

In **Batch Export → Export Configuration → Time Range**, check **Slice by time range** and enter relative start/end seconds from the beginning of the log — or inspect the event in **Waveform** first and click **From Plot View** or **From A/B Cursors** to populate the exact interval automatically.
</details>

<details>
<summary><b>How do I switch between English and Simplified Chinese?</b></summary>

By default, Fast BLF Converter automatically follows your computer's operating system language. You can also switch immediately without restarting via **Settings (⚙) → Appearance → Language** (`System` / `简体中文` / `English`).
</details>

<details>
<summary><b>What if Excel has too many rows?</b></summary>

Excel worksheets have a hard limit of 1,048,576 rows. If an export exceeds 1,000,000 rows, Fast BLF Converter automatically switches to CSV and notifies you instead of producing a corrupted workbook. Using **Slice by time range** or **Parquet** format also avoids this limit completely.
</details>

---

## Technical Architecture & Building from Source

> This section is intended for developers, contributors, and maintainers.

### Architecture Overview

Fast BLF Converter pairs a native compiled core with a responsive cross-platform desktop UI:

- **Core Decoding & Export Engine (`crates/fast_blf_core`, Rust + PyO3)**:
  - Streaming multi-threaded `.blf` and MDF 3.x (`.dat`) decoder with Rayon parallelism across files and containers.
  - Bit-level Intel/Motorola extraction, CAN FD 64-byte payloads, IEEE 754 float signals (`SIG_VALTYPE_`), and multiplexed signal decoding, plus conservative DBC encoding/syntax normalization (`UTF-8 BOM / GB18030 / Windows-1252`).
  - Two-pass streaming wide-table resampler with memory budget guards, time-range slicing, and Polars-backed CSV / Parquet / constant-memory Excel output.
  - Disk-backed per-message frame cache and multi-resolution min/max envelope pyramid (`PlotSession`) for millisecond viewport queries and native computed expression evaluation.
- **Desktop Interface (`gui/`, PySide6)**:
  - Custom `QPainter` waveform canvas with virtualized lane rendering, floating instrument controls, interactive cursors, and live Light / Dark themes (`Alabaster & Graphite` / `Anodized Charcoal`).
  - Zero-dependency bilingual i18n layer (`gui/i18n.py`) with automatic OS locale detection and hot-swapping.
  - Self-contained offline HTML report builder (`gui/report_html.py`) embedding Apache ECharts with zero external network requests.

### Build & Run Locally (macOS / Linux / Windows)

Prerequisites: **Rust toolchain (`rustup`)** and **Python 3.10+**.

```bash
# 1. Create virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install maturin PySide6 pytest

# 2. Build and install the release core extension
maturin develop --release

# 3. Launch the GUI
python gui/main.py
```

### Running Tests

```bash
# Python & GUI regression suite (offscreen)
QT_QPA_PLATFORM=offscreen pytest tests/ -q

# Rust core unit & integration tests
cargo test -p fast_blf_core --release
```

### Packaging

- **Windows Portable Zip**: Run `build_windows_portable.bat` on Windows (produces an `--onedir` portable package without UPX or self-extracting wrappers for enterprise AV compatibility).
- **Specs & Docs**: See [`docs/SPEC.md`](docs/SPEC.md), [`docs/INTERFACE.md`](docs/INTERFACE.md), and [`docs/DEPS.md`](docs/DEPS.md).

---

## License

Released under the [MIT License](LICENSE).
