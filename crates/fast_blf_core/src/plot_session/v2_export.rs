//! Native Rust v2.0 Parquet/CSV subset exporter on `PlotSession` (Roadmap N6).
//!
//! Exports exact raw and v2-derived (`calc/...`) signals restricted to effective
//! selection segments `[start, end)` / `end_inclusive`, with optional `resample_hz`,
//! `split_by_message`, strict `max_rows` / 64-file pre-write guards, and atomic commit.

use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use polars::prelude::*;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use serde::Deserialize;

use super::SessionInner;
use crate::computed::{check_json_bounds, MAX_JSON_NESTING_DEPTH, MAX_SPEC_JSON_BYTES};
use crate::error::CoreError;
use crate::v2_expr::{
    align_segment_v2, intersect_segments_with_window, V2Alignment, V2Segment,
};

const MAX_EXPORT_FILES: usize = 64;
const HARD_MAX_ROWS: u64 = 20_000_000;
static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2ExportTableSpec {
    format: String, // "parquet" | "csv"
    signals: Vec<String>,
    output: String,
    #[serde(default = "default_max_rows")]
    max_rows: u64,
    #[serde(default)]
    resample_hz: Option<f64>,
    #[serde(default = "default_true")]
    split_by_message: bool,
    #[serde(default)]
    window_start_rel: Option<f64>,
    #[serde(default)]
    window_end_rel: Option<f64>,
    #[serde(default)]
    parent_segments_rel: Option<Vec<V2Segment>>,
}

fn default_max_rows() -> u64 {
    1_000_000
}
fn default_true() -> bool {
    true
}

pub(super) struct V2ExportArtifact {
    pub path: String,
    pub media_type: String,
    pub bytes: u64,
    pub rows: u64,
}

pub(super) struct V2ExportTableOut {
    pub artifacts: Vec<V2ExportArtifact>,
    pub total_rows: u64,
    pub total_bytes: u64,
}

impl V2ExportTableOut {
    pub(super) fn to_pydict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let list = PyList::empty(py);
        for a in &self.artifacts {
            let d = PyDict::new(py);
            d.set_item("path", &a.path)?;
            d.set_item("media_type", &a.media_type)?;
            d.set_item("bytes", a.bytes)?;
            d.set_item("rows", a.rows)?;
            list.append(d)?;
        }
        let out = PyDict::new(py);
        out.set_item("artifacts", list)?;
        out.set_item("total_rows", self.total_rows)?;
        out.set_item("total_bytes", self.total_bytes)?;
        Ok(out)
    }
}

fn sanitize_table_stem(raw: &str) -> String {
    let mut s: String = raw
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' })
        .collect();
    while s.contains("__") {
        s = s.replace("__", "_");
    }
    let trimmed = s.trim_matches('_');
    if trimmed.is_empty() {
        "Table".to_string()
    } else {
        trimmed.to_string()
    }
}

fn atomic_write_df(df: &mut DataFrame, target: &Path, is_parquet: bool) -> Result<u64, CoreError> {
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent).map_err(|err| {
            CoreError::export_failed(format!("创建输出目录失败：{}（{err}）", parent.display()))
        })?;
    }
    let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let pid = std::process::id();
    let fname = target
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("subset");
    let tmp = target.with_file_name(format!(".{fname}.{pid}.{seq}.tmp"));

    let write_res: Result<(), CoreError> = (|| {
        let mut file = File::create(&tmp).map_err(|err| {
            CoreError::export_failed(format!("创建导出文件失败：{}（{err}）", target.display()))
        })?;
        if is_parquet {
            ParquetWriter::new(&mut file)
                .with_compression(ParquetCompression::Zstd(Some(Default::default())))
                .finish(df)
                .map_err(|err| {
                    CoreError::export_failed(format!("写入 Parquet 失败：{}（{err}）", target.display()))
                })?;
        } else {
            let need_bom = df.get_column_names().iter().any(|n| !n.is_ascii());
            CsvWriter::new(&mut file)
                .include_bom(need_bom)
                .include_header(true)
                .with_float_scientific(Some(false))
                .finish(df)
                .map_err(|err| {
                    CoreError::export_failed(format!("写入 CSV 失败：{}（{err}）", target.display()))
                })?;
        }
        Ok(())
    })();

    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp);
        return Err(err);
    }

    fs::rename(&tmp, target).map_err(|err| {
        let _ = fs::remove_file(&tmp);
        CoreError::export_failed(format!("提交导出文件失败：{}（{err}）", target.display()))
    })?;

    let bytes = fs::metadata(target).map(|m| m.len()).unwrap_or(0);
    Ok(bytes)
}

