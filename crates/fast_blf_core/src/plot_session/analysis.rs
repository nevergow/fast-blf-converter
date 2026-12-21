//! Native Rust window scalar statistics for headless AI analysis (`PlotSession.window_stats`).

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::computed_query::read_computed_window_samples;
use super::outlier::filter_time_value_stream;
use super::time_axis::{from_raw_seconds, to_raw_seconds};
use super::xy::read_signal_window_samples;
use super::SessionInner;
use crate::error::CoreError;
use crate::exporter::TimeFormat;

pub(super) struct WindowStatRow {
    pub key: String,
    pub count: u64,
    pub min: Option<f64>,
    pub t_min_val: Option<f64>,
    pub max: Option<f64>,
    pub t_max_val: Option<f64>,
    pub mean: Option<f64>,
    pub p95: Option<f64>,
    pub first: Option<f64>,
    pub t_first: Option<f64>,
    pub last: Option<f64>,
    pub t_last: Option<f64>,
    pub delta_y: Option<f64>,
    pub integral: Option<f64>,
    pub duration_s: Option<f64>,
}

impl WindowStatRow {
    pub(super) fn empty(key: String) -> Self {
        Self {
            key,
            count: 0,
            min: None,
            t_min_val: None,
            max: None,
            t_max_val: None,
            mean: None,
            p95: None,
            first: None,
            t_first: None,
            last: None,
            t_last: None,
            delta_y: None,
            integral: None,
            duration_s: None,
        }
    }

    pub(super) fn to_pydict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("key", &self.key)?;
        d.set_item("count", self.count)?;
        d.set_item("min", self.min)?;
        d.set_item("t_min_val", self.t_min_val)?;
        d.set_item("max", self.max)?;
        d.set_item("t_max_val", self.t_max_val)?;
        d.set_item("mean", self.mean)?;
        d.set_item("p95", self.p95)?;
        d.set_item("first", self.first)?;
        d.set_item("t_first", self.t_first)?;
        d.set_item("last", self.last)?;
        d.set_item("t_last", self.t_last)?;
        d.set_item("delta_y", self.delta_y)?;
        d.set_item("integral", self.integral)?;
        d.set_item("duration_s", self.duration_s)?;
        Ok(d)
    }
}

/// Linear-interpolated quantile on a sorted non-empty slice of finite values (matches NumPy/Polars).
fn sorted_quantile(sorted: &[f64], q: f64) -> Option<f64> {
    if sorted.is_empty() {
        return None;
    }
    if sorted.len() == 1 {
        return Some(sorted[0]);
    }
    let q_clamped = q.clamp(0.0, 1.0);
    let pos = q_clamped * (sorted.len() - 1) as f64;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    if lo == hi {
        Some(sorted[lo])
    } else {
        let frac = pos - lo as f64;
        Some(sorted[lo] + frac * (sorted[hi] - sorted[lo]))
    }
}

pub(super) fn compute_window_stats_for_samples(
    key: String,
    samples: &[(f64, f64)],
    raw_min: f64,
    format: TimeFormat,
) -> WindowStatRow {
    let mut vals: Vec<f64> = Vec::with_capacity(samples.len());
    let mut min_v = f64::INFINITY;
    let mut min_t = 0.0f64;
    let mut max_v = f64::NEG_INFINITY;
    let mut max_t = 0.0f64;
    let mut sum = 0.0f64;
    let mut first: Option<(f64, f64)> = None;
    let mut last: Option<(f64, f64)> = None;
    let mut prev: Option<(f64, f64)> = None;
    let mut integral = 0.0f64;

    for &(rt, v) in samples {
        if !rt.is_finite() || !v.is_finite() {
            continue;
        }
        vals.push(v);
        sum += v;
        if v < min_v {
            min_v = v;
            min_t = rt;
        }
        if v > max_v {
            max_v = v;
            max_t = rt;
        }
        if first.is_none() {
            first = Some((rt, v));
        }
        if let Some((pt, pv)) = prev {
            let dt = rt - pt;
            if dt > 0.0 && dt.is_finite() {
                integral += 0.5 * (pv + v) * dt;
            }
        }
        prev = Some((rt, v));
        last = Some((rt, v));
    }

    if vals.is_empty() {
        return WindowStatRow::empty(key);
    }

    let count = vals.len() as u64;
    let mean = sum / vals.len() as f64;
    vals.sort_by(|a, b| a.total_cmp(b));
    let p95 = sorted_quantile(&vals, 0.95);
    let (ft, fv) = first.unwrap();
    let (lt, lv) = last.unwrap();

    WindowStatRow {
        key,
        count,
        min: Some(min_v),
        t_min_val: Some(from_raw_seconds(min_t, raw_min, format)),
        max: Some(max_v),
        t_max_val: Some(from_raw_seconds(max_t, raw_min, format)),
        mean: Some(mean),
        p95,
        first: Some(fv),
        t_first: Some(from_raw_seconds(ft, raw_min, format)),
        last: Some(lv),
        t_last: Some(from_raw_seconds(lt, raw_min, format)),
        delta_y: Some(lv - fv),
        integral: Some(integral),
        duration_s: Some((lt - ft).max(0.0)),
    }
}

