//! Native Rust v2.0 primitives on `PlotSession`: `v2_filter` (N3), `v2_derive` (N4),
//! `v2_aggregate` / `v2_detect` (N5).

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use serde::Deserialize;

use super::computed_query::{
    build_computed_pyramid_and_stats, read_all_signal_samples_multi,
    read_all_signal_samples_single, ComputedSignalData,
};
use super::SessionInner;
use crate::computed::{check_json_bounds, MAX_JSON_NESTING_DEPTH, MAX_SPEC_JSON_BYTES};
use crate::decoder::SignalPlan;
use crate::error::CoreError;
use crate::v2_expr::{
    align_segment_v2, collect_v2_ast_vars, eval_v2_ast_on_grid, extract_filter_segments,
    intersect_segments_with_window, merge_segments, validate_v2_ast, SignalEnumMeta, V2Alignment,
    V2Ast, V2Segment,
};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2DeriveDef {
    key: String,
    id: String,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    unit: String,
    ast: V2Ast,
    #[serde(default)]
    alignment: V2Alignment,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2DeriveBatchSpec {
    definitions: Vec<V2DeriveDef>,
    #[serde(default)]
    window_start_rel: Option<f64>,
    #[serde(default)]
    window_end_rel: Option<f64>,
    #[serde(default)]
    parent_segments_rel: Option<Vec<V2Segment>>,
}

pub(super) struct V2DeriveSignalResult {
    pub key: String,
    pub name: String,
    pub unit: String,
    pub count: u64,
    pub valid_count: u64,
}

pub(super) fn derive_results_to_pylist<'py>(
    py: Python<'py>,
    rows: &[V2DeriveSignalResult],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for r in rows {
        let d = PyDict::new(py);
        d.set_item("key", &r.key)?;
        d.set_item("name", &r.name)?;
        d.set_item("unit", &r.unit)?;
        d.set_item("count", r.count)?;
        d.set_item("valid_count", r.valid_count)?;
        list.append(d)?;
    }
    Ok(list)
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2FilterSpec {
    #[serde(default)]
    condition: Option<V2Ast>,
    #[serde(default)]
    signals: Vec<String>,
    #[serde(default)]
    alignment: V2Alignment,
    #[serde(default)]
    window_start_rel: Option<f64>,
    #[serde(default)]
    window_end_rel: Option<f64>,
    #[serde(default)]
    parent_segments_rel: Option<Vec<V2Segment>>,
}

pub(super) struct V2FilterOutput {
    pub segments: Vec<V2Segment>,
    pub matched_rows: u64,
    pub raw_min: f64,
    pub has_wall_clock: bool,
}

impl V2FilterOutput {
    pub(super) fn to_pydict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let segs = PyList::empty(py);
        for s in &self.segments {
            let d = PyDict::new(py);
            d.set_item("start", s.start)?;
            d.set_item("end", s.end)?;
            d.set_item("duration", s.duration)?;
            d.set_item("end_inclusive", s.end_inclusive)?;
            segs.append(d)?;
        }
        let out = PyDict::new(py);
        out.set_item("segments", segs)?;
        out.set_item("matched_rows", self.matched_rows)?;
        out.set_item("origin_unix_s", if self.has_wall_clock { Some(self.raw_min) } else { None })?;
        out.set_item("has_wall_clock", self.has_wall_clock)?;
        Ok(out)
    }
}

