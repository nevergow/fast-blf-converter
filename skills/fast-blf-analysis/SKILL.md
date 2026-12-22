---
name: fast-blf-analysis
description: Low-token CAN/BLF/INCA vehicle log analysis workflow using Fast BLF Converter's headless Rust CLI or MCP Server. Use when inspecting BLF/MDF/DAT logs with DBC files, computing signal statistics or formulas, detecting threshold or state-transition anomalies, inspecting narrow waveform envelopes, or generating offline HTML/Parquet/CSV diagnostic reports.
---

# Fast BLF Analysis Skill (Low-Token Workflow)

Use this skill whenever analyzing CAN/BLF/MDF/DAT logs with DBC files via `python -m cli` (or the equivalent MCP tools `blf_*`). All heavy decoding, aggregation, formula evaluation, and event scanning execute natively in Rust (`fast_blf_core`) so you **never** load raw multi-million-row waveform arrays into the LLM context window.

## Core Token-Saving Rules

1. **Follow the 4-stage funnel strictly**:
   `inspect` → `stats` / `eval` & `find-events` → (only if needed) `slice` → `export-report`
2. **Never dump raw CSV/Parquet rows into chat.** Always compute scalar statistics and event windows in Rust first.
3. **Filter aggressively at `inspect` time.** Pass `--only-active` and `--keyword` (supports case-insensitive, unordered tokens, fuzzy matching, and `*`/`?` wildcards) to find exact canonical signal keys (`ch{ch}/{msg}@{id:08X}/{sig}`) without listing thousands of unused DBC signals.
4. **Use `slice` only on narrow windows of interest.** Keep `--max-points` small (default `80`, recommended `60–100`, hard cap `200`). Every bucket preserves exact `[min, max]` extremes so single-frame voltage/current spikes are never lost.
5. **Respect DBC enum semantics.** Never guess mixed enum buckets (`null` means multiple discrete states occurred inside that bucket — zoom in with `find-events --state-change` or a narrower `slice`).
6. **Keep output compact.** Omit `--pretty` during agent execution; stdout is single-line compact JSON (`schema_version: "1.0"`).

---

## Step-by-Step Workflow

### Step 1: Discover Files, Channels, Duration, and Signals (`inspect`)

Always start here to learn total duration, active channels, exact signal keys, units, and DBC `VAL_` enum maps.

```bash
python -m cli inspect \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --only-active \
  --keyword "pack volt curr temp" \
  --limit 50
```

- Repeatable `--blf` supports multi-file chronological sessions.
- `--dbc [CH:]PATH` binds a DBC to a channel (omitting `CH:` defaults to channel `1`).
- Use exact returned `key` values (e.g. `ch1/BMS_Pack@00000100/Pack_V`) in subsequent commands whenever signal names could be ambiguous across channels or messages.

### Step 2: Compute Scalar Metrics, Formulas, and Anomaly Windows (`stats` / `eval` / `find-events`)

Run native Rust calculations directly on raw/computed samples instead of fetching samples into Python or LLM context.

**Scalar statistics over full log or a specific window:**

```bash
python -m cli stats \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --signal "ch1/BMS_Pack@00000100/Pack_V" \
  --signal "ch1/BMS_Pack@00000100/Pack_I" \
  --start 120.0 --end 240.0
```

Returns per signal: `count`, `min`, `max`, `mean`, `p95`, `t_min_val`, `t_max_val`, `first`, `last`, `delta_y`, `integral`, `duration_s`, plus enum labels when DBC `VAL_` exists.

**Evaluate a built-in formula in Rust (e.g., pack power or energy):**

```bash
python -m cli eval \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --expr "A * B / 1000" \
  --var "A=ch1/BMS_Pack@00000100/Pack_V" \
  --var "B=ch1/BMS_Pack@00000100/Pack_I" \
  --name "Pack_Power" --unit "kW"
```

**Find threshold-duration anomalies (`>`, `>=`, `<`, `<=`, `==`, `!=`):**

```bash
python -m cli find-events \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --condition "ch1/BMS_Temp@00000101/MaxCellTemp > 45" \
  --min-duration 10.0 \
  --max-events 50
```

**Find discrete state transitions (e.g., contactor / BMS fault state changes):**

```bash
python -m cli find-events \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --signal "ch1/BMS_State@00000102/MainContactor" \
  --state-change \
  --max-events 50
```

Check `total_matched` and `truncated` in the response. If `truncated: true`, narrow `--start`/`--end` or raise `--min-duration`.

### Step 3 (Optional): Inspect a Narrow Envelope (`slice`)

Only call `slice` after `stats` or `find-events` identifies a narrow time window whose shape, ramp rate, or spike behavior needs inspection.

```bash
python -m cli slice \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --signal "ch1/BMS_Pack@00000100/Pack_V" \
  --start 148.0 --end 156.0 \
  --max-points 80
```

- Returns compact arrays `t`, `min`, `max`, `mean` (plus `enum_label` for single-state buckets, `null` for mixed buckets) directly from Rust `PlotSession.view_keys`.
- Preserves exact min/max spikes within every bucket.

### Step 4: Generate a Deliverable Report (`export-report`)

Produce an offline interactive HTML report (zero external network dependencies, embeddable AI conclusion + event annotation table) or Parquet/CSV tables + `report_summary.json`.

```bash
python -m cli export-report \
  --blf /path/to/log.blf \
  --dbc 1:/path/to/bus1.dbc \
  --signal "ch1/BMS_Pack@00000100/Pack_V" \
  --signal "ch1/BMS_Temp@00000101/MaxCellTemp" \
  --format html \
  --output /path/to/diagnostic_report.html \
  --title "BMS Over-Temperature Diagnostic Report" \
  --conclusion "MaxCellTemp exceeded 45 C for 14.2 s starting at 149.3 s (peak 48.6 C)." \
  --annotation "149.3:163.5:OverTemp:Peak 48.6 C"
```