impl SessionInner {
    pub(super) fn load_window_samples_raw(
        &self,
        key: &str,
        t0: Option<f64>,
        t1: Option<f64>,
    ) -> Result<(Vec<(f64, f64)>, f64, TimeFormat), CoreError> {
        let (closed, dir, format, meta, time_indices, signal_filters, computed_map) = {
            let state = self.lock_state();
            (
                state.closed,
                state.dir.clone(),
                state.time_format,
                std::sync::Arc::clone(&state.meta),
                state.time_indices.clone(),
                state.signal_filters.clone(),
                state.computed.clone(),
            )
        };
        let raw_min = if meta.t_min.is_finite() { meta.t_min } else { 0.0 };
        if closed {
            return Ok((Vec::new(), raw_min, format));
        }

        let raw_t0 = match t0 {
            Some(v) if v.is_finite() => to_raw_seconds(v, raw_min, format),
            _ => f64::NEG_INFINITY,
        };
        let raw_t1 = match t1 {
            Some(v) if v.is_finite() => to_raw_seconds(v, raw_min, format),
            _ => f64::INFINITY,
        };
        let (lo, hi) = if raw_t0 <= raw_t1 { (raw_t0, raw_t1) } else { (raw_t1, raw_t0) };

        let mut samples = if let Some(comp) = computed_map.get(key) {
            read_computed_window_samples(comp, lo, hi, false, false)
        } else {
            let Some(&idx) = self.catalog_by_key.get(key) else {
                return Err(CoreError::bad_config(format!("未知信号 key：{key}")));
            };
            let cat = &self.catalog[idx];
            let Some(seg_meta) = meta.segment_for_signal(cat.channel, cat.frame_id, &cat.signal.name)
            else {
                return Ok((Vec::new(), raw_min, format));
            };
            if seg_meta.frames == 0 {
                return Ok((Vec::new(), raw_min, format));
            }
            let coarse = time_indices.get(&(cat.channel, cat.frame_id)).map(|a| a.as_ref());
            read_signal_window_samples(&dir, seg_meta, &cat.signal, lo, hi, false, false, coarse)?
        };
        filter_time_value_stream(&mut samples, signal_filters.get(key));
        // Enforce strict closed window [lo, hi]
        samples.retain(|&(rt, _)| rt >= lo && rt <= hi);
        Ok((samples, raw_min, format))
    }