impl SessionInner {
    fn signal_table_group_and_col(&self, key: &str) -> (String, String) {
        {
            let state = self.lock_state();
            if let Some(comp) = state.computed.get(key) {
                return ("Computed".to_string(), comp.name.clone());
            }
        }
        if let Some(&idx) = self.catalog_by_key.get(key) {
            let cat = &self.catalog[idx];
            return (
                format!("Ch{}_{}", cat.channel, sanitize_table_stem(&cat.message)),
                cat.signal.name.clone(),
            );
        }
        ("Signals".to_string(), key.to_string())
    }

    pub(super) fn v2_export_table_impl(
        &self,
        spec_json: &str,
    ) -> Result<V2ExportTableOut, CoreError> {
        check_json_bounds(spec_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
        let spec: V2ExportTableSpec = serde_json::from_str(spec_json)
            .map_err(|err| CoreError::bad_config(format!("非法 export 请求 JSON：{err}")))?;
        if spec.signals.is_empty() || spec.signals.len() > 32 {
            return Err(CoreError::bad_config("export.signals 数量必须在 1..=32 之间"));
        }
        let is_parquet = match spec.format.as_str() {
            "parquet" => true,
            "csv" => false,
            other => return Err(CoreError::bad_config(format!("不支持的表导出格式：{other:?}"))),
        };
        if spec.max_rows == 0 || spec.max_rows > HARD_MAX_ROWS {
            return Err(CoreError::bad_config(format!(
                "max_rows 必须在 1..={HARD_MAX_ROWS} 之间"
            )));
        }
        let align = match spec.resample_hz {
            Some(hz) => {
                if !hz.is_finite() || hz <= 0.0 || hz > 10_000.0 {
                    return Err(CoreError::bad_config("resample_hz 必须在 (0, 10000] 内"));
                }
                V2Alignment::Fixed { hz, max_gap_s: None }
            }
            None => V2Alignment::Union { max_gap_s: None },
        };

        let (raw_streams, _, raw_min, raw_max, _) = self.load_v2_streams_and_metas(&spec.signals)?;

        let win_lo = match spec.window_start_rel {
            Some(v) if v.is_finite() => raw_min + v,
            Some(_) => return Err(CoreError::bad_config("window_start_rel 必须为有限数")),
            None => raw_min,
        };
        let win_hi = match spec.window_end_rel {
            Some(v) if v.is_finite() => raw_min + v,
            Some(_) => return Err(CoreError::bad_config("window_end_rel 必须为有限数")),
            None => raw_max,
        };
        if win_lo > win_hi {
            return Err(CoreError::bad_config("窗口起点不能大于终点"));
        }
        let parent_raw: Option<Vec<V2Segment>> = spec.parent_segments_rel.map(|segs| {
            segs.into_iter()
                .map(|s| V2Segment {
                    start: raw_min + s.start,
                    end: raw_min + s.end,
                    duration: s.duration,
                    end_inclusive: s.end_inclusive,
                })
                .collect()
        });
        let eff_segments = intersect_segments_with_window(parent_raw.as_deref(), win_lo, win_hi);

        // Partition signals into tables
        let mut tables: BTreeMap<String, Vec<(String, String)>> = BTreeMap::new();
        if spec.split_by_message {
            for sig_key in &spec.signals {
                let (tbl, col) = self.signal_table_group_and_col(sig_key);
                tables.entry(tbl).or_default().push((sig_key.clone(), col));
            }
        } else {
            let mut entries = Vec::with_capacity(spec.signals.len());
            for sig_key in &spec.signals {
                let (_tbl, col) = self.signal_table_group_and_col(sig_key);
                entries.push((sig_key.clone(), col));
            }
            tables.insert("subset".to_string(), entries);
        }

        if tables.len() > MAX_EXPORT_FILES {
            return Err(CoreError::new(
                "LIMIT_EXCEEDED",
                format!("导出分表数量 {} 超过上限 {}", tables.len(), MAX_EXPORT_FILES),
            ));
        }

        // Build all DataFrames in memory first so row-budget checks fail cleanly before writing any file.
        let mut built: Vec<(String, DataFrame, u64)> = Vec::with_capacity(tables.len());
        let mut total_rows: u64 = 0;

        for (tbl_name, sig_pairs) in tables {
            let keys: Vec<String> = sig_pairs.iter().map(|(k, _)| k.clone()).collect();
            let mut all_t: Vec<f64> = Vec::new();
            let mut all_cols: HashMap<String, Vec<Option<f64>>> = keys
                .iter()
                .map(|k| (k.clone(), Vec::new()))
                .collect();

            for seg in &eff_segments {
                let (times, vars) = align_segment_v2(
                    &keys,
                    &raw_streams,
                    &align,
                    seg.start,
                    seg.end,
                    seg.end_inclusive,
                )?;
                let n = times.len();
                if n == 0 {
                    continue;
                }
                total_rows = total_rows.saturating_add(n as u64);
                if total_rows > spec.max_rows {
                    return Err(CoreError::new(
                        "LIMIT_EXCEEDED",
                        format!(
                            "导出总行数超过预算上限（>{} 行）；请缩小时间窗、减少信号或提高 max_rows",
                            spec.max_rows
                        ),
                    ));
                }
                for &rt in &times {
                    all_t.push((rt - raw_min).max(0.0));
                }
                for k in &keys {
                    let col_vec = all_cols.get_mut(k).unwrap();
                    if let Some(vals) = vars.get(k) {
                        col_vec.extend(vals.iter().map(|&v| if v.is_finite() { Some(v) } else { None }));
                    } else {
                        col_vec.extend(std::iter::repeat_n(None, n));
                    }
                }
            }

            // Disambiguate duplicate column names inside the same table
            let mut used_names: HashMap<String, usize> = HashMap::new();
            let mut df_cols: Vec<Column> = Vec::with_capacity(keys.len() + 1);
            df_cols.push(Column::from(Series::new("timestamp".into(), all_t)));
            for (sig_key, raw_col) in &sig_pairs {
                let count = used_names.entry(raw_col.clone()).or_insert(0);
                *count += 1;
                let col_name = if *count == 1 && raw_col != "timestamp" {
                    raw_col.clone()
                } else {
                    sig_key.replace('/', "_")
                };
                let vals = all_cols.remove(sig_key).unwrap_or_default();
                df_cols.push(Column::from(Series::new(col_name.into(), vals)));
            }

            let df = DataFrame::new_infer_height(df_cols)
                .map_err(|err| CoreError::export_failed(format!("构建导出表失败：{err}")))?;
            let nrows = df.height() as u64;
            built.push((tbl_name, df, nrows));
        }

        let ext = if is_parquet { "parquet" } else { "csv" };
        let media_type = if is_parquet {
            "application/vnd.apache.parquet".to_string()
        } else {
            "text/csv".to_string()
        };
        let out_path = PathBuf::from(&spec.output);
        let direct_file = built.len() == 1
            && out_path
                .extension()
                .and_then(|e| e.to_str())
                .is_some_and(|e| e.eq_ignore_ascii_case(ext));

        let mut artifacts: Vec<V2ExportArtifact> = Vec::with_capacity(built.len());
        let mut total_bytes: u64 = 0;

        for (tbl_name, mut df, nrows) in built {
            let target = if direct_file {
                out_path.clone()
            } else {
                out_path.join(format!("{tbl_name}.{ext}"))
            };
            let bytes = atomic_write_df(&mut df, &target, is_parquet)?;
            let abs_path = fs::canonicalize(&target).unwrap_or(target);
            total_bytes = total_bytes.saturating_add(bytes);
            artifacts.push(V2ExportArtifact {
                path: abs_path.to_string_lossy().to_string(),
                media_type: media_type.clone(),
                bytes,
                rows: nrows,
            });
        }

        Ok(V2ExportTableOut {
            artifacts,
            total_rows,
            total_bytes,
        })
    }
}
