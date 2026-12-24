<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-v2-dark-en.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-v2-en.png">
    <img alt="Fast BLF Converter — Desktop vehicle log analyzer for Windows and macOS" src="docs/assets/banner-v2-en.png">
  </picture>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md"><strong>简体中文</strong></a>
</p>

<p align="center">
  <a href="https://github.com/nevergow/fast-blf-converter/releases/latest"><img src="https://img.shields.io/github/v/release/nevergow/fast-blf-converter?style=flat-square" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-brightgreen.svg?style=flat-square" alt="MIT Licensed"></a>
  <a href="https://github.com/nevergow/fast-blf-converter/actions/workflows/ci.yml"><img src="https://github.com/nevergow/fast-blf-converter/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center">
  <a href="#download-and-install"><strong>Download</strong></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#export-formats-and-limits">Export formats</a> ·
  <a href="#cli-and-ai-integration-mcp">CLI &amp; MCP</a> ·
  <a href="#known-limitations">Limitations</a> ·
  <a href="#development">Development</a>
</p>

# Fast BLF Converter

Fast BLF Converter is an offline desktop tool for Windows and macOS that opens Vector BLF (CAN / CAN FD) and INCA DAT / ASAM MDF 3.x & 4.x (`.dat`, `.mdf`, `.mf4`) vehicle test recordings, plots min/max-preserving waveforms, and exports decoded data to CSV, Parquet, Excel, or interactive HTML reports. No Python installation or administrator privileges are required for the desktop builds.

## Download and install