- `--format` accepts `html` (default), `parquet`, or `csv`.
- `--annotations-json` accepts a JSON array string, a JSON file path, or directly the JSON output of `find-events`.

---

## Unified JSON Contract (`schema_version: "1.0"`)

Every CLI command writes exactly one JSON object to stdout:

- **Success (exit code `0`)**:
  `{"ok":true,"schema_version":"1.0","command":"<cmd>",...}` (command fields appear at the top level)
- **Failure (non-zero exit code)**:
  `{"ok":false,"schema_version":"1.0","command":"<cmd>","error":{"code":"<ERR_CODE>","message":"..."}}`

Common error codes: `BAD_ARGS`, `FILE_NOT_FOUND`, `DBC_ERROR`, `SIGNAL_NOT_FOUND`, `EXPR_ERROR`, `EXPORT_ERROR`, `INTERNAL_ERROR`.

---

## MCP Tool Mapping

When connected via the Fast BLF Converter MCP Server (`python -m cli.mcp_server` or `python -m cli mcp`), the same 5 thin primitives are exposed directly with identical Rust backends and JSON payloads:

| Workflow Stage | CLI Subcommand | MCP Tool Name |
|---|---|---|
| Discover metadata & signals | `python -m cli inspect` | `blf_inspect` |
| Scalar stats & formulas | `python -m cli stats` / `eval` | `blf_stats_eval` |
| Threshold & state-change events | `python -m cli find-events` | `blf_find_events` |
| Bounded min/max envelope | `python -m cli slice` | `blf_slice` |
| HTML / Parquet / CSV report | `python -m cli export-report` | `blf_export_report` |

---

## v2.0 Composable Primitives, Pipeline (`run`), and Toolbox Workflow

For complex multi-step analysis, multi-segment filtering, Excel-like derived formulas, grouped exact aggregation, visual spike screening, and standardized Toolbox plugins, prefer the **v2.0 contract** (`schema_version: "2.0"`, authoritative schema: `docs/schemas/ai_interface_v2.schema.json` and `docs/schemas/toolbox_v1.schema.json`).

### Fixed v2.0 Low-Token Workflow

1. **`inspect` (`--schema-version 2.0`)** — Start with no filters to inspect the file overview and digit-folded directory (`CellV_{N}`), then filter with `--has-data`, `--query`, `--glob`, `--regex`, `--message`, and request `--fields` on demand (`limit` default 30, max 200).
2. **`render` (only when visual screening helps)** — Generate a zero-Qt offscreen PNG (default 1200×600) using Rust min/max pyramids so single-frame spikes stay visible. Over MCP, `render` attaches an `image/png` content block alongside JSON metadata (when ≤ 2 MiB).
3. **`filter` → `derive` → `aggregate` / `detect` (or single-session `run`)** —
   - `filter`: narrow exact `[start, end)` time segments using declarative AST/conditions (supports DBC enum text labels) and persist `context_ref`.
   - `derive`: build named computed variables (math, `if`/`ifs`/`fillna`, `shift`/`diff`/`rate`/`cumsum`/`cumtrapz`/`lowpass`/`delay`, `rolling_*`, `row_*` wildcards).
   - `aggregate`: exact `min`/`max`/`mean`/`std`/`quantile`/`trapz`/`duration_where`/`argmin`/`argmax` with optional `group_by` (`time_bucket` or `enum`).
   - `detect`: exact `threshold`, `state_change`, and `edge` (slope) events.
   - **`run` / `pipeline`**: combine 1..16 steps in a single shared Rust `PlotSession` (`input_from`, `annotations_from`, `summary_from`) to avoid round trips.
4. **`export`** — Deliver `summary`, `envelope` (default 80 buckets), exact `parquet`/`csv` subsets (preferred for downstream modeling), or self-contained `html` reports.
5. **Toolbox (`toolbox list` / `toolbox run` / MCP `toolbox_list` / `toolbox_run`)** — Run trusted registered operators on validated `mapping.json` (DBC SHA-256 fingerprints, canonical units, `charge_positive` current sign flip, and mandatory manual review for uncertain bindings).

### v2.0 & Toolbox CLI / MCP Mapping

| Operation | CLI (`--schema-version 2.0` / `--request`) | MCP Tool Name |
|---|---|---|
| Directory & signal discovery | `python -m cli inspect --schema-version 2.0` | `inspect` |
| Exact segment filtering | `python -m cli filter` | `filter` |
| Declarative derived signals | `python -m cli derive` | `derive` |
| Exact scalar & grouped stats | `python -m cli aggregate` | `aggregate` |
| Threshold / state / edge events | `python -m cli detect` | `detect` |
| Zero-Qt offscreen PNG screening | `python -m cli render` | `render` |
| Summary / envelope / Parquet / CSV / HTML | `python -m cli export` | `export` |
| Single-session multi-step pipeline | `python -m cli run --request pipe.json` | `run` |
| List / run Toolbox operators | `python -m cli toolbox list` / `toolbox run` | `toolbox_list` / `toolbox_run` |

### Error Recovery Rules

- `STALE_CONTEXT` (exit 11): source files or DBC changed since `context_ref` was created — re-run `inspect` / `filter`.
- `LIMIT_EXCEEDED` (exit 10): narrow time window, tighten filters, reduce `return_steps`, or raise `max_rows` explicitly.
- `DEPENDENCY_ERROR` (exit 12): fix forward/unknown/mismatched `input_from`, `annotations_from`, or `summary_from` step references.
- Never pass arbitrary Python scripts, shell expressions, or raw million-row arrays into tool arguments or chat context.
