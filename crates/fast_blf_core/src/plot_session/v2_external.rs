//! Stage C (C1–C3): PlotSession integration for external Excel/CSV sources,
//! O(N) manual Δt offset shifting without re-decoding disk/BLF cache, and
//! slope-edge auto-alignment suggestion.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::PathBuf;
use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::error::CoreError;
use crate::exporter::TimeFormat;
use crate::external_table::{
    load_external_table_impl, ExternalLoadSpec, LoadedExternalColumn,
};
use crate::frame_cache::{self, CacheMeta};

use super::computed_query::{build_computed_pyramid_and_stats, ComputedSignalData};
use super::{PlotSession, PrefetchStatus, SessionInner, SessionState};

#[derive(Debug, Clone)]
pub(super) struct ExternalSourceState {
    pub(super) source_id: String,
    pub(super) file_path: String,
    pub(super) file_sha256: String,
    pub(super) sheet_name: Option<String>,
    pub(super) is_relative: bool,
    pub(super) origin_unix_s: Option<f64>,
    pub(super) time_offset_s: f64,
    pub(super) columns: Vec<LoadedExternalColumn>,
    /// 合并段的断档区间（会话 raw 坐标）；普通单文件为空。
    pub(super) gaps: Vec<(f64, f64)>,
}

pub(super) fn materialize_external_column(col: &LoadedExternalColumn, offset_s: f64) -> Arc<ComputedSignalData> {
    let shifted_times: Vec<f64> = col.raw_times.iter().map(|&t| t + offset_s).collect();
    let (pyramid, stats) = build_computed_pyramid_and_stats(&col.values);
    Arc::new(ComputedSignalData {
        key: col.key.clone(),
        name: col.name.clone(),
        unit: if col.unit.is_empty() {
            None
        } else {
            Some(col.unit.clone())
        },
        expr_text: format!("external:{}", col.key),
        times: shifted_times,
        values: col.values.clone(),
        stats,
        pyramid,
    })
}

/// 重新计算会话时间边界：基础报文范围（`base_times`）∪ 当前全部计算/外部信号范围。
///
/// 必须用未被扩写的 `base_times` 作基准，这样删除外部源、改小偏移或移除合并分段后
/// 旧的最大范围会随之收缩；加载/偏移/合并/删除后都调用它，保证
/// `meta.t_min/t_max` 与当前实际参与绘图的数据一致。
pub(super) fn recompute_session_time_bounds(state: &mut SessionState) {
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    let mut any = false;
    if let Some((t0, t1)) = state.base_times {
        if t0.is_finite() && t1.is_finite() {
            lo = t0;
            hi = t1;
            any = true;
        }
    }
    for comp in state.computed.values() {
        if let (Some(&t0), Some(&t1)) = (comp.times.first(), comp.times.last()) {
            if t0.is_finite() && t1.is_finite() {
                if !any {
                    lo = t0;
                    hi = t1;
                    any = true;
                } else {
                    lo = lo.min(t0);
                    hi = hi.max(t1);
                }
            }
        }
    }
    let (lo, hi) = if any { (lo, hi) } else { (0.0, 0.0) };
    let bounds_changed = lo != state.meta.t_min || hi != state.meta.t_max;
    if bounds_changed || !any {
        let mut updated = (*state.meta).clone();
        updated.t_min = lo;
        updated.t_max = hi;
        if any {
            // 外部源的 `abs_min_micros` 只给出起点；`abs_max_micros` 在外部源
            // 首次成为墙钟来源时不会被写入。缺少最大值时 `TimeInfo` 会把
            // 1970 附近的 raw `t_max` 当作绝对值，再被 `max(min)` 夹回起点，
            // 导致 `absolute` 的末端标签与起点相同。这里按当前会话跨度补齐；
            // 混合 BLF 会话中已有真实 `abs_max_micros`，但外部数据扩写范围
            // 后同样需要按新的跨度更新，否则末端标签仍停在旧边界。
            if let Some(min_us) = updated.abs_min_micros {
                if bounds_changed {
                    let span_us = ((hi - lo).max(0.0) * 1e6).round() as i64;
                    updated.abs_max_micros = Some(min_us.saturating_add(span_us));
                }
            }
        } else {
            // 删除最后一个数据源后不残留旧的墙钟边界（否则重新导入相对时间源
            // 时 `absolute` 仍显示上一次数据的年份）。
            updated.abs_min_micros = None;
            updated.abs_max_micros = None;
        }
        state.meta = Arc::new(updated);
    }
}

