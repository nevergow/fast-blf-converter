//! 计算信号（ComputedSignal）的原始样本读取、金字塔构建与窗口查询（纯函数与值结构）。

use std::fs::File;
use std::path::Path;
use std::sync::Arc;

use super::outlier::{filter_time_value_stream, OutlierFilter};
use super::time_axis::from_raw_seconds;
use super::xy::XY_MAX_SCAN_FRAMES;
use super::{
    f32_max_cover, f32_min_cover, reduce_level, BucketAgg, LevelBuilder, SignalPyramid,
    SignalStats,
};
use crate::decoder::SignalPlan;
use crate::error::CoreError;
use crate::exporter::TimeFormat;
use crate::frame_cache::{self, CachedMessageMeta};

pub(super) struct ComputedSignalData {
    pub(super) key: String,
    pub(super) name: String,
    pub(super) unit: Option<String>,
    pub(super) expr_text: String,
    pub(super) times: Vec<f64>,
    pub(super) values: Vec<f64>,
    pub(super) stats: SignalStats,
    pub(super) pyramid: SignalPyramid,
}


pub(super) fn read_all_signal_samples_single(
    dir: &Path,
    meta: &CachedMessageMeta,
    signal: &SignalPlan,
) -> Result<Vec<(f64, f64)>, CoreError> {
    if meta.frames == 0 {
        return Ok(Vec::new());
    }
    let path = meta.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", meta.file))
    })?;
    let mut out = Vec::with_capacity((meta.frames as usize).min(1_000_000));
    let mut pos = 0u64;
    while pos < meta.frames {
        let take = ((meta.frames - pos) as usize).min(16_384);
        let recs = frame_cache::read_records_range_file(&file, meta, pos, take, &path)?;
        for rec in &recs {
            if !rec.timestamp.is_finite() {
                continue;
            }
            if let Some(val) = frame_cache::decode_cached_record(meta, signal, rec) {
                if val.is_finite() {
                    out.push((rec.timestamp, val));
                }
            }
        }
        pos += take as u64;
    }
    Ok(out)
}

pub(super) fn read_all_signal_samples_multi(
    dir: &Path,
    meta: &CachedMessageMeta,
    signals: &[Arc<SignalPlan>],
) -> Result<Vec<Vec<(f64, f64)>>, CoreError> {
    if meta.frames == 0 || signals.is_empty() {
        return Ok(vec![Vec::new(); signals.len()]);
    }
    let path = meta.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", meta.file))
    })?;
    let cap = (meta.frames as usize).min(1_000_000);
    let mut streams: Vec<Vec<(f64, f64)>> = (0..signals.len())
        .map(|_| Vec::with_capacity(cap))
        .collect();
    let mut pos = 0u64;
    while pos < meta.frames {
        let take = ((meta.frames - pos) as usize).min(16_384);
        let recs = frame_cache::read_records_range_file(&file, meta, pos, take, &path)?;
        for rec in &recs {
            if !rec.timestamp.is_finite() {
                continue;
            }
            for (slot, sig) in signals.iter().enumerate() {
                if let Some(val) = frame_cache::decode_cached_record(meta, sig, rec) {
                    if val.is_finite() {
                        streams[slot].push((rec.timestamp, val));
                    }
                }
            }
        }
        pos += take as u64;
    }
    Ok(streams)
}

pub(super) fn compute_slice_stats(values: &[f64]) -> SignalStats {
    let mut count = 0u64;
    let mut vmin = f64::INFINITY;
    let mut vmax = f64::NEG_INFINITY;
    let mut sum = 0.0f64;
    let mut first = f64::NAN;
    let mut last = f64::NAN;
    for &v in values {
        if !v.is_finite() {
            continue;
        }
        if count == 0 {
            first = v;
        }
        last = v;
        if v < vmin {
            vmin = v;
        }
        if v > vmax {
            vmax = v;
        }
        sum += v;
        count += 1;
    }
    if count == 0 {
        return SignalStats::default();
    }
    SignalStats {
        count,
        vmin,
        vmax,
        mean: sum / count as f64,
        first,
        last,
        filtered_count: 0,
    }
}

pub(super) fn build_computed_pyramid_and_stats(values: &[f64]) -> (SignalPyramid, SignalStats) {
    let stats = compute_slice_stats(values);
    let frames = values.len() as u64;
    if frames == 0 {
        return (SignalPyramid { levels: Vec::new() }, stats);
    }
    let base_buckets = frames.div_ceil(10) as usize;
    let mut base = LevelBuilder::new(10, base_buckets);
    for (idx, &v) in values.iter().enumerate() {
        if v.is_finite() {
            base.push(idx as u64, v);
        }
    }
    let mut levels = vec![base.finish()];
    while let Some(prev) = levels.last() {
        if prev.len() <= 1 {
            break;
        }
        levels.push(reduce_level(prev));
    }
    (SignalPyramid { levels }, stats)
}