impl SessionInner {
    /// Load raw sample streams and DBC enum metadata for a list of canonical keys.
    ///
    /// Unlike v1 `evaluate_computed_from_json`, catalog signals with 0 observed frames
    /// return an empty stream (`Vec::new()`) so v2 null-aware formulas (`fillna`, `row_*`)
    /// behave per spec §5.1. Unknown keys return `BAD_CONFIG` (mapped to `SIGNAL_NOT_FOUND`).
    pub(super) fn load_v2_streams_and_metas(
        &self,
        keys: &[String],
    ) -> Result<
        (
            HashMap<String, Vec<(f64, f64)>>,
            HashMap<String, SignalEnumMeta>,
            f64,
            f64,
            bool,
        ),
        CoreError,
    > {
        let (dir, meta, existing_computed) = {
            let state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("预览会话已关闭"));
            }
            (state.dir.clone(), Arc::clone(&state.meta), state.computed.clone())
        };
        let raw_min = if meta.t_min.is_finite() { meta.t_min } else { 0.0 };
        let raw_max = if meta.t_max.is_finite() { meta.t_max } else { raw_min };
        let has_wall_clock = meta.abs_min_micros.is_some();

        let mut by_msg: BTreeMap<(u32, u32), Vec<(String, Arc<SignalPlan>)>> = BTreeMap::new();
        let mut raw_streams: HashMap<String, Vec<(f64, f64)>> = HashMap::new();
        let mut metas: HashMap<String, SignalEnumMeta> = HashMap::new();

        for key in keys {
            if raw_streams.contains_key(key) {
                continue;
            }
            if let Some(comp) = existing_computed.get(key) {
                let pairs: Vec<(f64, f64)> = comp
                    .times
                    .iter()
                    .copied()
                    .zip(comp.values.iter().copied())
                    .collect();
                raw_streams.insert(key.clone(), pairs);
                continue;
            }
            let Some(&idx) = self.catalog_by_key.get(key.as_str()) else {
                return Err(CoreError::bad_config(format!(
                    "未知信号 key：`{key}`"
                )));
            };
            let cat = &self.catalog[idx];
            metas.insert(
                key.clone(),
                SignalEnumMeta {
                    enum_values: cat.signal.enum_values.clone(),
                    factor: cat.signal.factor,
                    offset: cat.signal.offset,
                },
            );
            if meta
                .segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name)
                .is_none()
            {
                raw_streams.insert(key.clone(), Vec::new());
                continue;
            }
            by_msg
                .entry((cat.channel, cat.frame_id))
                .or_default()
                .push((key.clone(), Arc::clone(&cat.signal)));
        }

        for ((ch, fid), sigs) in by_msg {
            if ch == crate::mdf3::MDF_VIRTUAL_CHANNEL {
                for (key, sig) in sigs {
                    let Some(seg_meta) = meta.segment_for_signal(ch, fid, &sig.name) else {
                        raw_streams.insert(key, Vec::new());
                        continue;
                    };
                    let samples = read_all_signal_samples_single(&dir, seg_meta, &sig)?;
                    raw_streams.insert(key, samples);
                }
            } else if let Some(msg_meta) = meta.message(ch, fid) {
                let plans: Vec<Arc<SignalPlan>> = sigs.iter().map(|(_, s)| Arc::clone(s)).collect();
                let mut batches = read_all_signal_samples_multi(&dir, msg_meta, &plans)?;
                for (slot, (key, _)) in sigs.into_iter().enumerate() {
                    raw_streams.insert(key, std::mem::take(&mut batches[slot]));
                }
            } else {
                for (key, _) in sigs {
                    raw_streams.insert(key, Vec::new());
                }
            }
        }

        Ok((raw_streams, metas, raw_min, raw_max, has_wall_clock))
    }

    pub(super) fn v2_origin_impl(&self) -> (Option<f64>, bool) {
        let state = self.lock_state();
        match state.meta.abs_min_micros {
            Some(us) => (Some(us as f64 / 1_000_000.0), true),
            None => (None, false),
        }
    }

    pub(super) fn observed_signal_keys(&self) -> Vec<String> {
        let (meta, computed_keys): (Arc<crate::frame_cache::CacheMeta>, Vec<String>) = {
            let state = self.lock_state();
            (Arc::clone(&state.meta), state.computed.keys().cloned().collect())
        };
        let mut keys: Vec<String> = Vec::new();
        for cat in &self.catalog {
            if let Some(seg) = meta.segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name) {
                if seg.frames > 0 {
                    keys.push(cat.key.clone());
                }
            }
        }
        keys.extend(computed_keys);
        keys.sort();
        keys.dedup();
        keys
    }

    pub(super) fn v2_filter_impl(&self, spec_json: &str) -> Result<V2FilterOutput, CoreError> {
        check_json_bounds(spec_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
        let spec: V2FilterSpec = serde_json::from_str(spec_json)
            .map_err(|err| CoreError::bad_config(format!("非法 filter 请求 JSON：{err}")))?;
        spec.alignment.validate()?;
        if let Some(ref cond) = spec.condition {
            validate_v2_ast(cond)?;
        }

        let mut grid_keys_set: BTreeSet<String> = BTreeSet::new();
        for s in &spec.signals {
            grid_keys_set.insert(s.clone());
        }
        if let Some(ref cond) = spec.condition {
            for k in collect_v2_ast_vars(cond) {
                grid_keys_set.insert(k);
            }
        }
        if let V2Alignment::Trigger { ref key, .. } = spec.alignment {
            grid_keys_set.insert(key.clone());
        }
        let grid_keys: Vec<String> = if grid_keys_set.is_empty() {
            self.observed_signal_keys()
        } else {
            grid_keys_set.into_iter().collect()
        };

        let (raw_streams, metas, raw_min, raw_max, has_wall_clock) =
            self.load_v2_streams_and_metas(&grid_keys)?;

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

        let mut all_hits: Vec<V2Segment> = Vec::new();
        let mut total_matched_rows: u64 = 0;

        for seg in eff_segments {
            let (times, vars) = align_segment_v2(
                &grid_keys,
                &raw_streams,
                &spec.alignment,
                seg.start,
                seg.end,
                seg.end_inclusive,
            )?;
            if times.is_empty() {
                continue;
            }
            if let Some(ref cond) = spec.condition {
                let eval_res = eval_v2_ast_on_grid(cond, &times, &vars, &metas)?;
                let mask = eval_res.as_bool()?;
                let (hits, rows) = extract_filter_segments(&times, &mask, spec.alignment.max_gap_s());
                total_matched_rows += rows;
                all_hits.extend(hits);
            } else {
                total_matched_rows += times.len() as u64;
                let s0 = seg.start.max(raw_min);
                let s1 = seg.end.min(raw_max);
                if s1 >= s0 {
                    all_hits.push(V2Segment {
                        start: s0,
                        end: s1,
                        duration: (s1 - s0).max(0.0),
                        end_inclusive: seg.end_inclusive,
                    });
                }
            }
        }

        let merged = merge_segments(all_hits);
        let rel_segments: Vec<V2Segment> = merged
            .into_iter()
            .map(|s| {
                let start = (s.start - raw_min).max(0.0);
                let end = (s.end - raw_min).max(start);
                V2Segment {
                    start,
                    end,
                    duration: (end - start).max(0.0),
                    end_inclusive: s.end_inclusive,
                }
            })
            .collect();

        Ok(V2FilterOutput {
            segments: rel_segments,
            matched_rows: total_matched_rows,
            raw_min,
            has_wall_clock,
        })
    }

    pub(super) fn v2_derive_impl(
        &self,
        spec_json: &str,
    ) -> Result<Vec<V2DeriveSignalResult>, CoreError> {
        check_json_bounds(spec_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
        let spec: V2DeriveBatchSpec = serde_json::from_str(spec_json)
            .map_err(|err| CoreError::bad_config(format!("非法 derive 请求 JSON：{err}")))?;
        if spec.definitions.is_empty() || spec.definitions.len() > 32 {
            return Err(CoreError::bad_config(
                "derive.definitions 数量必须在 1..=32 之间",
            ));
        }

        let (raw_min, raw_max) = {
            let state = self.lock_state();
            if state.closed {
                return Err(CoreError::bad_config("预览会话已关闭"));
            }
            let r0 = if state.meta.t_min.is_finite() { state.meta.t_min } else { 0.0 };
            let r1 = if state.meta.t_max.is_finite() { state.meta.t_max } else { r0 };
            (r0, r1)
        };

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

        let mut results: Vec<V2DeriveSignalResult> = Vec::with_capacity(spec.definitions.len());

        for defn in &spec.definitions {
            defn.alignment.validate()?;
            validate_v2_ast(&defn.ast)?;

            let mut grid_keys_set: BTreeSet<String> = BTreeSet::new();
            for k in collect_v2_ast_vars(&defn.ast) {
                if k == defn.key {
                    return Err(CoreError::bad_config(format!(
                        "派生信号 `{}` 不能循环引用自身",
                        defn.id
                    )));
                }
                grid_keys_set.insert(k);
            }
            if let V2Alignment::Trigger { ref key, .. } = defn.alignment {
                grid_keys_set.insert(key.clone());
            }
            let grid_keys: Vec<String> = if grid_keys_set.is_empty() {
                // Constant-only expression uses observed timeline of the session.
                self.observed_signal_keys()
            } else {
                grid_keys_set.into_iter().collect()
            };

            let (raw_streams, metas, _, _, _) = self.load_v2_streams_and_metas(&grid_keys)?;

            let mut all_times: Vec<f64> = Vec::new();
            let mut all_values: Vec<f64> = Vec::new();

            for seg in &eff_segments {
                let (times, vars) = align_segment_v2(
                    &grid_keys,
                    &raw_streams,
                    &defn.alignment,
                    seg.start,
                    seg.end,
                    seg.end_inclusive,
                )?;
                if times.is_empty() {
                    continue;
                }
                let eval_vec = eval_v2_ast_on_grid(&defn.ast, &times, &vars, &metas)?;
                let vals = eval_vec.as_num(times.len())?;
                all_times.extend_from_slice(&times);
                all_values.extend_from_slice(&vals);
            }

            let count = all_times.len() as u64;
            let valid_count = all_values.iter().filter(|v| v.is_finite()).count() as u64;
            let display_name = defn
                .name
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or(&defn.id)
                .to_string();
            let (pyramid, stats) = build_computed_pyramid_and_stats(&all_values);

            let comp = Arc::new(ComputedSignalData {
                key: defn.key.clone(),
                name: display_name.clone(),
                unit: if defn.unit.trim().is_empty() {
                    None
                } else {
                    Some(defn.unit.clone())
                },
                expr_text: format!("v2:{}", defn.id),
                times: all_times,
                values: all_values,
                stats,
                pyramid,
            });
            {
                let mut state = self.lock_state();
                if state.closed {
                    return Err(CoreError::bad_config("预览会话已关闭"));
                }
                state.computed.insert(defn.key.clone(), Arc::clone(&comp));
                state.active.insert(defn.key.clone());
            }

            results.push(V2DeriveSignalResult {
                key: defn.key.clone(),
                name: display_name,
                unit: defn.unit.clone(),
                count,
                valid_count,
            });
        }

        Ok(results)
    }
}