/// 一段外部数据的会话 raw 时间范围（min start / max end）；无有效样本时返回 (None, None)。
pub(super) fn ext_time_range(columns: &[LoadedExternalColumn]) -> (Option<f64>, Option<f64>) {
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for c in columns {
        if let (Some(&a), Some(&b)) = (c.raw_times.first(), c.raw_times.last()) {
            let (a, b) = if a <= b { (a, b) } else { (b, a) };
            lo = lo.min(a);
            hi = hi.max(b);
        }
    }
    if lo.is_finite() && hi.is_finite() {
        (Some(lo), Some(hi))
    } else {
        (None, None)
    }
}

impl SessionInner {
    pub(super) fn load_external_source_impl(
        &self,
        spec_json: &str,
    ) -> Result<serde_json::Value, CoreError> {
        let spec: ExternalLoadSpec = serde_json::from_str(spec_json)
            .map_err(|e| CoreError::bad_config(format!("外部数据加载配置 JSON 无效：{e}")))?;

        let (sess_abs_origin_s, sess_raw_t_min) = {
            let state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("会话已关闭"));
            }
            let has_data = state.meta.messages.iter().any(|m| m.frames > 0) || !state.computed.is_empty();
            let raw_min = if has_data && state.meta.t_min.is_finite() {
                Some(state.meta.t_min)
            } else {
                None
            };
            (state.meta.abs_min_micros.map(|us| us as f64 * 1e-6), raw_min)
        };

        let loaded = load_external_table_impl(&spec, sess_abs_origin_s, sess_raw_t_min)?;
        let (start_s, end_s) = ext_time_range(&loaded.columns);
        let offset_s = loaded.time_offset_s;

        // Build pyramids outside lock for speed
        let materialized: Vec<(Arc<ComputedSignalData>, u64)> = loaded
            .columns
            .iter()
            .map(|c| (materialize_external_column(c, offset_s), c.failed_count))
            .collect();

        let mut sig_summaries = Vec::with_capacity(materialized.len());
        {
            let mut state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("会话已关闭"));
            }
            // If session has no wall clock yet and external has one, adopt it so absolute axis works!
            if state.meta.abs_min_micros.is_none() {
                if let Some(orig_s) = loaded.origin_unix_s {
                    let mut updated = (*state.meta).clone();
                    updated.abs_min_micros = Some((orig_s * 1e6).round() as i64);
                    state.meta = Arc::new(updated);
                }
            }
            // Remove any previous columns from this same source_id
            // 同一 source_id 重新载入 / 合并覆盖时：旧键若在合并结果里仍存在，
            // 保留它的 active 状态（画布可见性），否则重载后曲线会莫名消失。
            let mut prev_active_keys: Vec<String> = Vec::new();
            if let Some(prev) = state.external_sources.remove(&loaded.source_id) {
                for col in &prev.columns {
                    if state.active.contains(&col.key) {
                        prev_active_keys.push(col.key.clone());
                    }
                    state.computed.remove(&col.key);
                    state.active.remove(&col.key);
                }
            }
            for (comp, failed_count) in &materialized {
                sig_summaries.push(serde_json::json!({
                    "key": comp.key,
                    "name": comp.name,
                    "unit": comp.unit.as_deref().unwrap_or(""),
                    "count": comp.stats.count,
                    "failed_count": failed_count,
                    "vmin": if comp.stats.count > 0 { Some(comp.stats.vmin) } else { None },
                    "vmax": if comp.stats.count > 0 { Some(comp.stats.vmax) } else { None },
                    "mean": if comp.stats.count > 0 { Some(comp.stats.mean) } else { None },
                }));
                state.computed.insert(comp.key.clone(), Arc::clone(comp));
            }
            state.external_sources.insert(
                loaded.source_id.clone(),
                ExternalSourceState {
                    source_id: loaded.source_id.clone(),
                    file_path: loaded.file_path.clone(),
                    file_sha256: loaded.file_sha256.clone(),
                    sheet_name: loaded.sheet_name.clone(),
                    is_relative: loaded.is_relative,
                    origin_unix_s: loaded.origin_unix_s,
                    time_offset_s: loaded.time_offset_s,
                    columns: loaded.columns,
                    gaps: Vec::new(),
                },
            );
            for key in &prev_active_keys {
                if state.computed.contains_key(key) {
                    state.active.insert(key.clone());
                }
            }
            recompute_session_time_bounds(&mut state);
        }

        Ok(serde_json::json!({
            "source_id": loaded.source_id,
            "file_path": loaded.file_path,
            "file_sha256": loaded.file_sha256,
            "sheet_name": loaded.sheet_name,
            "total_rows": loaded.total_rows,
            "parsed_rows": loaded.parsed_rows,
            "failed_time_rows": loaded.failed_time_rows,
            "is_relative": loaded.is_relative,
            "origin_unix_s": loaded.origin_unix_s,
            "time_offset_s": loaded.time_offset_s,
            "signals": sig_summaries,
            "start_s": start_s,
            "end_s": end_s,
        }))
    }

    /// Shift one external source's Δt in memory without re-decoding disk or BLF cache (C3).
    pub(super) fn set_external_offset_impl(
        &self,
        source_id: &str,
        new_offset_s: f64,
    ) -> Result<serde_json::Value, CoreError> {
        if !new_offset_s.is_finite() {
            return Err(CoreError::bad_config("时间偏移 Δt 必须为有限数值（秒）"));
        }
        let cols_snapshot = {
            let state = self.lock_state();
            let Some(src) = state.external_sources.get(source_id) else {
                return Err(CoreError::bad_config(format!(
                    "未找到已加载的外部数据源：{source_id}"
                )));
            };
            src.columns.clone()
        };

        let rebuilt: Vec<Arc<ComputedSignalData>> = cols_snapshot
            .iter()
            .map(|c| materialize_external_column(c, new_offset_s))
            .collect();

        let mut updated_keys = Vec::with_capacity(rebuilt.len());
        {
            let mut state = self.lock_state();
            if let Some(src) = state.external_sources.get_mut(source_id) {
                src.time_offset_s = new_offset_s;
            }
            for comp in rebuilt {
                updated_keys.push(comp.key.clone());
                state.computed.insert(comp.key.clone(), comp);
            }
            recompute_session_time_bounds(&mut state);
        }

        Ok(serde_json::json!({
            "source_id": source_id,
            "time_offset_s": new_offset_s,
            "updated_keys": updated_keys,
        }))
    }

    pub(super) fn remove_external_source_impl(&self, source_id: &str) -> Result<bool, CoreError> {
        let mut state = self.lock_state();
        let Some(prev) = state.external_sources.remove(source_id) else {
            return Ok(false);
        };
        for col in &prev.columns {
            state.computed.remove(&col.key);
            state.active.remove(&col.key);
        }
        recompute_session_time_bounds(&mut state);
        Ok(true)
    }

    /// Suggest Δt = t_ref - t_ext candidates by matching slope edges on reference & external current signals (C3).
    pub(super) fn suggest_external_offset_impl(
        &self,
        ref_key: &str,
        ext_key: &str,
        slope_threshold: f64,
        max_candidates: usize,
    ) -> Result<serde_json::Value, CoreError> {
        if !slope_threshold.is_finite() || slope_threshold <= 0.0 {
            return Err(CoreError::bad_config("slope_threshold 必须为正数"));
        }
        let (streams, _, _, _, _) =
            self.load_v2_streams_and_metas(&[ref_key.to_string(), ext_key.to_string()])?;
        let ref_pts = streams.get(ref_key).cloned().unwrap_or_default();
        let ext_pts = streams.get(ext_key).cloned().unwrap_or_default();

        fn find_edges(pts: &[(f64, f64)], thr: f64) -> Vec<(f64, f64)> {
            // Returns (edge_start_time, signed_peak_slope)
            let mut edges = Vec::new();
            let mut in_edge = false;
            let mut e_start = 0.0;
            let mut e_peak = 0.0;
            let mut e_sign = 0.0;
            for w in pts.windows(2) {
                let dt = w[1].0 - w[0].0;
                if dt <= 0.0 || !dt.is_finite() {
                    if in_edge {
                        edges.push((e_start, e_peak));
                        in_edge = false;
                    }
                    continue;
                }
                let slope = (w[1].1 - w[0].1) / dt;
                if slope.abs() >= thr {
                    let sgn = if slope >= 0.0 { 1.0 } else { -1.0 };
                    if !in_edge {
                        in_edge = true;
                        e_start = w[0].0;
                        e_peak = slope;
                        e_sign = sgn;
                    } else if sgn == e_sign {
                        if slope.abs() > e_peak.abs() {
                            e_peak = slope;
                        }
                    } else {
                        edges.push((e_start, e_peak));
                        e_start = w[0].0;
                        e_peak = slope;
                        e_sign = sgn;
                    }
                } else if in_edge {
                    edges.push((e_start, e_peak));
                    in_edge = false;
                }
            }
            if in_edge {
                edges.push((e_start, e_peak));
            }
            edges
        }

        let ref_edges = find_edges(&ref_pts, slope_threshold);
        let ext_edges = find_edges(&ext_pts, slope_threshold);
        let mut warnings: Vec<String> = Vec::new();

        if ref_edges.is_empty() || ext_edges.is_empty() {
            warnings.push(format!(
                "未检测到足够突变沿（参考信号 {} 处，外部信号 {} 处），请降低斜率阈值或手动输入 Δt",
                ref_edges.len(),
                ext_edges.len()
            ));
            return Ok(serde_json::json!({
                "ref_edges": ref_edges.len(),
                "ext_edges": ext_edges.len(),
                "candidates": [],
                "warnings": warnings,
            }));
        }

        // Pair same-polarity edges and cluster Δt = t_ref - t_ext within 0.25s tolerance
        let mut raw_deltas: Vec<(f64, bool, f64, f64)> = Vec::new();
        for &(tr, sr) in &ref_edges {
            for &(te, se) in &ext_edges {
                let same_pol = (sr > 0.0) == (se > 0.0);
                raw_deltas.push((tr - te, same_pol, tr, te));
            }
        }

        let same_pol_only: Vec<_> = raw_deltas.iter().copied().filter(|x| x.1).collect();
        let inverted_only: Vec<_> = raw_deltas.iter().copied().filter(|x| !x.1).collect();
        let use_list = if !same_pol_only.is_empty() {
            same_pol_only
        } else {
            warnings.push("参考与外部电流突变沿极性相反（可能存在充放电正负号相反），请核对电流方向".to_string());
            inverted_only
        };

        let mut clusters: Vec<(f64, usize, f64, f64)> = Vec::new(); // (mean_dt, count, ref_t, ext_t)
        for (dt, _pol, tr, te) in use_list {
            if let Some(c) = clusters.iter_mut().find(|c| (c.0 - dt).abs() <= 0.25) {
                let n = c.1 as f64;
                c.0 = (c.0 * n + dt) / (n + 1.0);
                c.1 += 1;
            } else {
                clusters.push((dt, 1, tr, te));
            }
        }
        let denom = ref_edges.len().min(ext_edges.len()).max(1) as f64;
        clusters.sort_by(|a, b| {
            b.1.cmp(&a.1)
                .then_with(|| a.0.abs().total_cmp(&b.0.abs()))
        });
        if clusters.len() >= 2 && clusters[0].1 == clusters[1].1 {
            warnings.push("存在多个得票相同的候选偏移 Δt，存在歧义，请人工比对波形后选择".to_string());
        }

        let cap = max_candidates.clamp(1, 10);
        let candidates: Vec<serde_json::Value> = clusters
            .into_iter()
            .take(cap)
            .map(|(dt, cnt, tr, te)| {
                let conf = (cnt as f64 / denom).clamp(0.1, 1.0);
                serde_json::json!({
                    "delta_t_s": (dt * 1e6).round() / 1e6,
                    "matched_edges": cnt,
                    "confidence": (conf * 1000.0).round() / 1000.0,
                    "ref_edge_t": tr,
                    "ext_edge_t": te,
                })
            })
            .collect();

        Ok(serde_json::json!({
            "ref_edges": ref_edges.len(),
            "ext_edges": ext_edges.len(),
            "candidates": candidates,
            "warnings": warnings,
        }))
    }
}