pub(super) fn read_computed_window_samples(
    comp: &ComputedSignalData,
    raw_t0: f64,
    raw_t1: f64,
    include_prev: bool,
    include_next: bool,
) -> Vec<(f64, f64)> {
    let n = comp.times.len();
    if n == 0 {
        return Vec::new();
    }
    let mut start = comp.times.partition_point(|&t| t < raw_t0);
    let mut end = comp.times.partition_point(|&t| t <= raw_t1);
    if include_prev && start > 0 {
        start -= 1;
    }
    if include_next && end < n {
        end += 1;
    }
    if end <= start {
        return Vec::new();
    }
    let total = end - start;
    let step = (total / XY_MAX_SCAN_FRAMES as usize).max(1);
    let mut out = Vec::with_capacity((total / step).saturating_add(2));
    for (offset, idx) in (start..end).enumerate() {
        let is_edge = idx == start || idx + 1 == end;
        if is_edge || offset % step == 0 {
            out.push((comp.times[idx], comp.values[idx]));
        }
    }
    out
}

pub(super) fn query_computed_range_agg(
    comp: &ComputedSignalData,
    filter: Option<&OutlierFilter>,
    start: usize,
    end_inclusive: usize,
) -> BucketAgg {
    let mut agg = BucketAgg::empty();
    if filter.is_none() && end_inclusive >= start + 20 && !comp.pyramid.levels.is_empty() {
        // 用最高可整块覆盖的金字塔层加速宽窗口查询
        let span = (end_inclusive - start + 1) as u64;
        let level_opt = comp
            .pyramid
            .levels
            .iter()
            .rev()
            .find(|lv| lv.bucket_size <= span / 2);
        if let Some(lv) = level_opt {
            let bs = lv.bucket_size as usize;
            let first_full = start.div_ceil(bs);
            let last_full = (end_inclusive + 1) / bs;
            if first_full < last_full {
                for idx in start..(first_full * bs).min(end_inclusive + 1) {
                    let v = comp.values[idx];
                    if v.is_finite() {
                        agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
                    }
                }
                for b in first_full..last_full {
                    let cnt = lv.count[b] as u64;
                    if cnt > 0 {
                        agg.merge(lv.min[b], lv.max[b], lv.sum[b], cnt);
                    }
                }
                for idx in (last_full * bs)..=end_inclusive {
                    let v = comp.values[idx];
                    if v.is_finite() {
                        agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
                    }
                }
                return agg;
            }
        }
    }
    if let Some(flt) = filter {
        if flt.is_spike() {
            let mut slice: Vec<(f64, f64)> = (start..=end_inclusive)
                .map(|i| (comp.times[i], comp.values[i]))
                .collect();
            filter_time_value_stream(&mut slice, Some(flt));
            for (_, v) in slice {
                if v.is_finite() {
                    agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
                }
            }
            return agg;
        }
        for idx in start..=end_inclusive {
            let v = comp.values[idx];
            if flt.accept_point(v) {
                agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
            }
        }
        return agg;
    }
    for idx in start..=end_inclusive {
        let v = comp.values[idx];
        if v.is_finite() {
            agg.merge(f32_min_cover(v), f32_max_cover(v), v, 1);
        }
    }
    agg
}

pub(super) fn query_computed_view(
    comp: &ComputedSignalData,
    filter: Option<&OutlierFilter>,
    raw_t0: f64,
    raw_t1: f64,
    raw_min: f64,
    format: TimeFormat,
    n_out: usize,
) -> (Vec<Option<BucketAgg>>, Option<(f64, f64)>, Option<(f64, f64)>) {
    let n = comp.times.len();
    if n == 0 || n_out == 0 {
        return (vec![None; n_out], None, None);
    }
    let first = comp.times.partition_point(|&t| t < raw_t0);
    let last_exclusive = comp.times.partition_point(|&t| t <= raw_t1);

    let accept_val = |v: f64| -> bool {
        if !v.is_finite() {
            return false;
        }
        match filter {
            Some(flt) => flt.accept_point(v),
            None => true,
        }
    };

    let left = if first > 0 {
        let mut idx = first - 1;
        let mut found = None;
        for _ in 0..64 {
            if accept_val(comp.values[idx]) {
                found = Some((from_raw_seconds(comp.times[idx], raw_min, format), comp.values[idx]));
                break;
            }
            if idx == 0 {
                break;
            }
            idx -= 1;
        }
        found
    } else {
        None
    };

    let right = if last_exclusive < n {
        let mut idx = last_exclusive;
        let mut found = None;
        for _ in 0..64 {
            if idx >= n {
                break;
            }
            if accept_val(comp.values[idx]) {
                found = Some((from_raw_seconds(comp.times[idx], raw_min, format), comp.values[idx]));
                break;
            }
            idx += 1;
        }
        found
    } else {
        None
    };

    if last_exclusive <= first {
        return (vec![None; n_out], left, right);
    }

    let span = raw_t1 - raw_t0;
    let mut values = Vec::with_capacity(n_out);
    let mut prev_pos = first;
    for bucket in 0..n_out {
        let edge_t = raw_t0 + ((bucket + 1) as f64) * span / (n_out as f64);
        let next_pos = if bucket + 1 == n_out {
            last_exclusive
        } else {
            let rel = comp.times[prev_pos..last_exclusive].partition_point(|&t| t <= edge_t);
            prev_pos + rel
        };
        if next_pos <= prev_pos {
            values.push(None);
        } else {
            let agg = query_computed_range_agg(comp, filter, prev_pos, next_pos - 1);
            values.push(if agg.count == 0 { None } else { Some(agg) });
        }
        prev_pos = next_pos;
    }
    (values, left, right)
}