    pub(super) fn window_stats_impl(
        &self,
        keys: &[String],
        t0: Option<f64>,
        t1: Option<f64>,
    ) -> Result<Vec<WindowStatRow>, CoreError> {
        let mut out = Vec::with_capacity(keys.len());
        for key in keys {
            let (samples, raw_min, format) = self.load_window_samples_raw(key, t0, t1)?;
            out.push(compute_window_stats_for_samples(key.clone(), &samples, raw_min, format));
        }
        Ok(out)
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn find_events_impl(
        &self,
        key: &str,
        op: &str,
        threshold: Option<f64>,
        min_duration_s: f64,
        t0: Option<f64>,
        t1: Option<f64>,
        max_events: usize,
    ) -> Result<EventSearchOutput, CoreError> {
        let (samples, raw_min, format) = self.load_window_samples_raw(key, t0, t1)?;
        let cap = max_events.clamp(1, 200);
        if op == "change" {
            Ok(find_state_change_events(&samples, raw_min, format, cap))
        } else {
            let thr = threshold.ok_or_else(|| {
                CoreError::bad_config(format!("操作符 {op:?} 需要提供 threshold 数值"))
            })?;
            if !thr.is_finite() {
                return Err(CoreError::bad_config("threshold 必须为有限数值".to_string()));
            }
            find_threshold_events(&samples, op, thr, min_duration_s.max(0.0), raw_min, format, cap)
        }
    }
}

pub(super) struct EventItem {
    pub start: f64,
    pub end: f64,
    pub duration: f64,
    pub peak: f64,
    pub peak_time: f64,
    pub samples: u64,
    pub from_value: Option<f64>,
    pub to_value: Option<f64>,
}

pub(super) struct EventSearchOutput {
    pub events: Vec<EventItem>,
    pub total_matched: u64,
    pub truncated: bool,
}

impl EventSearchOutput {
    pub(super) fn to_pydict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let list = PyList::empty(py);
        for ev in &self.events {
            let d = PyDict::new(py);
            d.set_item("start", ev.start)?;
            d.set_item("end", ev.end)?;
            d.set_item("duration", ev.duration)?;
            d.set_item("peak", ev.peak)?;
            d.set_item("peak_time", ev.peak_time)?;
            d.set_item("samples", ev.samples)?;
            if let Some(fv) = ev.from_value {
                d.set_item("from_value", fv)?;
            }
            if let Some(tv) = ev.to_value {
                d.set_item("to_value", tv)?;
            }
            list.append(d)?;
        }
        let out = PyDict::new(py);
        out.set_item("events", list)?;
        out.set_item("total_matched", self.total_matched)?;
        out.set_item("truncated", self.truncated)?;
        Ok(out)
    }
}

pub(super) fn find_threshold_events(
    samples: &[(f64, f64)],
    op: &str,
    threshold: f64,
    min_duration_s: f64,
    raw_min: f64,
    format: TimeFormat,
    max_events: usize,
) -> Result<EventSearchOutput, CoreError> {
    let pred: fn(f64, f64) -> bool = match op {
        ">" | "gt" => |v, t| v > t,
        ">=" | "ge" => |v, t| v >= t,
        "<" | "lt" => |v, t| v < t,
        "<=" | "le" => |v, t| v <= t,
        "==" | "eq" => |v, t| (v - t).abs() <= 1e-9,
        "!=" | "ne" => |v, t| (v - t).abs() > 1e-9,
        _ => return Err(CoreError::bad_config(format!("不支持的比较操作符：{op}"))),
    };
    let track_min = matches!(op, "<" | "lt" | "<=" | "le");

    let mut events: Vec<EventItem> = Vec::new();
    let mut total_matched: u64 = 0;

    // Active run: (start_raw, end_raw, peak, peak_raw, count)
    let mut active: Option<(f64, f64, f64, f64, u64)> = None;

    let mut flush = |run: (f64, f64, f64, f64, u64)| {
        let dur = (run.1 - run.0).max(0.0);
        if dur + 1e-9 >= min_duration_s {
            total_matched += 1;
            if events.len() < max_events {
                events.push(EventItem {
                    start: from_raw_seconds(run.0, raw_min, format),
                    end: from_raw_seconds(run.1, raw_min, format),
                    duration: dur,
                    peak: run.2,
                    peak_time: from_raw_seconds(run.3, raw_min, format),
                    samples: run.4,
                    from_value: None,
                    to_value: None,
                });
            }
        }
    };

    for &(rt, v) in samples {
        if !rt.is_finite() || !v.is_finite() {
            continue;
        }
        if pred(v, threshold) {
            match &mut active {
                Some(run) => {
                    run.1 = rt;
                    run.4 += 1;
                    let is_new_peak = if track_min { v < run.2 } else { v > run.2 };
                    if is_new_peak {
                        run.2 = v;
                        run.3 = rt;
                    }
                }
                None => {
                    active = Some((rt, rt, v, rt, 1));
                }
            }
        } else if let Some(run) = active.take() {
            flush(run);
        }
    }
    if let Some(run) = active.take() {
        flush(run);
    }

    Ok(EventSearchOutput {
        truncated: total_matched > events.len() as u64,
        events,
        total_matched,
    })
}

