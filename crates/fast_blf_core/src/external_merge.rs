//! 多段外部数据（CSV/XLSX）按清洗后的绝对时间戳纵向拼接（手动、显式触发）。
//!
//! 设计要点：
//! - 拖入多个文件时永远各自独立；只有用户在 GUI 里显式确认「按时间合并」才会走这里。
//! - 各段仍复用 `load_external_table_impl`（同一套解析 / 清洗 / 时间格式口径）。
//! - 合并后时间戳升序、去重（遵循重叠策略），列名取并集，某段缺列时写入 NaN 占位，
//!   段间明显断档记入 `gaps`（绘图用它断开折线，不强行跨缺口拉直线）。
use std::collections::HashMap;

use serde::Deserialize;

use crate::error::CoreError;
use crate::external_table::{
    load_external_table_impl, sha256_hex, ExternalLoadSpec, LoadedExternalColumn,
    LoadedExternalSource,
};

const DEDUPE_EPS: f64 = 1e-9;

#[derive(Debug, Clone, Deserialize)]
pub struct ExternalMergedLoadSpec {
    /// 合并后主条目的 source_id（信号 key 为 `ext/<source_id>/<slug>`）。
    pub source_id: String,
    /// 分段（按用户确认的顺序）。每段是一个普通的 `ExternalLoadSpec`。
    pub segments: Vec<ExternalLoadSpec>,
    /// `prefer_later`（默认，重叠时保留后一段）/ `prefer_earlier` / `keep_all`。
    #[serde(default = "default_overlap_policy")]
    pub overlap_policy: String,
    /// 相邻段间隔超过该阈值（秒）记为断档。默认 1.0s。
    #[serde(default = "default_gap_threshold")]
    pub gap_threshold_s: f64,
}

fn default_overlap_policy() -> String {
    "prefer_later".to_string()
}

fn default_gap_threshold() -> f64 {
    1.0
}

#[derive(Debug, Clone)]
pub struct MergedSegmentSummary {
    pub source_id: String,
    pub file_path: String,
    pub parsed_rows: u64,
    pub failed_time_rows: u64,
    /// 会话 raw 坐标下的第一 / 最后时间戳（用于确认框与合并后 tooltip）。
    pub start_s: Option<f64>,
    pub end_s: Option<f64>,
}

#[derive(Debug, Clone)]
pub struct LoadedMergedExternalSource {
    pub loaded: LoadedExternalSource,
    /// 会话 raw 坐标下的断档区间（start, end）。
    pub gaps: Vec<(f64, f64)>,
    pub segments: Vec<MergedSegmentSummary>,
}

fn approx_same(a: f64, b: f64) -> bool {
    (a - b).abs() <= DEDUPE_EPS * (1.0 + a.abs().max(b.abs()))
}

fn segment_coverage(loaded: &LoadedExternalSource) -> Option<(f64, f64)> {
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for col in &loaded.columns {
        if let (Some(&a), Some(&b)) = (col.raw_times.first(), col.raw_times.last()) {
            let (a, b) = if a <= b { (a, b) } else { (b, a) };
            lo = lo.min(a);
            hi = hi.max(b);
        }
    }
    if lo.is_finite() && hi.is_finite() {
        Some((lo, hi))
    } else {
        None
    }
}

/// 将整个合并结果中的列 key 改成 `ext/<merged_source_id>/<slug>`。
fn merged_column_key(source_id: &str, original_key: &str) -> String {
    let slug = original_key.rsplit('/').next().unwrap_or(original_key);
    format!("ext/{source_id}/{slug}")
}

