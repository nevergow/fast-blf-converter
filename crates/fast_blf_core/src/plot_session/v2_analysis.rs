//! Native Rust v2.0 `aggregate` and `detect` exact analysis primitives (Roadmap N5).
//!
//! Implements `docs/AI_INTERFACE_SPEC.md` Sections 6–7 on raw decoded/derived samples
//! with exact linear-interpolated bucket/enum-boundary splitting for `trapz`,
//! `duration_where`, population `std`, linear `quantile`, and `threshold`/`state_change`/`edge`
//! event detection respecting selection segment boundaries.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use serde::Deserialize;

use super::SessionInner;
use crate::computed::{check_json_bounds, MAX_JSON_NESTING_DEPTH, MAX_SPEC_JSON_BYTES};
use crate::error::CoreError;
use crate::v2_expr::{
    align_segment_v2, collect_v2_ast_vars, eval_v2_ast_on_grid, intersect_segments_with_window,
    parse_duration_str, validate_v2_ast, SignalEnumMeta, V2Alignment, V2Ast, V2Segment,
};

const EPS: f64 = 1e-9;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2MetricSpec {
    id: String,
    op: String,
    #[serde(default)]
    q: Option<f64>,
    #[serde(default)]
    condition: Option<V2Ast>,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
enum V2GroupBySpec {
    TimeBucket { width: String },
    Enum { signal: String },
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2AggregateSpec {
    signals: Vec<String>,
    metrics: Vec<V2MetricSpec>,
    #[serde(default)]
    group_by: Option<V2GroupBySpec>,
    #[serde(default)]
    alignment: V2Alignment,
    #[serde(default)]
    window_start_rel: Option<f64>,
    #[serde(default)]
    window_end_rel: Option<f64>,
    #[serde(default)]
    parent_segments_rel: Option<Vec<V2Segment>>,
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
enum GroupKey {
    All,
    TimeBucket(i64),
    /// `(is_null, raw_code)` so known integer codes sort ascending and `None` (`null`) sorts last.
    Enum(bool, i64),
}

pub(super) struct V2AggregateRowOut {
    pub signal: String,
    pub unit: String,
    pub group_mode: String,
    pub bucket_start: Option<f64>,
    pub bucket_end: Option<f64>,
    pub enum_signal: Option<String>,
    pub enum_raw: Option<i64>,
    pub enum_label: Option<String>,
    pub count: u64,
    pub valid_count: u64,
    pub values: Vec<(String, Option<f64>)>,
}

pub(super) fn agg_rows_to_pylist<'py>(
    py: Python<'py>,
    rows: &[V2AggregateRowOut],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for r in rows {
        let row = PyDict::new(py);
        row.set_item("signal", &r.signal)?;
        row.set_item("unit", &r.unit)?;
        let g = PyDict::new(py);
        g.set_item("mode", &r.group_mode)?;
        if r.group_mode == "time_bucket" {
            g.set_item("start", r.bucket_start)?;
            g.set_item("end", r.bucket_end)?;
        } else if r.group_mode == "enum" {
            g.set_item("signal", r.enum_signal.as_deref())?;
            g.set_item("raw", r.enum_raw)?;
            g.set_item("label", r.enum_label.as_deref())?;
        }
        row.set_item("group", g)?;
        row.set_item("count", r.count)?;
        row.set_item("valid_count", r.valid_count)?;
        let vals = PyDict::new(py);
        for (mid, mv) in &r.values {
            vals.set_item(mid, *mv)?;
        }
        row.set_item("values", vals)?;
        list.append(row)?;
    }
    Ok(list)
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct V2DetectSpec {
    signal: String,
    mode: String,
    #[serde(default)]
    op: Option<String>,
    #[serde(default)]
    threshold: Option<f64>,
    #[serde(default)]
    direction: Option<String>,
    #[serde(default)]
    slope_threshold: Option<f64>,
    #[serde(default)]
    min_duration: f64,
    #[serde(default)]
    window_start_rel: Option<f64>,
    #[serde(default)]
    window_end_rel: Option<f64>,
    #[serde(default)]
    parent_segments_rel: Option<Vec<V2Segment>>,
}

pub(super) struct V2EventOut {
    pub start: f64,
    pub end: f64,
    pub duration: f64,
    pub peak: Option<f64>,
    pub mode: String,
    pub signal: String,
    pub samples: u64,
    pub peak_time: Option<f64>,
    pub peak_unit: String,
    pub from_raw: Option<i64>,
    pub to_raw: Option<i64>,
    pub from_label: Option<String>,
    pub to_label: Option<String>,
}

pub(super) fn detect_events_to_pylist<'py>(
    py: Python<'py>,
    events: &[V2EventOut],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for ev in events {
        let d = PyDict::new(py);
        d.set_item("start", ev.start)?;
        d.set_item("end", ev.end)?;
        d.set_item("duration", ev.duration)?;
        d.set_item("peak", ev.peak)?;
        let det = PyDict::new(py);
        det.set_item("mode", &ev.mode)?;
        det.set_item("signal", &ev.signal)?;
        det.set_item("samples", ev.samples)?;
        det.set_item("peak_time", ev.peak_time)?;
        det.set_item("peak_unit", &ev.peak_unit)?;
        if ev.mode == "state_change" {
            det.set_item("from_raw", ev.from_raw)?;
            det.set_item("to_raw", ev.to_raw)?;
            det.set_item("from_label", ev.from_label.as_deref())?;
            det.set_item("to_label", ev.to_label.as_deref())?;
        }
        d.set_item("detail", det)?;
        list.append(d)?;
    }
    Ok(list)
}

#[derive(Default)]
struct GroupAccum {
    count: u64,
    valid_vals: Vec<f64>,
    min_val: Option<(f64, f64)>, // (val, rel_t)
    max_val: Option<(f64, f64)>,
    sum: f64,
    sum_sq: f64,
    trapz: f64,
    has_trapz: bool,
    dur_where: HashMap<String, (f64, bool)>, // metric_id -> (seconds, has_evaluable)
}

impl GroupAccum {
    fn push_sample(&mut self, rel_t: f64, v: f64) {
        self.count += 1;
        if !v.is_finite() {
            return;
        }
        self.valid_vals.push(v);
        self.sum += v;
        self.sum_sq += v * v;
        match self.min_val {
            None => self.min_val = Some((v, rel_t)),
            Some((mv, _)) if v < mv => self.min_val = Some((v, rel_t)),
            _ => {}
        }
        match self.max_val {
            None => self.max_val = Some((v, rel_t)),
            Some((mv, _)) if v > mv => self.max_val = Some((v, rel_t)),
            _ => {}
        }
    }

    fn add_trapz(&mut self, area: f64) {
        if area.is_finite() {
            self.trapz += area;
            self.has_trapz = true;
        }
    }

    fn add_dur(&mut self, metric_id: &str, dt: f64, is_hit: bool) {
        let entry = self
            .dur_where
            .entry(metric_id.to_string())
            .or_insert((0.0, false));
        entry.1 = true;
        if is_hit && dt > 0.0 && dt.is_finite() {
            entry.0 += dt;
        }
    }
}

fn sorted_quantile_v2(sorted: &[f64], q: f64) -> Option<f64> {
    if sorted.is_empty() {
        return None;
    }
    if sorted.len() == 1 {
        return Some(sorted[0]);
    }
    let pos = q.clamp(0.0, 1.0) * (sorted.len() - 1) as f64;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    if lo == hi {
        Some(sorted[lo])
    } else {
        Some(sorted[lo] + (pos - lo as f64) * (sorted[hi] - sorted[lo]))
    }
}

fn phys_to_raw_code(phys: f64, meta: Option<&SignalEnumMeta>) -> Option<i64> {
    if !phys.is_finite() {
        return None;
    }
    if let Some(m) = meta {
        if !m.factor.is_finite() || !m.offset.is_finite() || m.factor == 0.0 {
            return None;
        }
        let raw_f = (phys - m.offset) / m.factor;
        if !raw_f.is_finite() {
            return None;
        }
        let r = raw_f.round();
        if (raw_f - r).abs() > 1e-6 {
            return None;
        }
        Some(r as i64)
    } else {
        let r = phys.round();
        if (phys - r).abs() <= 1e-6 {
            Some(r as i64)
        } else {
            None
        }
    }
}

fn enum_label_for_raw(raw: i64, meta: Option<&SignalEnumMeta>) -> Option<String> {
    meta.and_then(|m| {
        m.enum_values
            .iter()
            .find(|(c, _)| *c == raw)
            .map(|(_, label)| label.clone())
    })
}

/// Look up the held enum raw code at `rel_t` inside a sorted `(rel_t, Option<i64>)` stream (ZOH).
fn lookup_enum_at(enum_stream: &[(f64, Option<i64>)], rel_t: f64) -> Option<i64> {
    let idx = enum_stream.partition_point(|&(t, _)| t <= rel_t + EPS);
    if idx == 0 {
        None
    } else {
        enum_stream[idx - 1].1
    }
}

fn group_key_for_time(
    rel_t: f64,
    bucket_width: Option<f64>,
    enum_stream: Option<&[(f64, Option<i64>)]>,
) -> GroupKey {
    if let Some(w) = bucket_width {
        let idx = (rel_t / w).floor() as i64;
        GroupKey::TimeBucket(idx.max(0))
    } else if let Some(es) = enum_stream {
        match lookup_enum_at(es, rel_t) {
            Some(code) => GroupKey::Enum(false, code),
            None => GroupKey::Enum(true, 0),
        }
    } else {
        GroupKey::All
    }
}

/// Split interval `[t0, t1]` along bucket or enum-state transition boundaries and invoke `cb(sub_t0, sub_t1, group_key)`.
fn for_each_grouped_subinterval<F>(
    t0: f64,
    t1: f64,
    bucket_width: Option<f64>,
    enum_stream: Option<&[(f64, Option<i64>)]>,
    mut cb: F,
) where
    F: FnMut(f64, f64, GroupKey),
{
    if t1 <= t0 + EPS {
        return;
    }
    if let Some(w) = bucket_width {
        let mut cur = t0;
        let mut b_idx = ((t0 / w).floor() as i64).max(0);
        while cur < t1 - EPS {
            let next_edge = ((b_idx + 1) as f64) * w;
            let seg_end = next_edge.min(t1);
            if seg_end > cur + EPS {
                cb(cur, seg_end, GroupKey::TimeBucket(b_idx));
            }
            cur = seg_end;
            b_idx += 1;
        }
        return;
    }
    if let Some(es) = enum_stream {
        let mut cur = t0;
        let mut cur_code = lookup_enum_at(es, cur);
        let mut pos = es.partition_point(|&(t, _)| t <= t0 + EPS);
        while cur < t1 - EPS {
            let next_edge = if pos < es.len() && es[pos].0 < t1 - EPS {
                es[pos].0
            } else {
                t1
            };
            if next_edge > cur + EPS {
                let gk = match cur_code {
                    Some(c) => GroupKey::Enum(false, c),
                    None => GroupKey::Enum(true, 0),
                };
                cb(cur, next_edge, gk);
            }
            cur = next_edge;
            if pos < es.len() && (es[pos].0 - cur).abs() <= EPS {
                cur_code = es[pos].1;
                pos += 1;
            }
        }
        return;
    }
    cb(t0, t1, GroupKey::All);
}

fn filter_segment_samples(
    raw_samples: &[(f64, f64)],
    seg: &V2Segment,
    raw_min: f64,
) -> Vec<(f64, f64)> {
    let mut out = Vec::new();
    for &(rt, v) in raw_samples {
        if !rt.is_finite() || rt < seg.start {
            continue;
        }
        if seg.end_inclusive {
            if rt > seg.end {
                continue;
            }
        } else if rt >= seg.end {
            continue;
        }
        out.push(((rt - raw_min).max(0.0), v));
    }
    out
}

impl SessionInner {
    fn signal_unit_for_key(&self, key: &str) -> String {
        {
            let state = self.lock_state();
            if let Some(comp) = state.computed.get(key) {
                return comp.unit.clone().unwrap_or_default();
            }
        }
        if let Some(&idx) = self.catalog_by_key.get(key) {
            return self.catalog[idx].unit.clone().unwrap_or_default();
        }
        String::new()
    }

    pub(super) fn v2_aggregate_impl(
        &self,
        spec_json: &str,
    ) -> Result<Vec<V2AggregateRowOut>, CoreError> {
        check_json_bounds(spec_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
        let spec: V2AggregateSpec = serde_json::from_str(spec_json)
            .map_err(|err| CoreError::bad_config(format!("非法 aggregate 请求 JSON：{err}")))?;
        if spec.signals.is_empty() || spec.signals.len() > 32 {
            return Err(CoreError::bad_config("aggregate.signals 数量必须在 1..=32 之间"));
        }
        if spec.metrics.is_empty() || spec.metrics.len() > 12 {
            return Err(CoreError::bad_config("aggregate.metrics 数量必须在 1..=12 之间"));
        }
        spec.alignment.validate()?;

        let bucket_width: Option<f64> = match &spec.group_by {
            Some(V2GroupBySpec::TimeBucket { width }) => Some(parse_duration_str(width)?),
            _ => None,
        };
        let enum_sig_key: Option<String> = match &spec.group_by {
            Some(V2GroupBySpec::Enum { signal }) => Some(signal.clone()),
            _ => None,
        };

        let mut needed_keys: BTreeSet<String> = BTreeSet::new();
        for s in &spec.signals {
            needed_keys.insert(s.clone());
        }
        if let Some(ref ek) = enum_sig_key {
            needed_keys.insert(ek.clone());
        }
        if let V2Alignment::Trigger { ref key, .. } = spec.alignment {
            needed_keys.insert(key.clone());
        }
        for m in &spec.metrics {
            match m.op.as_str() {
                "min" | "max" | "mean" | "std" | "trapz" | "argmin" | "argmax" => {}
                "quantile" => {
                    let q = m.q.ok_or_else(|| CoreError::bad_config("quantile 缺少参数 q"))?;
                    if !q.is_finite() || !(0.0..=1.0).contains(&q) {
                        return Err(CoreError::bad_config("quantile q 必须在 [0, 1] 内"));
                    }
                }
                "duration_where" => {
                    let cond = m
                        .condition
                        .as_ref()
                        .ok_or_else(|| CoreError::bad_config("duration_where 缺少 condition"))?;
                    validate_v2_ast(cond)?;
                    for k in collect_v2_ast_vars(cond) {
                        needed_keys.insert(k);
                    }
                }
                other => {
                    return Err(CoreError::bad_config(format!("不支持的聚合算子：{other:?}")));
                }
            }
        }

        let keys_vec: Vec<String> = needed_keys.into_iter().collect();
        let (raw_streams, metas, raw_min, raw_max, _) = self.load_v2_streams_and_metas(&keys_vec)?;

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

        let enum_meta = enum_sig_key.as_deref().and_then(|k| metas.get(k));

        // Pre-compute duration_where metrics once per segment (independent of target signal if condition doesn't depend on it)
        let dur_metrics: Vec<&V2MetricSpec> = spec
            .metrics
            .iter()
            .filter(|m| m.op == "duration_where")
            .collect();

        let mut rows_out: Vec<V2AggregateRowOut> = Vec::new();

        for sig_key in &spec.signals {
            let sig_unit = self.signal_unit_for_key(sig_key);
            let raw_sig = raw_streams.get(sig_key).map(Vec::as_slice).unwrap_or(&[]);
            let mut groups: BTreeMap<GroupKey, GroupAccum> = BTreeMap::new();

            for seg in &eff_segments {
                let enum_seg_stream: Option<Vec<(f64, Option<i64>)>> = enum_sig_key.as_deref().map(|ek| {
                    let raw_e = raw_streams.get(ek).map(Vec::as_slice).unwrap_or(&[]);
                    filter_segment_samples(raw_e, seg, raw_min)
                        .into_iter()
                        .map(|(rt, v)| (rt, phys_to_raw_code(v, enum_meta)))
                        .collect()
                });
                let enum_ref = enum_seg_stream.as_deref();

                let samples = filter_segment_samples(raw_sig, seg, raw_min);
                let mut prev_valid: Option<(f64, f64)> = None;
                for &(rel_t, v) in &samples {
                    let gk = group_key_for_time(rel_t, bucket_width, enum_ref);
                    groups.entry(gk).or_default().push_sample(rel_t, v);
                    if v.is_finite() {
                        if let Some((pt, pv)) = prev_valid {
                            if rel_t > pt + EPS {
                                let span = rel_t - pt;
                                for_each_grouped_subinterval(pt, rel_t, bucket_width, enum_ref, |sa, sb, sub_gk| {
                                    let va = pv + (v - pv) * ((sa - pt) / span);
                                    let vb = pv + (v - pv) * ((sb - pt) / span);
                                    let area = 0.5 * (va + vb) * (sb - sa);
                                    groups.entry(sub_gk).or_default().add_trapz(area);
                                });
                            }
                        }
                        prev_valid = Some((rel_t, v));
                    } else {
                        prev_valid = None;
                    }
                }

                // Compute duration_where metrics on aligned grid for this segment
                for dm in &dur_metrics {
                    let cond = dm.condition.as_ref().unwrap();
                    let mut cond_keys: BTreeSet<String> = collect_v2_ast_vars(cond).into_iter().collect();
                    if let V2Alignment::Trigger { ref key, .. } = spec.alignment {
                        cond_keys.insert(key.clone());
                    }
                    if cond_keys.is_empty() {
                        cond_keys.insert(sig_key.clone());
                    }
                    let ck_vec: Vec<String> = cond_keys.into_iter().collect();
                    let (times, vars) = align_segment_v2(
                        &ck_vec,
                        &raw_streams,
                        &spec.alignment,
                        seg.start,
                        seg.end,
                        seg.end_inclusive,
                    )?;
                    if times.is_empty() {
                        continue;
                    }
                    let mask = eval_v2_ast_on_grid(cond, &times, &vars, &metas)?.as_bool()?;
                    let max_gap = spec.alignment.max_gap_s();
                    for i in 0..times.len() {
                        let Some(val_bool) = mask[i] else {
                            continue;
                        };
                        let rel_t0 = (times[i] - raw_min).max(0.0);
                        if i + 1 < times.len() {
                            let rel_t1 = (times[i + 1] - raw_min).max(rel_t0);
                            let dt = rel_t1 - rel_t0;
                            let gap_ok = max_gap.map(|g| dt <= g).unwrap_or(true);
                            if gap_ok && dt > EPS {
                                for_each_grouped_subinterval(rel_t0, rel_t1, bucket_width, enum_ref, |sa, sb, sub_gk| {
                                    groups.entry(sub_gk).or_default().add_dur(&dm.id, sb - sa, val_bool);
                                });
                            } else {
                                let gk = group_key_for_time(rel_t0, bucket_width, enum_ref);
                                groups.entry(gk).or_default().add_dur(&dm.id, 0.0, false);
                            }
                        } else {
                            let gk = group_key_for_time(rel_t0, bucket_width, enum_ref);
                            groups.entry(gk).or_default().add_dur(&dm.id, 0.0, false);
                        }
                    }
                }
            }

            // Ensure default mode="all" still emits a 0-count row if input was empty.
            if groups.is_empty() && spec.group_by.is_none() {
                groups.insert(GroupKey::All, GroupAccum::default());
            }

            for (gk, mut acc) in groups {
                let valid_count = acc.valid_vals.len() as u64;
                let has_sorted = spec.metrics.iter().any(|m| m.op == "quantile");
                if has_sorted {
                    acc.valid_vals.sort_by(|a, b| a.total_cmp(b));
                }
                let mean = if valid_count > 0 {
                    Some(acc.sum / valid_count as f64)
                } else {
                    None
                };
                let std_val = if let Some(m) = mean {
                    let var = (acc.sum_sq / valid_count as f64 - m * m).max(0.0);
                    Some(var.sqrt())
                } else {
                    None
                };

                let mut vals_out: Vec<(String, Option<f64>)> = Vec::with_capacity(spec.metrics.len());
                for m in &spec.metrics {
                    let v = match m.op.as_str() {
                        "min" => acc.min_val.map(|(v, _)| v),
                        "max" => acc.max_val.map(|(v, _)| v),
                        "argmin" => acc.min_val.map(|(_, t)| t),
                        "argmax" => acc.max_val.map(|(_, t)| t),
                        "mean" => mean,
                        "std" => std_val,
                        "quantile" => sorted_quantile_v2(&acc.valid_vals, m.q.unwrap_or(0.5)),
                        "trapz" => if acc.has_trapz { Some(acc.trapz) } else if valid_count > 0 { Some(0.0) } else { None },
                        "duration_where" => acc.dur_where.get(&m.id).and_then(|&(s, ok)| if ok { Some(s) } else { None }),
                        _ => None,
                    };
                    vals_out.push((m.id.clone(), v.filter(|x| x.is_finite())));
                }

                let (group_mode, bucket_start, bucket_end, enum_raw, enum_label) = match gk {
                    GroupKey::All => ("all".to_string(), None, None, None, None),
                    GroupKey::TimeBucket(idx) => {
                        let w = bucket_width.unwrap();
                        (
                            "time_bucket".to_string(),
                            Some(idx as f64 * w),
                            Some((idx + 1) as f64 * w),
                            None,
                            None,
                        )
                    }
                    GroupKey::Enum(is_null, raw) => {
                        if is_null {
                            ("enum".to_string(), None, None, None, None)
                        } else {
                            (
                                "enum".to_string(),
                                None,
                                None,
                                Some(raw),
                                enum_label_for_raw(raw, enum_meta),
                            )
                        }
                    }
                };

                rows_out.push(V2AggregateRowOut {
                    signal: sig_key.clone(),
                    unit: sig_unit.clone(),
                    group_mode,
                    bucket_start,
                    bucket_end,
                    enum_signal: enum_sig_key.clone(),
                    enum_raw,
                    enum_label,
                    count: acc.count,
                    valid_count,
                    values: vals_out,
                });
            }
        }

        Ok(rows_out)
    }

    pub(super) fn v2_detect_impl(&self, spec_json: &str) -> Result<Vec<V2EventOut>, CoreError> {
        check_json_bounds(spec_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
        let spec: V2DetectSpec = serde_json::from_str(spec_json)
            .map_err(|err| CoreError::bad_config(format!("非法 detect 请求 JSON：{err}")))?;
        if !spec.min_duration.is_finite() || spec.min_duration < 0.0 {
            return Err(CoreError::bad_config("min_duration 必须为非负有限数"));
        }

        let keys = vec![spec.signal.clone()];
        let (raw_streams, metas, raw_min, raw_max, _) = self.load_v2_streams_and_metas(&keys)?;
        let raw_samples = raw_streams.get(&spec.signal).map(Vec::as_slice).unwrap_or(&[]);
        let sig_unit = self.signal_unit_for_key(&spec.signal);
        let enum_meta = metas.get(&spec.signal);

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

        let mut events: Vec<V2EventOut> = Vec::new();

        match spec.mode.as_str() {
            "threshold" => {
                let op = spec
                    .op
                    .as_deref()
                    .ok_or_else(|| CoreError::bad_config("threshold 模式需要 op"))?;
                let thr = spec
                    .threshold
                    .ok_or_else(|| CoreError::bad_config("threshold 模式需要 threshold"))?;
                if !thr.is_finite() {
                    return Err(CoreError::bad_config("threshold 必须为有限数"));
                }
                let pred: fn(f64, f64) -> bool = match op {
                    "gt" => |v, t| v > t,
                    "ge" => |v, t| v >= t,
                    "lt" => |v, t| v < t,
                    "le" => |v, t| v <= t,
                    "eq" => |v, t| v == t,
                    "ne" => |v, t| v != t,
                    _ => return Err(CoreError::bad_config(format!("非法 threshold op：{op:?}"))),
                };

                for seg in &eff_segments {
                    let samples = filter_segment_samples(raw_samples, seg, raw_min);
                    // Active run: (start, end, peak, peak_time, count)
                    let mut active: Option<(f64, f64, f64, f64, u64)> = None;
                    let mut flush = |run: (f64, f64, f64, f64, u64)| {
                        let dur = (run.1 - run.0).max(0.0);
                        if dur + EPS >= spec.min_duration {
                            events.push(V2EventOut {
                                start: run.0,
                                end: run.1,
                                duration: dur,
                                peak: Some(run.2),
                                mode: "threshold".into(),
                                signal: spec.signal.clone(),
                                samples: run.4,
                                peak_time: Some(run.3),
                                peak_unit: sig_unit.clone(),
                                from_raw: None,
                                to_raw: None,
                                from_label: None,
                                to_label: None,
                            });
                        }
                    };
                    for &(t, v) in &samples {
                        if !v.is_finite() {
                            if let Some(run) = active.take() {
                                flush(run);
                            }
                            continue;
                        }
                        if pred(v, thr) {
                            match &mut active {
                                Some(run) => {
                                    run.1 = t;
                                    run.4 += 1;
                                    let better = match op {
                                        "lt" | "le" => v < run.2,
                                        "gt" | "ge" => v > run.2,
                                        _ => (v - thr).abs() > (run.2 - thr).abs(),
                                    };
                                    if better {
                                        run.2 = v;
                                        run.3 = t;
                                    }
                                }
                                None => active = Some((t, t, v, t, 1)),
                            }
                        } else if let Some(run) = active.take() {
                            flush(run);
                        }
                    }
                    if let Some(run) = active.take() {
                        flush(run);
                    }
                }
            }
            "state_change" => {
                for seg in &eff_segments {
                    let samples = filter_segment_samples(raw_samples, seg, raw_min);
                    // Extract valid discrete runs: (raw_code, first_t, last_t, first_phys)
                    let mut runs: Vec<(i64, f64, f64, f64)> = Vec::new();
                    for &(t, v) in &samples {
                        let Some(raw_code) = phys_to_raw_code(v, enum_meta) else {
                            continue;
                        };
                        if let Some(last) = runs.last_mut() {
                            if last.0 == raw_code {
                                last.2 = t;
                                continue;
                            }
                        }
                        runs.push((raw_code, t, t, v));
                    }
                    for i in 1..runs.len() {
                        let (from_raw, _, _, _) = runs[i - 1];
                        let (to_raw, t_start, t_last, phys_val) = runs[i];
                        // State persistence duration until next state change (or last sample of state)
                        let next_change_t = if i + 1 < runs.len() {
                            runs[i + 1].1
                        } else {
                            t_last
                        };
                        let persist_dur = (next_change_t - t_start).max(0.0);
                        if persist_dur + EPS < spec.min_duration {
                            continue;
                        }
                        events.push(V2EventOut {
                            start: t_start,
                            end: t_start,
                            duration: 0.0,
                            peak: if phys_val.is_finite() { Some(phys_val) } else { None },
                            mode: "state_change".into(),
                            signal: spec.signal.clone(),
                            samples: 1,
                            peak_time: Some(t_start),
                            peak_unit: sig_unit.clone(),
                            from_raw: Some(from_raw),
                            to_raw: Some(to_raw),
                            from_label: enum_label_for_raw(from_raw, enum_meta),
                            to_label: enum_label_for_raw(to_raw, enum_meta),
                        });
                    }
                }
            }
            "edge" => {
                let dir = spec
                    .direction
                    .as_deref()
                    .ok_or_else(|| CoreError::bad_config("edge 模式需要 direction"))?;
                let sthr = spec
                    .slope_threshold
                    .ok_or_else(|| CoreError::bad_config("edge 模式需要 slope_threshold"))?;
                if !sthr.is_finite() || sthr <= 0.0 {
                    return Err(CoreError::bad_config("slope_threshold 必须为正有限数"));
                }
                if !matches!(dir, "rise" | "fall" | "either") {
                    return Err(CoreError::bad_config(format!("非法 edge direction：{dir:?}")));
                }
                let peak_unit = if sig_unit.is_empty() {
                    "1/s".to_string()
                } else {
                    format!("{sig_unit}/s")
                };

                for seg in &eff_segments {
                    let samples = filter_segment_samples(raw_samples, seg, raw_min);
                    // Active run: (start_t, end_t, peak_slope, peak_time, samples_count)
                    let mut active: Option<(f64, f64, f64, f64, u64)> = None;
                    let mut flush = |run: (f64, f64, f64, f64, u64)| {
                        let dur = (run.1 - run.0).max(0.0);
                        if dur + EPS >= spec.min_duration {
                            events.push(V2EventOut {
                                start: run.0,
                                end: run.1,
                                duration: dur,
                                peak: Some(run.2),
                                mode: "edge".into(),
                                signal: spec.signal.clone(),
                                samples: run.4,
                                peak_time: Some(run.3),
                                peak_unit: peak_unit.clone(),
                                from_raw: None,
                                to_raw: None,
                                from_label: None,
                                to_label: None,
                            });
                        }
                    };

                    for i in 1..samples.len() {
                        let (t0, v0) = samples[i - 1];
                        let (t1, v1) = samples[i];
                        let dt = t1 - t0;
                        if !v0.is_finite() || !v1.is_finite() || dt <= 0.0 || !dt.is_finite() {
                            if let Some(run) = active.take() {
                                flush(run);
                            }
                            continue;
                        }
                        let slope = (v1 - v0) / dt;
                        let matched = match dir {
                            "rise" => slope >= sthr,
                            "fall" => slope <= -sthr,
                            "either" => slope.abs() >= sthr,
                            _ => false,
                        };
                        if matched {
                            match &mut active {
                                Some(run) => {
                                    run.1 = t1;
                                    run.4 += 1;
                                    if slope.abs() > run.2.abs() {
                                        run.2 = slope;
                                        run.3 = t1;
                                    }
                                }
                                None => active = Some((t0, t1, slope, t1, 2)),
                            }
                        } else if let Some(run) = active.take() {
                            flush(run);
                        }
                    }
                    if let Some(run) = active.take() {
                        flush(run);
                    }
                }
            }
            other => {
                return Err(CoreError::bad_config(format!("不支持的 detect 模式：{other:?}")));
            }
        }

        events.sort_by(|a, b| a.start.total_cmp(&b.start).then_with(|| a.end.total_cmp(&b.end)));
        Ok(events)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grouped_subinterval_splits_time_bucket_linearly() {
        let mut parts: Vec<(f64, f64, GroupKey)> = Vec::new();
        for_each_grouped_subinterval(5.0, 25.0, Some(10.0), None, |a, b, gk| {
            parts.push((a, b, gk));
        });
        assert_eq!(parts.len(), 3);
        assert_eq!(parts[0], (5.0, 10.0, GroupKey::TimeBucket(0)));
        assert_eq!(parts[1], (10.0, 20.0, GroupKey::TimeBucket(1)));
        assert_eq!(parts[2], (20.0, 25.0, GroupKey::TimeBucket(2)));
    }
}
