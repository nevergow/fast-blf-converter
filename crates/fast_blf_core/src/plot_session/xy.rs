//! PlotSession X-Y 轨迹窗口采样、时间对齐与均匀抽稀（纯函数与值结构，不触碰 SessionInner 状态）。

use std::collections::HashSet;
use std::fs::File;
use std::path::Path;
use std::sync::Arc;

use super::time_axis::from_raw_seconds;
use super::{lower_bound_time_in, upper_bound_time_in, CoarseTimeIndex};
use crate::decoder::SignalPlan;
use crate::error::CoreError;
use crate::exporter::TimeFormat;
use crate::frame_cache::{self, CachedMessageMeta};

pub(super) struct XySeriesItem {
    pub(super) key: String,
    pub(super) x: Vec<f64>,
    pub(super) y: Vec<f64>,
    pub(super) t: Vec<f64>,
    pub(super) raw_count: u64,
    pub(super) y_min: f64,
    pub(super) y_max: f64,
}

pub(super) struct XyData {
    pub(super) x_key: String,
    pub(super) x_min: f64,
    pub(super) x_max: f64,
    pub(super) series: Vec<XySeriesItem>,
    pub(super) truncated: bool,
}

pub(super) const XY_MAX_SCAN_FRAMES: u64 = 500_000;
const XY_READ_CHUNK: usize = 16_384;

pub(super) fn window_frame_bounds(
    file: &File,
    stride: usize,
    frames: u64,
    raw_t0: f64,
    raw_t1: f64,
    coarse: Option<&CoarseTimeIndex>,
) -> Result<(u64, u64), CoreError> {
    if frames == 0 {
        return Ok((0, 0));
    }
    let (lo0, hi0) = coarse
        .map(|idx| idx.narrow_lower(raw_t0, 0, frames))
        .unwrap_or((0, frames));
    let start = lower_bound_time_in(file, stride, lo0, hi0, raw_t0)?;
    let (lo1, hi1) = coarse
        .map(|idx| idx.narrow_upper(raw_t1, start, frames))
        .unwrap_or((start, frames));
    let end = upper_bound_time_in(file, stride, lo1, hi1, raw_t1)?;
    Ok((start, end))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn read_signal_window_samples(
    dir: &Path,
    meta: &CachedMessageMeta,
    signal: &SignalPlan,
    raw_t0: f64,
    raw_t1: f64,
    include_prev: bool,
    include_next: bool,
    coarse: Option<&CoarseTimeIndex>,
) -> Result<Vec<(f64, f64)>, CoreError> {
    let path = meta.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", meta.file))
    })?;
    let stride = meta.stride as usize;
    let (mut start, mut end) = window_frame_bounds(&file, stride, meta.frames, raw_t0, raw_t1, coarse)?;
    if include_prev && start > 0 {
        start -= 1;
    }
    if include_next && end < meta.frames {
        end += 1;
    }
    if end <= start {
        return Ok(Vec::new());
    }
    let total = end - start;
    let step = (total / XY_MAX_SCAN_FRAMES).max(1) as usize;
    let est = (total as usize / step).saturating_add(2);
    let mut out = Vec::with_capacity(est.min(XY_MAX_SCAN_FRAMES as usize + 2));
    let mut pos = start;
    let mut counter: usize = 0;
    while pos < end {
        let take = ((end - pos) as usize).min(XY_READ_CHUNK);
        let recs = frame_cache::read_records_range_file(&file, meta, pos, take, &path)?;
        for (i, rec) in recs.iter().enumerate() {
            let is_edge = (pos == start && i == 0) || (pos + i as u64 + 1 == end);
            let keep = is_edge || (counter % step == 0);
            counter = counter.wrapping_add(1);
            if !keep || !rec.timestamp.is_finite() {
                continue;
            }
            if let Some(val) = frame_cache::decode_cached_record(meta, signal, rec) {
                out.push((rec.timestamp, val));
            }
        }
        pos += take as u64;
    }
    Ok(out)
}

pub(super) fn read_multi_signal_window_samples(
    dir: &Path,
    meta: &CachedMessageMeta,
    signals: &[Arc<SignalPlan>],
    raw_t0: f64,
    raw_t1: f64,
    coarse: Option<&CoarseTimeIndex>,
) -> Result<Vec<Vec<(f64, f64)>>, CoreError> {
    let path = meta.path(dir);
    let file = File::open(&path).map_err(|err| {
        CoreError::blf_parse(format!("打开帧缓存失败：{}（{err}）", meta.file))
    })?;
    let stride = meta.stride as usize;
    let (start, end) = window_frame_bounds(&file, stride, meta.frames, raw_t0, raw_t1, coarse)?;
    if end <= start {
        return Ok(vec![Vec::new(); signals.len()]);
    }
    let total = end - start;
    let step = (total / XY_MAX_SCAN_FRAMES).max(1) as usize;
    let est = ((total as usize / step).saturating_add(2)).min(XY_MAX_SCAN_FRAMES as usize + 2);
    let mut streams: Vec<Vec<(f64, f64)>> = (0..signals.len())
        .map(|_| Vec::with_capacity(est))
        .collect();
    let mut pos = start;
    let mut counter: usize = 0;
    while pos < end {
        let take = ((end - pos) as usize).min(XY_READ_CHUNK);
        let recs = frame_cache::read_records_range_file(&file, meta, pos, take, &path)?;
        for (i, rec) in recs.iter().enumerate() {
            let is_edge = (pos == start && i == 0) || (pos + i as u64 + 1 == end);
            let keep = is_edge || (counter % step == 0);
            counter = counter.wrapping_add(1);
            if !keep || !rec.timestamp.is_finite() {
                continue;
            }
            for (s_idx, sig) in signals.iter().enumerate() {
                if let Some(val) = frame_cache::decode_cached_record(meta, sig, rec) {
                    streams[s_idx].push((rec.timestamp, val));
                }
            }
        }
        pos += take as u64;
    }
    Ok(streams)
}