pub(super) fn find_state_change_events(
    samples: &[(f64, f64)],
    raw_min: f64,
    format: TimeFormat,
    max_events: usize,
) -> EventSearchOutput {
    let mut events: Vec<EventItem> = Vec::new();
    let mut total_matched: u64 = 0;
    let mut prev: Option<f64> = None;

    for &(rt, v) in samples {
        if !rt.is_finite() || !v.is_finite() {
            continue;
        }
        if let Some(pv) = prev {
            if (v - pv).abs() > 1e-9 {
                total_matched += 1;
                if events.len() < max_events {
                    let t_disp = from_raw_seconds(rt, raw_min, format);
                    events.push(EventItem {
                        start: t_disp,
                        end: t_disp,
                        duration: 0.0,
                        peak: v,
                        peak_time: t_disp,
                        samples: 1,
                        from_value: Some(pv),
                        to_value: Some(v),
                    });
                }
            }
        }
        prev = Some(v);
    }
    EventSearchOutput {
        truncated: total_matched > events.len() as u64,
        events,
        total_matched,
    }
}

pub(super) fn rows_to_pylist<'py>(
    py: Python<'py>,
    rows: &[WindowStatRow],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for row in rows {
        list.append(row.to_pydict(py)?)?;
    }
    Ok(list)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn window_stats_computes_exact_scalars_p95_peak_times_and_integral() {
        let samples = vec![
            (10.0, 0.0),
            (11.0, 10.0),
            (12.0, 20.0),
            (13.0, 40.0),
            (14.0, 100.0),
            (15.0, f64::NAN),
        ];
        let row = compute_window_stats_for_samples(
            "ch1/M/Sig".to_string(),
            &samples,
            10.0,
            TimeFormat::RelativeS,
        );
        assert_eq!(row.count, 5);
        assert_eq!(row.min, Some(0.0));
        assert_eq!(row.t_min_val, Some(0.0));
        assert_eq!(row.max, Some(100.0));
        assert_eq!(row.t_max_val, Some(4.0));
        assert!((row.mean.unwrap() - 34.0).abs() < 1e-9);
        // Sorted: [0, 10, 20, 40, 100], p95 pos = 0.95 * 4 = 3.8 -> 40 + 0.8 * 60 = 88.0
        assert!((row.p95.unwrap() - 88.0).abs() < 1e-9);
        assert_eq!(row.first, Some(0.0));
        assert_eq!(row.last, Some(100.0));
        assert_eq!(row.delta_y, Some(100.0));
        assert_eq!(row.duration_s, Some(4.0));
        // Trapezoids: 5 + 15 + 30 + 70 = 120.0
        assert!((row.integral.unwrap() - 120.0).abs() < 1e-9);
    }

    #[test]
    fn window_stats_handles_empty_window() {
        let row = compute_window_stats_for_samples(
            "ch1/M/Empty".to_string(),
            &[(1.0, f64::NAN)],
            0.0,
            TimeFormat::RelativeS,
        );
        assert_eq!(row.count, 0);
        assert!(row.min.is_none());
        assert!(row.p95.is_none());
        assert!(row.integral.is_none());
    }

    #[test]
    fn find_threshold_and_state_change_events_enforce_duration_and_cap() {
        let samples = vec![
            (0.0, 40.0),
            (1.0, 46.0),
            (2.0, 50.0),
            (3.0, 42.0), // run 1: [1..2], dur=1.0, peak=50
            (5.0, 48.0),
            (10.0, 55.0),
            (16.0, 47.0), // run 2: [5..16], dur=11.0, peak=55
            (17.0, 30.0),
        ];
        let res = find_threshold_events(&samples, ">", 45.0, 10.0, 0.0, TimeFormat::RelativeS, 50)
            .expect("threshold search");
        assert_eq!(res.total_matched, 1);
        assert!(!res.truncated);
        assert_eq!(res.events[0].start, 5.0);
        assert_eq!(res.events[0].end, 16.0);
        assert_eq!(res.events[0].duration, 11.0);
        assert_eq!(res.events[0].peak, 55.0);
        assert_eq!(res.events[0].peak_time, 10.0);

        let changes = find_state_change_events(
            &[(0.0, 0.0), (1.0, 0.0), (2.0, 1.0), (3.0, 2.0), (4.0, 0.0)],
            0.0,
            TimeFormat::RelativeS,
            2,
        );
        assert_eq!(changes.total_matched, 3);
        assert!(changes.truncated);
        assert_eq!(changes.events.len(), 2);
        assert_eq!(changes.events[0].from_value, Some(0.0));
        assert_eq!(changes.events[0].to_value, Some(1.0));
    }
}