/// 按时间拼接多段外部数据。`session_abs_origin_s` / `session_raw_t_min` 与
/// `load_external_table_impl` 含义一致（来自当前会话的时间坐标系）。
pub fn load_external_merged_table_impl(
    spec: &ExternalMergedLoadSpec,
    session_abs_origin_s: Option<f64>,
    session_raw_t_min: Option<f64>,
) -> Result<LoadedMergedExternalSource, CoreError> {
    if spec.segments.len() < 2 {
        return Err(CoreError::bad_config("按时间合并至少需要 2 段同结构外部数据"));
    }
    let policy = spec.overlap_policy.as_str();
    if !matches!(policy, "prefer_later" | "prefer_earlier" | "keep_all") {
        return Err(CoreError::bad_config(format!(
            "未知的时间重叠策略：{}（可选 prefer_later / prefer_earlier / keep_all）",
            spec.overlap_policy
        )));
    }
    if !spec.gap_threshold_s.is_finite() || spec.gap_threshold_s < 0.0 {
        return Err(CoreError::bad_config("断档阈值必须是非负有限秒数"));
    }

    let has_session_axis = session_raw_t_min.is_some();
    let mut loaded: Vec<LoadedExternalSource> = Vec::with_capacity(spec.segments.len());
    for seg in &spec.segments {
        let one = load_external_table_impl(seg, session_abs_origin_s, session_raw_t_min)?;
        loaded.push(one);
    }

    // 空会话：每段 absolute 以各自最早时间戳为 0 起；这里统一换算到最早的绝对零点，
    // 保证多段之间的真实时间先后 / 重叠 / 断档关系不丢失。
    if !has_session_axis {
        let global_origin = loaded
            .iter()
            .filter(|l| !l.is_relative)
            .filter_map(|l| l.origin_unix_s)
            .filter(|v| v.is_finite())
            .fold(f64::INFINITY, f64::min);
        if global_origin.is_finite() {
            for l in loaded.iter_mut() {
                if l.is_relative {
                    continue;
                }
                let shift = l.origin_unix_s.unwrap_or(global_origin) - global_origin;
                if shift != 0.0 && shift.is_finite() {
                    for col in &mut l.columns {
                        for t in &mut col.raw_times {
                            *t += shift;
                        }
                    }
                }
            }
        }
    }

    // 各段自己的 Δt 偏移先落到 raw_times 上，合并结果整体偏移归零（后续改偏移仍可整组平移）。
    for l in loaded.iter_mut() {
        let off = l.time_offset_s;
        if off.is_finite() && off != 0.0 {
            for col in &mut l.columns {
                for t in &mut col.raw_times {
                    *t += off;
                }
            }
        }
        l.time_offset_s = 0.0;
    }

    let coverage: Vec<Option<(f64, f64)>> = loaded.iter().map(segment_coverage).collect();

    // ---- 列名并集（按名称合并；顺序按首次出现） ----
    struct UnionCol {
        key: String,
        name: String,
        unit: String,
        samples: Vec<(f64, f64)>,
    }
    let mut union: Vec<UnionCol> = Vec::new();
    let mut by_name: HashMap<String, usize> = HashMap::new();
    for l in &loaded {
        for col in &l.columns {
            if by_name.contains_key(&col.name) {
                continue;
            }
            let idx = union.len();
            by_name.insert(col.name.clone(), idx);
            union.push(UnionCol {
                key: merged_column_key(&spec.source_id, &col.key),
                name: col.name.clone(),
                unit: col.unit.clone(),
                samples: Vec::new(),
            });
        }
    }
    // 同段内重名而键冲突（极少见）：补后缀避免信号 key 撞车。
    {
        let mut seen: HashMap<String, usize> = HashMap::new();
        for u in union.iter_mut() {
            let n = seen.entry(u.key.clone()).or_insert(0);
            *n += 1;
            if *n > 1 {
                u.key = format!("{}_dup{}", u.key, *n);
            }
        }
    }

    let seg_contains = |coverage: &[Option<(f64, f64)>], idx: usize, t: f64| -> bool {
        coverage[idx].is_some_and(|(a, b)| t >= a - DEDUPE_EPS && t <= b + DEDUPE_EPS)
    };

    for u in union.iter_mut() {
        let idx_u = by_name[&u.name];
        let _ = idx_u;
        for (seg_idx, l) in loaded.iter().enumerate() {
            let Some(col) = l.columns.iter().find(|c| c.name == u.name) else {
                // 该段缺少这一列：用 NaN 占位（段首 / 段尾），不中断合并。
                if let Some((a, b)) = coverage[seg_idx] {
                    u.samples.push((a, f64::NAN));
                    if b > a + DEDUPE_EPS {
                        u.samples.push((b, f64::NAN));
                    }
                }
                continue;
            };
            for (&t, &v) in col.raw_times.iter().zip(col.values.iter()) {
                let keep = match policy {
                    "prefer_later" => !(seg_idx + 1..loaded.len())
                        .any(|j| seg_contains(&coverage, j, t)),
                    "prefer_earlier" => {
                        !(0..seg_idx).any(|j| seg_contains(&coverage, j, t))
                    }
                    _ => true,
                };
                if keep {
                    u.samples.push((t, v));
                }
            }
        }
        // 时间升序 + 去重（完全相同的清洗后时间戳）。
        u.samples.sort_by(|a, b| {
            a.0.partial_cmp(&b.0)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut deduped: Vec<(f64, f64)> = Vec::with_capacity(u.samples.len());
        for (t, v) in u.samples.drain(..) {
            if let Some(&(pt, _)) = deduped.last() {
                if approx_same(pt, t) {
                    continue;
                }
            }
            deduped.push((t, v));
        }
        u.samples = deduped;
    }

    // ---- 断档（Gap）----
    let mut intervals: Vec<(f64, f64)> = coverage.iter().flatten().copied().collect();
    intervals.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    let mut merged_runs: Vec<(f64, f64)> = Vec::new();
    for (a, b) in intervals {
        if let Some(last) = merged_runs.last_mut() {
            if a <= last.1 + spec.gap_threshold_s + DEDUPE_EPS {
                if b > last.1 {
                    last.1 = b;
                }
                continue;
            }
        }
        merged_runs.push((a, b));
    }
    let gaps: Vec<(f64, f64)> = merged_runs
        .windows(2)
        .map(|w| (w[0].1, w[1].0))
        .collect();

    // ---- 汇总 ----
    let mut hash_input = String::new();
    for l in &loaded {
        hash_input.push_str(&l.file_sha256);
    }
    let sha_hex = sha256_hex(hash_input.as_bytes());

    let sum_u64 = |get: fn(&LoadedExternalSource) -> u64| -> u64 {
        loaded.iter().map(get).sum()
    };
    let origin_unix_s = if has_session_axis {
        loaded
            .iter()
            .filter(|l| !l.is_relative)
            .filter_map(|l| l.origin_unix_s)
            .filter(|v| v.is_finite())
            .fold(f64::INFINITY, f64::min)
            .finite_or_none()
    } else {
        loaded
            .iter()
            .filter(|l| !l.is_relative)
            .filter_map(|l| l.origin_unix_s)
            .filter(|v| v.is_finite())
            .fold(f64::INFINITY, f64::min)
            .finite_or_none()
    };

    let failed_by_key: HashMap<String, u64> = {
        let mut m = HashMap::new();
        for l in &loaded {
            for c in &l.columns {
                *m.entry(c.name.clone()).or_insert(0) += c.failed_count;
            }
        }
        m
    };

    let columns: Vec<LoadedExternalColumn> = union
        .into_iter()
        .map(|u| {
            let failed_count = failed_by_key.get(&u.name).copied().unwrap_or(0);
            let (raw_times, values) = u.samples.into_iter().unzip();
            LoadedExternalColumn {
                key: u.key,
                name: u.name,
                unit: u.unit,
                raw_times,
                values,
                failed_count,
            }
        })
        .collect();

    let segments: Vec<MergedSegmentSummary> = loaded
        .iter()
        .enumerate()
        .map(|(i, l)| MergedSegmentSummary {
            source_id: l.source_id.clone(),
            file_path: l.file_path.clone(),
            parsed_rows: l.parsed_rows,
            failed_time_rows: l.failed_time_rows,
            start_s: coverage[i].map(|c| c.0),
            end_s: coverage[i].map(|c| c.1),
        })
        .collect();

    let loaded_merged = LoadedExternalSource {
        source_id: spec.source_id.clone(),
        file_path: loaded
            .first()
            .map(|l| l.file_path.clone())
            .unwrap_or_default(),
        file_sha256: sha_hex,
        sheet_name: loaded.first().and_then(|l| l.sheet_name.clone()),
        total_rows: sum_u64(|l| l.total_rows),
        parsed_rows: sum_u64(|l| l.parsed_rows),
        failed_time_rows: sum_u64(|l| l.failed_time_rows),
        is_relative: loaded.iter().all(|l| l.is_relative),
        origin_unix_s,
        time_offset_s: 0.0,
        columns,
    };
    Ok(LoadedMergedExternalSource {
        loaded: loaded_merged,
        gaps,
        segments,
    })
}

trait FiniteOrNone {
    fn finite_or_none(self) -> Option<f64>;
}
impl FiniteOrNone for f64 {
    fn finite_or_none(self) -> Option<f64> {
        if self.is_finite() {
            Some(self)
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn write_csv(dir: &std::path::Path, name: &str, rows: &str) -> String {
        let p = dir.join(name);
        std::fs::write(&p, format!("Time(s),Volt (V),Curr (A)\n{rows}")).unwrap();
        p.to_string_lossy().to_string()
    }

    fn seg_spec(sid: &str, path: &str, with_curr: bool) -> serde_json::Value {
        let mut cols = vec![
            json!({"index": 1, "key": format!("ext/{sid}/Volt_V"), "name": "Volt", "unit": "V"}),
        ];
        if with_curr {
            cols.push(json!({"index": 2, "key": format!("ext/{sid}/Curr_A"), "name": "Curr", "unit": "A"}));
        }
        json!({
            "source_id": sid,
            "path": path,
            "header_row": 0,
            "data_start_row": 1,
            "time_col_index": 0,
            "time_format": "auto",
            "columns": cols,
        })
    }

    fn parse_spec(v: serde_json::Value) -> ExternalMergedLoadSpec {
        serde_json::from_value(v).unwrap()
    }

    #[test]
    fn merge_three_segments_sorts_dedupes_records_gap_and_nan_columns() {
        let tmp = tempfile::tempdir().unwrap();
        let a = write_csv(tmp.path(), "a.csv", "0,1.0,10\n1,1.1,11\n2,1.2,12\n");
        let b = write_csv(tmp.path(), "b.csv", "1.5,2.0,20\n2,2.1,21\n3,2.2,22\n");
        // 第三段故意缺 Curr 列（只有两列），且距上一段 end=3 有 100s 断档
        std::fs::write(tmp.path().join("c.csv"), "Time(s),Volt (V)\n103,3.0\n104,3.1\n").unwrap();
        let c = tmp.path().join("c.csv").to_string_lossy().to_string();

        let spec = parse_spec(json!({
            "source_id": "merged_demo",
            "overlap_policy": "prefer_later",
            "gap_threshold_s": 1.0,
            "segments": [
                seg_spec("a", &a, true),
                seg_spec("b", &b, true),
                seg_spec("c", &c, false),
            ],
        }));
        // 三段用绝对时间戳才便于检验：这里改成 epoch 秒
        let mut spec = spec;
        for (i, seg) in spec.segments.iter_mut().enumerate() {
            let offset = 1_700_000_000.0 + (i as f64) * 1.0; // 注意 b 的时间从 1.5 起 -> 仍是相对时间
            let _ = offset;
            seg.time_format = "relative_s".to_string();
        }
        // 相对时间秒：a 0..2, b 1.5..3, c 103..104
        let merged = load_external_merged_table_impl(&spec, None, None).unwrap();
        let volt = merged.loaded.columns.iter().find(|c| c.name == "Volt").unwrap();
        let curr = merged.loaded.columns.iter().find(|c| c.name == "Curr").unwrap();
        assert_eq!(volt.raw_times, vec![0.0, 1.0, 1.5, 2.0, 3.0, 103.0, 104.0]);
        assert_eq!(volt.values, vec![1.0, 1.1, 2.0, 2.1, 2.2, 3.0, 3.1]);
        // prefer_later: a 在 b 覆盖 [1.5,3] 内的样本被丢弃（2.0 属于 a，被 b 的同刻覆盖） → b 的 2.0=2.1 留下
        // Curr 列 c 段缺失 → NaN 占位在 103 与 104（去重时只留一个 103? 104 also placeholder at end）
        assert!(curr.raw_times.windows(2).all(|w| w[0] < w[1]));
        assert!(curr.values.iter().any(|v| v.is_nan()));
        // 单调、无重复
        assert!(volt.raw_times.windows(2).all(|w| w[0] < w[1]));
        // 断档：3 -> 103
        assert_eq!(merged.gaps.len(), 1);
        assert!((merged.gaps[0].0 - 3.0).abs() < 1e-9);
        assert!((merged.gaps[0].1 - 103.0).abs() < 1e-9);
        // 段摘要
        assert_eq!(merged.segments.len(), 3);
    }

    #[test]
    fn merge_overlap_policies_differ() {
        let tmp = tempfile::tempdir().unwrap();
        let a = write_csv(tmp.path(), "a.csv", "0,1.0,10\n1,1.1,11\n2,1.2,12\n");
        let b = write_csv(tmp.path(), "b.csv", "1,2.0,20\n2,2.1,21\n3,2.2,22\n");
        let make = |policy: &str| {
            parse_spec(json!({
                "source_id": "m",
                "overlap_policy": policy,
                "segments": [seg_spec("a", &a, true), seg_spec("b", &b, true)],
            }))
        };
        let later = load_external_merged_table_impl(&make("prefer_later"), None, None).unwrap();
        let earlier = load_external_merged_table_impl(&make("prefer_earlier"), None, None).unwrap();
        let v_later = &later.loaded.columns[0];
        let v_earlier = &earlier.loaded.columns[0];
        assert_eq!(v_later.raw_times, vec![0.0, 1.0, 2.0, 3.0]);
        assert_eq!(v_later.values, vec![1.0, 2.0, 2.1, 2.2]);
        assert_eq!(v_earlier.raw_times, vec![0.0, 1.0, 2.0, 3.0]);
        assert_eq!(v_earlier.values, vec![1.0, 1.1, 1.2, 2.2]);
        assert!(later.gaps.is_empty() && earlier.gaps.is_empty());
    }

    #[test]
    fn merge_rejects_invalid_inputs() {
        let tmp = tempfile::tempdir().unwrap();
        let a = write_csv(tmp.path(), "a.csv", "0,1.0,10\n");
        let spec = parse_spec(json!({"source_id": "m", "segments": [seg_spec("a", &a, true)]}));
        assert!(load_external_merged_table_impl(&spec, None, None).is_err());
        let bad = parse_spec(json!({
            "source_id": "m",
            "overlap_policy": "bogus",
            "segments": [seg_spec("a", &a, true), seg_spec("b", &a, true)],
        }));
        assert!(load_external_merged_table_impl(&bad, None, None).is_err());
    }
}