#[allow(clippy::too_many_arguments)]
pub(super) fn align_and_decimate_xy(
    key: &str,
    x_samples: &[(f64, f64)],
    y_samples: &[(f64, f64)],
    linear: bool,
    raw_min: f64,
    format: TimeFormat,
    max_points: usize,
    grid_w: usize,
    grid_h: usize,
) -> (XySeriesItem, f64, f64) {
    let mut pairs: Vec<(f64, f64, f64)> = Vec::with_capacity(y_samples.len());
    let mut xi: usize = 0;
    let xn = x_samples.len();
    let mut xmin = f64::INFINITY;
    let mut xmax = f64::NEG_INFINITY;
    let mut ymin = f64::INFINITY;
    let mut ymax = f64::NEG_INFINITY;

    for &(ty, yv) in y_samples {
        if xn == 0 || ty < x_samples[0].0 {
            continue;
        }
        while xi + 1 < xn && x_samples[xi + 1].0 <= ty {
            xi += 1;
        }
        let xv = if linear && xi + 1 < xn {
            let (tx0, x0) = x_samples[xi];
            let (tx1, x1) = x_samples[xi + 1];
            let dt = tx1 - tx0;
            if dt > 0.0 && ty >= tx0 && ty <= tx1 {
                x0 + (x1 - x0) * ((ty - tx0) / dt)
            } else {
                x0
            }
        } else {
            x_samples[xi].1
        };
        if !xv.is_finite() || !yv.is_finite() {
            continue;
        }
        if xv < xmin {
            xmin = xv;
        }
        if xv > xmax {
            xmax = xv;
        }
        if yv < ymin {
            ymin = yv;
        }
        if yv > ymax {
            ymax = yv;
        }
        let disp_t = from_raw_seconds(ty, raw_min, format);
        pairs.push((xv, yv, disp_t));
    }

    let raw_count = pairs.len() as u64;
    if pairs.len() > max_points {
        let x_span = (xmax - xmin).abs();
        let y_span = (ymax - ymin).abs();
        let mut seen: HashSet<u64> = HashSet::with_capacity(max_points.min(pairs.len()));
        let mut deduped: Vec<(f64, f64, f64)> = Vec::with_capacity(max_points);
        let last_idx = pairs.len() - 1;
        for (idx, &(xv, yv, tv)) in pairs.iter().enumerate() {
            let gx = if x_span > 1e-18 {
                (((xv - xmin) / x_span) * (grid_w as f64)).clamp(0.0, grid_w as f64) as u64
            } else {
                0
            };
            let gy = if y_span > 1e-18 {
                (((yv - ymin) / y_span) * (grid_h as f64)).clamp(0.0, grid_h as f64) as u64
            } else {
                0
            };
            let cell = (gx << 32) | gy;
            if idx == 0 || idx == last_idx || seen.insert(cell) {
                deduped.push((xv, yv, tv));
            }
        }
        if deduped.len() > max_points {
            let n = deduped.len();
            let mut sub = Vec::with_capacity(max_points);
            let denom = (max_points.saturating_sub(1)).max(1) as f64;
            for i in 0..max_points {
                let pick = ((i as f64) * ((n - 1) as f64) / denom).round() as usize;
                sub.push(deduped[pick.min(n - 1)]);
            }
            pairs = sub;
        } else {
            pairs = deduped;
        }
    }

    let mut out_x = Vec::with_capacity(pairs.len());
    let mut out_y = Vec::with_capacity(pairs.len());
    let mut out_t = Vec::with_capacity(pairs.len());
    for (xv, yv, tv) in pairs {
        out_x.push(xv);
        out_y.push(yv);
        out_t.push(tv);
    }

    (
        XySeriesItem {
            key: key.to_string(),
            x: out_x,
            y: out_y,
            t: out_t,
            raw_count,
            y_min: if ymin.is_finite() { ymin } else { f64::NAN },
            y_max: if ymax.is_finite() { ymax } else { f64::NAN },
        },
        if xmin.is_finite() { xmin } else { f64::NAN },
        if xmax.is_finite() { xmax } else { f64::NAN },
    )
}