/// Create an empty PlotSession (zero BLF files) ready for external Excel/CSV bench data (C1).
pub fn open_empty_plot_session_impl(cache_dir: PathBuf) -> Result<PlotSession, CoreError> {
    std::fs::create_dir_all(&cache_dir)
        .map_err(|e| CoreError::blf_open(format!("创建缓存目录失败：{e}")))?;
    let meta = Arc::new(CacheMeta {
        format_version: frame_cache::CACHE_FORMAT_VERSION.to_string(),
        key: "external-only".to_string(),
        dbc_hash: String::new(),
        message_set: Vec::new(),
        created_at: 0,
        last_used_at: 0,
        cache_bytes: 0,
        t_min: 0.0,
        t_max: 0.0,
        abs_min_micros: None,
        abs_max_micros: None,
        files: Vec::new(),
        messages: Vec::new(),
        warnings: Vec::new(),
    });
    let state = SessionState {
        meta,
        dir: cache_dir.clone(),
        cache_hit: true,
        evicted_bytes: 0,
        active: BTreeSet::new(),
        pyramids: HashMap::new(),
        time_indices: HashMap::new(),
        pyramid_bytes: 0,
        pyramid_used: HashMap::new(),
        pyramid_seen: std::collections::HashSet::new(),
        pyramid_evictions: 0,
        pyramid_evicted_bytes: 0,
        pyramid_rebuilds: 0,
        time_format: TimeFormat::RelativeS,
        prefetch: PrefetchStatus::default(),
        prefetch_queue: BTreeSet::new(),
        prefetch_mdf_signals: std::collections::HashSet::new(),
        prefetched_messages: std::collections::HashSet::new(),
        warnings: Vec::new(),
        view_errors: 0,
        view_error_first: None,
        signal_filters: HashMap::new(),
        computed: HashMap::new(),
        pending_computed: BTreeMap::new(),
        external_sources: HashMap::new(),
        base_times: None,
        closed: false,
    };
    let inner = Arc::new(SessionInner {
        state: Mutex::new(state),
        cache_dir,
        key: "external-only".to_string(),
        blf_paths: Vec::new(),
        dbc_by_channel: BTreeMap::new(),
        budget_mb: frame_cache::DEFAULT_CACHE_BUDGET_MB,
        catalog: Vec::new(),
        catalog_by_key: HashMap::new(),
        messages: BTreeMap::new(),
        lease: Mutex::new(None),
        last_touch_millis: AtomicU64::new(0),
        prefetch_bytes_done: AtomicU64::new(0),
        prefetch_bytes_total: AtomicU64::new(0),
    });
    Ok(PlotSession { inner })
}

pub(crate) fn json_value_to_py<'py>(
    py: Python<'py>,
    val: &serde_json::Value,
) -> PyResult<Py<PyAny>> {
    match val {
        serde_json::Value::Null => Ok(py.None()),
        serde_json::Value::Bool(b) => Ok(b.into_pyobject(py)?.to_owned().into_any().unbind()),
        serde_json::Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(i.into_pyobject(py)?.into_any().unbind())
            } else if let Some(u) = n.as_u64() {
                Ok(u.into_pyobject(py)?.into_any().unbind())
            } else {
                Ok(n.as_f64().unwrap_or(0.0).into_pyobject(py)?.into_any().unbind())
            }
        }
        serde_json::Value::String(s) => Ok(s.into_pyobject(py)?.into_any().unbind()),
        serde_json::Value::Array(arr) => {
            let list = PyList::empty(py);
            for item in arr {
                list.append(json_value_to_py(py, item)?)?;
            }
            Ok(list.into_any().unbind())
        }
        serde_json::Value::Object(map) => {
            let dict = PyDict::new(py);
            for (k, v) in map {
                dict.set_item(k, json_value_to_py(py, v)?)?;
            }
            Ok(dict.into_any().unbind())
        }
    }
}