Download the package for your platform from [GitHub Releases](https://github.com/nevergow/fast-blf-converter/releases/latest). The desktop app includes English and Simplified Chinese interfaces and runs offline.

| Platform | Release asset | How to launch | Notes |
| --- | --- | --- | --- |
| Windows x64 | `FastBLFConverter-portable.zip` | Extract the entire archive to a folder, then run `FastBLFConverter.exe`. | Portable `onedir` build; no installer, admin rights, or registry writes. Do not run directly from inside the ZIP preview. |
| macOS (Apple Silicon `arm64`) | `FastBLFConverter-macos-arm64.dmg` | Open the DMG and drag `FastBLFConverter.app` to `Applications`. | Open-source build without Apple notarization (see first-launch command below). Built with `MACOSX_DEPLOYMENT_TARGET=12.0` (not verified on every older macOS release). |

> [!NOTE]
> **macOS first launch:** Because the open-source DMG is not Apple-notarized, macOS Gatekeeper may report that the developer cannot be verified or the app is damaged. Run the following once in Terminal after copying the app to `/Applications`:
> ```bash
> xattr -cr /Applications/FastBLFConverter.app
> ```

**Release notes:** See [V2.0.7 release notes](docs/releases/v2.0.7.md) (and [V2.0.6](docs/releases/v2.0.6.md), [V2.0.5](docs/releases/v2.0.5.md), [V2.0.4](docs/releases/v2.0.4.md), [V2.0.3](docs/releases/v2.0.3.md), [V2.0.2](docs/releases/v2.0.2.md), [V2.0.1](docs/releases/v2.0.1.md), [V2.0.0](docs/releases/v2.0.0.md)) for full changes, upgrade notes, and limitations.

## Quick start

Follow this path to open your first recording, inspect waveforms, and export results. If you want sample data to try first, the repository ships synthetic files in [`fixtures/`](fixtures/README.md) (`fixtures/multi_channel.blf` and `fixtures/demo.dbc`).

### 1. Open Vector BLF (CAN / CAN FD) with DBC files

1. **Add logs.** Drag `.blf` files (or a folder of rolling logs) into the window, or use **File → Add Files** (`Ctrl+O`). Multiple files are merged chronologically.
2. **Match DBC files to CAN channels.** In the left **Sources** drawer, right-click a channel (`Ch1`, `Ch2`, …; up to 64 channels via **Add Channel…**) and choose **Add DBC…**, or drag a `.dbc` file onto a channel. Parse errors appear inline on the channel row without blocking other channels.
3. **Select signals and load the plot.** Search by signal, message, unit, or CAN ID (`Ctrl+F`), check the signals you need, and click **Load Plot**.

### 2. Open INCA DAT / ASAM MDF 3.x & 4.x recordings (no DBC required)

INCA `.dat` and ASAM MDF 3.x / 4.x (`.mdf`, `.mf4`) files carry their own channel groups, signal names, units, and conversion formulas (including MDF 4.x `##DZ` Deflate / transposed blocks, `##DL` / `##HL` chunk lists, virtual master time channels, and invalidation bits).

1. Drag `.dat`, `.mdf`, or `.mf4` files directly into the window (or add them via **File → Add Files**).
2. Skip DBC binding — signals appear automatically under the dedicated MDF channel group in **Sources**.
3. Search, check the signals you want, and click **Load Plot** or switch straight to **Batch Export**.

### 3. Inspect waveforms and measure faults

- **Navigate:** Scroll to zoom, left-drag to pan, right-drag (or `Shift` + left-drag) to box-zoom, double-click or press `R` / `F` to fit all. On macOS, trackpad pinch zoom and two-finger pan/scroll are supported.
- **Keep short spikes visible:** Zoomed-out views retain the true minimum and maximum within every displayed bucket, so single-frame voltage dips or current spikes are not averaged away.
- **Measure & compute:** Enable **A/B Cursors** to measure Δt, 1/Δt, and per-signal Δy. Use **Analysis → Computed Signal** to define formula signals, or switch to X-Y plots.
- **Find fault intervals:** Open **Analysis → Event Search…** to filter a signal by threshold/comparison, state change, or edge/slope, with optional minimum duration and time window. Jump to a match on the plot, export the results as CSV, or turn a state-change event directly into an annotation.
- **Bookmark findings:** Use the A/B cursors or current view as the default range, then open **Analysis → Event Annotations → Add Event Annotation…** to attach a label, note, and color to a time range. Annotations appear on the timeline and travel with the `.fbc` project and the offline HTML report.
- **Share visuals:** Export a self-contained offline HTML report from **Export → Export HTML Report…**, or press `Ctrl+Shift+C` to copy a high-resolution plot image to the clipboard.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-plot-dark-en.png">
  <img src="docs/assets/screenshot-plot-light-en.png" alt="Fast BLF Converter waveform analysis workspace" width="100%">
</picture>

### 4. Export decoded data

1. Switch to **Batch Export** in the top bar.
2. Choose the time range — or click **From Plot View** / **From A/B Cursors** to reuse the exact anomaly window you just inspected.
3. Pick **Split by message** (preserves native per-message sample rates with no empty cells) or merge into a single resampled wide table (`1`–`500 Hz`, with zero-order hold, linear interpolation, or no fill, plus optional max hold time).
4. Choose CSV, Parquet, or Excel (`.xlsx`), then click **Start Export**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshot-convert-dark-en.png">
  <img src="docs/assets/screenshot-convert-light-en.png" alt="Fast BLF Converter batch export workspace" width="100%">
</picture>

## Export formats and limits

| Format | Best for | Output structure | Verified limits and behavior |
| --- | --- | --- | --- |
| **CSV** | Universal inspection, scripts, tools without Parquet support | Split by message (`Merged_Ch{ch}_{MsgName}.csv`) or single wide table | No 1M-row spreadsheet ceiling; larger on disk than Parquet. |
| **Parquet** | Large road tests, Python / Polars / PyArrow analysis | Split by message (`Merged_Ch{ch}_{MsgName}.parquet`) or single wide table | Compact columnar output; recommended for multi-million-row exports. |
| **Excel (`.xlsx`)** | Sharing medium-sized summaries with spreadsheet users | Multi-sheet `Merged_Report.xlsx` (one sheet per channel/message) when split, or single-sheet `Merged_All_Signals.xlsx` in wide mode | Hard Excel limits: **1,048,575 data rows** and **16,384 columns** per sheet. If any table exceeds the configured row limit or column cap, export automatically downgrades to CSV without truncation or crash. |
| **Offline HTML** | Sharing interactive waveforms and statistics in a browser | Single self-contained `.html` file with embedded ECharts | Works completely offline; uses min/max bucketed series (default 1,200 buckets via CLI) rather than raw multi-million-row tables. |

Wide-table resampling enforces a `20,000,000` grid-point cap and a configurable memory budget (default `1536 MB`) to avoid out-of-memory crashes on long high-frequency logs.

## What is new in V2.0.7

Key fixes in **V2.0.7** ([full release notes](docs/releases/v2.0.7.md)):

- **Co-axis popups keep live signal metadata:** an open popup now merges the main plot's current per-signal metadata instead of relying only on the session's initial info snapshot. Display names, units, enums and provenance no longer fall back to internal keys after incremental updates, refreshes, renames or reopening.
- **Style and display overrides stay in sync:** colors, line styles, line widths, mean display, custom pen styles, unit overrides and decimal places propagate to an open popup without rebuilding the shared data session.
- **External data keeps its provenance:** CSV/Excel source kind and source identifiers are passed from the external data panel to the canvas and popup, so same-named signals from different files remain distinguishable.

## What is new in V2.0.6

Key fixes in **V2.0.6** ([full release notes](docs/releases/v2.0.6.md)):

- **Multi-sheet Excel recipes keep the real sheet:** the recipe no longer depends on dialog visibility; it always records the worksheet selected in the dialog. Preview and import use the same sheet, data start row, time column, time format, cleaning rules and date system, so an `iso` absolute time column shown green in the preview no longer fails during the actual import.
- **Recipe paste is validated atomically:** pasting a recipe re-reads the named sheet and checks sheet existence, header fingerprint, column indices, time column and format mapping. An invalid recipe is rejected without partially changing the dialog; a valid recipe applies the sheet and refreshes the preview.
- **Preview validates only selected numeric columns:** unselected string or duration columns (for example step type / `HH:mm:ss`) stay neutral and are not counted as abnormal values, while selected numeric columns with genuinely invalid numbers still report errors.
- **Actionable import diagnostics:** a failed import reports the actual sheet, time column, format, succeeded and failed row counts and a few sample failed time values.

## What is new in V2.0.5

Key fixes and improvements in **V2.0.5** ([full release notes](docs/releases/v2.0.5.md)):

- **Legend removal really clears everything:** removing a signal or using **Clear all** now removes its chip and readout row as well as its legend entry and waveform, while the loaded cache is kept so re-adding is fast and never duplicates or resurrects a deleted signal. The eye toggle only hides a waveform — loaded cache, current-view selection and visibility are now distinct states.
- **Fit / zoom / pan work for standalone and mixed sources:** the canvas follows the live session time range instead of a one-time snapshot, and the Rust session recomputes its bounds on load, offset change, merge, split, remove and re-import. Fit covers the true range of the plotted signals; wheel zoom, box zoom, panning and reset-to-global work for BLF, MDF, Excel/CSV and every mix of them.
- **External table signals are off by default:** CSV / Excel / TSV import no longer checks every numeric column or plots it automatically. Pick columns in the file card or use the **Other Data** group's select-all / select-none entries; the time column stays a separate required mapping, and saved recipes still restore their explicit mapping without adding everything to the chart.
- **Co-axis groups in the legend:** signals sharing a Y axis are grouped under a collapsible parent row showing the group name and member count, with a group context menu (rename, unlink co-axis). Each child keeps its own color, eye, unit, readout and menu; the hierarchy follows real `axis_groups` and is restored with the project.
- **DBC channels on demand and a clearer source tree:** only bound, observed, manually added or project-configured CAN channels appear; add, bind and delete channels from the signal library, with channel numbers preserved and a confirmation of the affected binding/signals before deletion (original data files are never touched). MDF, Excel and CSV signals stay under their own source groups, same-named files are disambiguated by directory, and source categories without data keep an add entry.

## What is new in V2.0.4

Key improvements in **V2.0.4** ([full release notes](docs/releases/v2.0.4.md)):

- **External data drop targets:** drag-and-drop highlighting is routed by file suffix — CSV / TSV / XLSX / XLS highlight **Other Data** (auto-expanding it if collapsed), BLF/DAT/MF4 highlight the BLF group, DBC highlights DBC signals, and `.fbc` shows a whole-window project-open hint. Legacy `.xls` files are now supported.
- **Preview = import:** the 50-row preview is computed by the Rust core with the same cleaning and timestamp parsing as the real import, so a green preview means the import succeeds. Trailing `s` / `sec` unit suffixes are stripped automatically, Excel-like custom time formats with presets are supported, and confirming a recipe immediately refreshes the pending state.
- **Selectable Other-Data signals:** each CSV / Excel source expands to list its signals with checkboxes, and the same signals appear in the bottom signal tree (searchable, eye toggle, usable in formulas) and stay visible after importing a BLF. Cards are compact (actions moved to the right-click menu), and empty-column recipes show an explicit hint.
- **Collapse all / expand all:** both the **Other Data** and **DBC Signals** header bars gain a compact button that collapses or expands all child items, with the icon following the current state.
- **Manual multi-file concatenation:** select two or more same-structure files and choose **Merge by time into one source…** from the right-click menu. The dialog shows each segment's time range and overlap/gap estimate, supports reordering and an overlap policy (default: keep the later segment); the merged source deduplicates timestamps, fills missing columns with NaN, records gaps so the canvas does not draw straight lines across them, can be split back into independent files or have single segments removed, and the merged group is saved in `.fbc` projects.
- **MDF robustness:** MDF4 version routing is tightened to 4.xx, MDF4 `start_time_ns` is used for the file start time, and a new L439-like MDF 4.10 fixture covers non-byte-aligned signals and tricky names.

## What is new in V2.0.3

Key fixes in **V2.0.3** ([full release notes](docs/releases/v2.0.3.md)):

- **External bench data import:** the import dialog defaults to Auto time-format detection and previews the first 50 rows; relative seconds are recognized; imported sources stay valid across BLF imports/remounts and app restarts, and real failures show the concrete error text.
- **Event annotation management:** the canvas context menu gains **Manage Annotations…** plus edit/delete shortcuts near an annotation; the manager lists time, label/note and type, and supports jump, edit, delete and clear all.
- **Enum labels on Y-axis ticks:** lanes/axes with a single `VAL_` signal display enum text next to integer ticks (elided, collision-thinned, with padding); full text remains in hover/readout.
- **Large BLF loading:** preview assembly for large logs is faster (a timing probe is included); the live readout gains a per-row eye toggle synced with the canvas and signal tree, reference-line cards elide long signal names, and the sidebar's **Other Data** group is unified with BLF/DBC with all three groups collapsing upward.

## What is new in V2.0.2

Key additions in **V2.0.2** ([full release notes](docs/releases/v2.0.2.md)):

- **GUI event search:** Open **Analysis → Event Search…** to filter one signal by threshold/comparison, state change, or edge/slope, with optional minimum duration and time window. Jump to and highlight a match, export all matches as CSV, or turn a state-change result into an annotation.
- **Timeline event annotations:** Use **Analysis → Event Annotations → Add Event Annotation…** to attach a label, note, and color to the A/B cursor range or current view. Annotations appear on the timeline and are saved with `.fbc` projects and offline HTML reports.
- **Project save workflow:** **File** now offers **Open Project…** (`Ctrl+Shift+O`), **Save Project** (`Ctrl+Shift+S`), **Save Project As…**, and **Recent Projects** (up to 8 entries). Existing `.fbc` projects remain compatible, and annotations round-trip with them.

## What is new in V2.0.1

Key additions and fixes in **V2.0.1** ([full release notes](docs/releases/v2.0.1.md)):

- **Native ASAM MDF 4.x (`.mf4` / `.mdf` v4) support:** Pure-Rust MDF 4.00–4.20 parser & streaming decoder (`crates/fast_blf_core/src/mdf4.rs`) supporting `##DT`, `##DZ` (Deflate and Transposition + Deflate), `##DL` / `##HL` multi-chunk lists, sorted & unsorted (`rec_id_size = 1/2/4/8`) data groups, virtual master time channels, invalidation bits, and `##CC` conversions (linear, rational, tabular, range-tabular, and enum labels) across GUI, CLI/MCP, preview, and batch export.
- **Automatic incremental prefetch for computed signals:** Formulas referencing unchecked/uncached CAN or MDF signals during an active preview session now automatically prefetch only the missing messages/signals in the background and plot the computed curve once ready — without manually checking or plotting raw input signals.
- **Major UI performance & widget-leak fixes:** Virtualized the formula editor signal list (~60×–100× faster startup on 2,000–10,000 DBC signals, O(1) autocomplete), replaced Qt 6's global `app.setStyleSheet()` event storm with per-top-level-window QSS switching (~4.7× faster clean / 37×–185× faster after dialogs), eliminated modal dialog, context menu, and color-swatch widget leaks, deduplicated `SignalChipStrip` rebuilds, and prevented large-DBC `QComboBox` polish stalls.

## What is new in V2.0.0

Key additions in **V2.0.0** ([full release notes](docs/releases/v2.0.0.md)):

- **External bench data & reusable device recipes:** Import multi-sheet `.xlsx` and messy `.csv` / `.tsv` bench recordings (UTF-8 / GB18030, comments, backticks, 10 timestamp formats plus split `Date` + `Time`) via the **External Data** section in **Sources** or drag-and-drop. Preview up to 50 raw rows, align timelines manually (Δt) or with slope-edge suggestions, and save declarative device recipes under `<config_dir>/external_recipes/`.
- **Redesigned formula editor:** Inline signal pills, categorized function catalog, templates, and named computed variables with dependency tracking.
- **Bundled `fast-blf-cli` & v2.0 AI/MCP engine:** Desktop packaging (`packaging/FastBLFConverter.spec`) bundles a headless `fast-blf-cli` console binary alongside the GUI (plus `skills/fast-blf-analysis/`, `docs/schemas/`, and `docs/AI_MCP_GUIDE.md`), adding composable v2.0 primitives (`inspect --schema-version 2.0`, `filter`, `derive`, `aggregate`, `detect`, zero-Qt PNG `render`, `export`, single-session `run` pipelines) and Toolbox v1.0 (`toolbox list` / `toolbox run`).
- **Lightweight `.fbc` project sessions:** Versioned JSON project manifest (`schema_version: "1.0"`) storing relative paths and SHA-256/size fingerprints without embedding raw waveform arrays; open `.fbc` files via drag-and-drop or **File → Add Files** (see [Known limitations](#known-limitations) regarding save entry points).
- **Windows UI & popup polish:** Windows fractional HiDPI (`PassThrough`), DirectWrite font stack, light/dark DWM titlebar integration, resizable pop-out live readouts and floating windows, and resizable legend/readout columns.

## How data flows

BLF recordings require per-channel DBC bindings, while INCA DAT / ASAM MDF 3.x & 4.x files decode directly from their embedded channel metadata; external Excel/CSV bench files also enter the same Rust session for timeline alignment and visualization.

```mermaid
flowchart LR
    BLF["Vector BLF (.blf)"] --> DEC["CAN/FD & DBC Decoder"]
    DBC["DBC Files (.dbc)"] --> DEC
    MDF["INCA DAT / MDF 3.x & 4.x (.dat, .mdf, .mf4)"] --> MDFP["MDF 3.x / 4.x Parser (no DBC)"]
    EXT["Bench Excel / CSV (V2.0.0)"] --> EXTP["External Table Parser"]

    DEC --> CORE["Rust Core (fast_blf_core)"]
    MDFP --> CORE
    EXTP --> CORE

    CORE --> GUI["Desktop Waveform UI"]
    CORE --> EXP["CSV / Parquet / Excel (.xlsx)"]
    CORE --> HTML["Offline HTML Report"]
    CORE --> CLI["Headless CLI & stdio MCP"]
```

## CLI and AI integration (MCP)

Fast BLF Converter includes a headless CLI and a pure-stdlib stdio MCP server (`cli/mcp_server.py`) that execute decoding, statistics, formula evaluation, event detection, and PNG rendering locally in Rust (`fast_blf_core`) without loading raw sample arrays into an LLM context.

### Verified entry points

- **From a source checkout** (no PySide6 required — see [Development](#development)):
  ```bash
  python -m cli --help
  python -m cli mcp
  ```
- **From a V2.0.0 desktop package** (no separate CLI-only Release archive is published; `fast-blf-cli` is packaged inside the desktop builds):
  - Windows (`FastBLFConverter-portable.zip`, after extracting): `fast-blf-cli.exe --help` / `fast-blf-cli.exe mcp`
  - macOS (`FastBLFConverter.app` inside `FastBLFConverter-macos-arm64.dmg`): `/Applications/FastBLFConverter.app/Contents/MacOS/fast-blf-cli --help`

### Minimal verified CLI example

Using the repository's sample fixture (`fixtures/multi_channel.blf` and `fixtures/demo.dbc`):

```bash
python -m cli inspect --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --only-active --keyword Spd
python -m cli find-events --blf fixtures/multi_channel.blf --dbc 1:fixtures/demo.dbc --condition "Spd >= 3" --min-duration 1
```

On the bundled fixture, `find-events` returns JSON (`schema_version: "1.0"`, `total_matched: 1`) identifying one interval from `3.00 s` to `4.99 s` (duration `1.99 s`, peak `4.99 km/h`).

### MCP tools and further reading

The stdio MCP server exposes **5 v1.0 compatibility tools** (`blf_inspect`, `blf_stats_eval`, `blf_find_events`, `blf_slice`, `blf_export_report`), **8 v2.0 composable tools** (`inspect`, `filter`, `derive`, `aggregate`, `detect`, `render`, `export`, `run`), and **2 Toolbox v1.0 tools** (`toolbox_list`, `toolbox_run`).

- Full CLI & MCP setup (Codex TOML / JSON `mcpServers` config): [docs/AI_MCP_GUIDE.md](docs/AI_MCP_GUIDE.md)
- Agent workflow skill: [skills/fast-blf-analysis/SKILL.md](skills/fast-blf-analysis/SKILL.md)
- v2.0 JSON contract & Toolbox developer guide: [docs/AI_INTERFACE_SPEC.md](docs/AI_INTERFACE_SPEC.md) · [docs/TOOLBOX_DEV.md](docs/TOOLBOX_DEV.md)

## Benchmarks

The measurements below are historical synthetic benchmarks recorded on **macOS Apple Silicon (`arm64`, 10 logical CPUs), Python 3.12, Qt offscreen mode**. They document verified runs rather than guaranteed performance on every machine or real-world log.

| Workload | Version tested | Input & baseline | Measured result | Raw record |
| --- | --- | --- | --- | --- |
| Multi-file large BLF streaming | `v1.0.2` | 77 synthetic BLF files, 14.06 GiB (314M frames), 1 selected signal | Scan `3.08 s`, first preview `84 ms`, disk cache `4.20 s`, cached query `6.20 ms`, Parquet export (15.4M rows) `4.29 s`, peak RSS `~2.92 GiB` | [large-v1.0.2.json](docs/performance/large-v1.0.2.json) |
| Batch export throughput | `v1.0.2` | 187 MiB synthetic BLF (4.082M frames), 160 signals across 20 messages (split by message, median of 3 runs) | CSV `1.15 s` (`~3.49M rows/s`, 115.2 MB); Parquet `1.11 s` (`~3.61M rows/s`, 4.34 MB) | [export-csv-v1.0.2.json](docs/performance/export-csv-v1.0.2.json) · [export-parquet-v1.0.2.json](docs/performance/export-parquet-v1.0.2.json) |
| Parallel BLF engine speedup | `v0.10.1` | Compressed BLF (8.3:1 ratio), serial engine vs parallel engine | Scan `295 → 882 MB/s` (3.0×), preview cache `283 → 770 MB/s` (2.7×), CSV export `64 → 539 MB/s` (8.4×) | [v0.10.1 release notes](docs/releases/v0.10.1.md) |
| Waveform UI & spike retention | `v1.0.2` | 2.4M frames, 24 signals (9.6M values), 24 injected single-sample spikes | Zoom/pan `~0.30 s`, hover & A/B cursor `18–24 ms`, peak RSS `~366 MiB`, **24/24 spikes retained** | [waveform-v1.0.2.json](docs/performance/waveform-v1.0.2.json) |

## Known limitations

- **Desktop release platforms:** Official GitHub Releases ship Windows x64 (`FastBLFConverter-portable.zip`) and macOS Apple Silicon `arm64` (`FastBLFConverter-macos-arm64.dmg`). Intel macOS (`x86_64`) and Linux desktop bundles are not provided (Linux CI runs automated headless tests only).
- **Code signing & notarization:** Release binaries are not commercially signed or Apple-notarized. macOS users must run `xattr -cr /Applications/FastBLFConverter.app` on first launch; Windows SmartScreen may prompt on first run.
- **MDF version support:** Supports ASAM **MDF 3.x (3.00–3.30)** and **MDF 4.x (4.00–4.20, `.mf4`)** fixed-length numeric channels, virtual master time channels, invalidation bits, `##DT`/`##DZ` (Deflate & Transposition+Deflate)/`##DL`/`##HL`, and `##CC` conversions. Non-numeric string/VLSD channels and raw CAN bus-logged MDF4 frames are skipped.
- **Excel sheet caps:** `.xlsx` export enforces Excel's 1,048,575 data-row and 16,384 column per-sheet limits and automatically falls back to CSV when exceeded.
- **No separate CLI-only Release archive:** `fast-blf-cli` is bundled inside the V2.0.0 desktop packages rather than published as a standalone download.
- **CLI v1.0 DBC requirement:** In v1.0 CLI commands, subcommands other than `inspect` require DBC bindings; v2.0 session helpers also support MDF inputs.
- **Event search condition scope:** GUI event search covers threshold/comparison, state change, and edge/slope conditions for one signal at a time, with optional minimum duration and a time window; multi-condition searches are not supported yet.

## Troubleshooting

### Desktop users

- **macOS says "cannot verify developer" or "app is damaged":** Run `xattr -cr /Applications/FastBLFConverter.app` once in Terminal after dragging the app into `/Applications`.
- **Windows fails to start or misses DLLs:** Extract the entire `FastBLFConverter-portable.zip` archive to a normal folder before launching `FastBLFConverter.exe`; do not run the executable inside the Windows ZIP preview.
- **A DBC file fails to parse:** Hover over the red channel or DBC row in **Sources** to see the file/line error details. Other CAN channels remain usable.
- **Collecting diagnostic logs:** Open the log folder from the app's **Tools** / **Logs** menu and inspect the tail of `gui.log` (rotating at 10 MB) or `crash.log`.

### Developers

- **macOS `cargo test` fails with `Library not loaded: @rpath/libpython…dylib`:** The repository's [`.cargo/config.toml`](.cargo/config.toml) points to an Anaconda path from the original development machine. Override `PYO3_PYTHON` with your active `.venv` Python and export `DYLD_FALLBACK_LIBRARY_PATH`:
  ```bash
  python_lib="$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
  export DYLD_FALLBACK_LIBRARY_PATH="$python_lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
  cargo test -p fast_blf_core -- --test-threads=1
  ```
- **Rust changes do not show up in Python on macOS:** Run `./scripts/dev_install.sh release` (or `python -m maturin build --release` followed by `pip install --force-reinstall --no-deps`) so the wheel installs into `.venv` rather than another Python environment.
- **MCP client fails to connect:** Run `python -m cli.mcp_server` manually inside the repository root with `.venv` active. `No module named cli` means `cwd` is not the repository root; an `ImportError` on `fast_blf_core` means the configured `command` Python does not have the compiled Rust extension installed.

## Development

The core decoding, signal math, waveform caching, and export engine is written in **Rust** (`PyO3`, `can-dbc`, `Polars`, `blf_asc`, `rust_xlsxwriter`) and exposed as the `fast_blf_core` Python extension. The desktop UI is built with **PySide6**; the CLI and MCP server share the same Rust core without PySide6.

### Requirements

- Git
- Python `>= 3.10` (3.12 recommended; used in CI)
- Stable Rust toolchain (`rustup` / `cargo`)
- Windows only: Microsoft C++ Build Tools (MSVC)

### Run from source

Clone the repository and run all commands from the repository root:

```bash
git clone https://github.com/nevergow/fast-blf-converter.git
cd fast-blf-converter
```

**macOS / Linux (`bash` / `zsh`):**

```bash
python3 -m venv .venv
source .venv/bin/activate
export PYO3_PYTHON="$(python -c 'import sys; print(sys.executable)')"
```

**Windows (PowerShell):**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PYO3_PYTHON = (Get-Command python).Source
```

**CLI / MCP only (no PySide6):**

```bash
python -m pip install --no-deps .
python -m cli --help
```

**Desktop app and full test environment:**

```bash
python -m pip install "maturin>=1.15,<2" "PySide6>=6.6" pytest python-can
python -m maturin develop --release
python -c "import fast_blf_core as c; print(c.version(), c.__file__)"
python gui/main.py
```

On macOS, [`scripts/dev_install.sh`](scripts/dev_install.sh) is also available to build a release wheel, force-install it into `.venv`, and verify that `fast_blf_core` does not link `libpython`.

### Testing

Activate `.venv` and set `QT_QPA_PLATFORM=offscreen` (`export QT_QPA_PLATFORM=offscreen` on macOS/Linux, `$env:QT_QPA_PLATFORM = "offscreen"` in PowerShell) before running GUI tests:

```bash
cargo test -p fast_blf_core -- --test-threads=1
python -m pytest -q tests/
python tests/acceptance.py
python gui/main.py --selftest
python gui/main.py --selftest-config
python gui/main.py --selftest-plot
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs each `tests/test_*.py` file in its own pytest process, `cargo deny check licenses`, `tests/acceptance.py`, and all 5 offscreen selftests (`--selftest`, `--selftest-deep`, `--selftest-config`, `--selftest-fill`, `--selftest-plot`).

### Packaging

- **Windows portable ZIP:** Run [`build_windows_portable.bat`](build_windows_portable.bat) from the repository root (produces `dist\FastBLFConverter\` and `dist\FastBLFConverter-portable.zip` via `packaging/FastBLFConverter.spec`).
- **macOS arm64 `.app` & `.dmg` + Release automation:** Defined in [`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml), triggered manually (`workflow_dispatch`) or on `v*` tag pushes.

### Repository layout

| Path | Role |
| --- | --- |
| [`crates/fast_blf_core/`](crates/fast_blf_core/) | Rust core: BLF/MDF3/MDF4/external-table decoding, DBC parsing, expressions, waveform cache, and CSV/Parquet/XLSX export. |
| [`gui/`](gui/) | PySide6 desktop app (`main.py`, `plot_view.py`, formula editor, external bench data UI, `.fbc` sessions, updater). |
| [`cli/`](cli/) | Headless CLI (`main.py`, `entrypoint.py`), v1/v2 services, Toolbox v1.0, and stdio MCP server (`mcp_server.py`). |
| [`packaging/`](packaging/) | PyInstaller `FastBLFConverter.spec` (`onedir` GUI + `fast-blf-cli`) and app icons. |
| [`skills/fast-blf-analysis/`](skills/fast-blf-analysis/) | Agent skill definition (`SKILL.md`). |
| [`tests/`](tests/) & [`fixtures/`](fixtures/) | Rust/Python test suites, acceptance checks, and synthetic sample BLF/DBC fixtures. |

## License and third-party notices

Fast BLF Converter is licensed under the [MIT License](LICENSE). Desktop distributions and source builds bundle third-party open-source components including PySide6 / shiboken6 / Qt (`LGPL-3.0-only`, dynamically linked; GPLv3-only `QtVirtualKeyboard` excluded), Apache ECharts (`Apache-2.0`), CPython (`PSF-2.0`), and permissive Rust crates. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [`LICENSES/`](LICENSES/) for full license texts and attribution.

[Rust / Python API Reference](docs/INTERFACE.md) · [AI & MCP Guide](docs/AI_MCP_GUIDE.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.md)
